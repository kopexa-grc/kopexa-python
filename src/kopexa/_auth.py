"""Signs in: client assertion, DPoP proof and access token (RFC 7523, RFC 9449)."""

from __future__ import annotations

import copy
import hashlib
import re
import threading
import uuid
from collections.abc import Callable
from typing import Protocol

from . import _parse
from ._clock import Budget, Clock
from ._http import Answer, NoAnswer
from .errors import APIError, ConfigurationError, ConnectionError, KopexaError, RateLimitError
from .keys import AppKey, b64url

RENEW_BEFORE = 60.0
_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
_ASSERTION_LIFETIME = 60

Send = Callable[[str, str, dict[str, str], dict[str, str]], Answer | NoAnswer]
"""Method, URL, form and headers of a request to the token endpoint."""


class Auth(Protocol):
    renewable: bool

    def token(self, budget: Budget) -> str: ...
    def headers(self, method: str, url: str, token: str) -> dict[str, str]: ...
    def invalidate(self, token: str) -> None: ...
    def current(self) -> str | None: ...
    def reset_after_fork(self) -> None: ...


class BearerAuth:
    """A ``kpx_`` API token."""

    renewable = False

    def __init__(self, token: str) -> None:
        if not re.fullmatch(r"kpx_[\x21-\x7e]+", token):
            raise ConfigurationError("token is not a Kopexa API token (kpx_...)")
        self._token = token

    def token(self, budget: Budget) -> str:
        return self._token

    def headers(self, method: str, url: str, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def invalidate(self, token: str) -> None:
        pass

    def current(self) -> str | None:
        return None

    def reset_after_fork(self) -> None:
        pass


class AppAuth:
    """An installation of an app. Safe to use from several threads."""

    renewable = True

    def __init__(
        self,
        *,
        app_id: str,
        installation_id: str,
        key: AppKey,
        api_url: str,
        clock: Clock,
        max_attempts: int,
        send: Send,
    ) -> None:
        if not re.fullmatch(r"[0-9]+", app_id):
            raise ConfigurationError("app_id has digits only, for example 482913057")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", installation_id):
            raise ConfigurationError("installation_id is not an ID")
        self._app_id = app_id
        self._installation_id = installation_id
        self._key = key
        self._token_url = api_url + "/v1/oauth/token"
        self._clock = clock
        self._max_attempts = max_attempts
        self._send = send
        self.reset_after_fork()

    def reset_after_fork(self) -> None:
        self._lock = threading.Lock()
        self._dpop = AppKey.generate()
        self._token: str | None = None
        self._renew_at = 0.0
        self._failures = 0
        self._failure: KopexaError | None = None

    def current(self) -> str | None:
        return self._token if self._clock.monotonic() < self._renew_at else None

    def token(self, budget: Budget) -> str:
        failures = self._failures
        with self._lock:
            token = self.current()
            if token is not None:
                return token
            if self._failures != failures and self._failure is not None:
                # Another thread tried while this one waited. Trying again at
                # once, thread after thread, would only use up the limit.
                raise copy.copy(self._failure)
            try:
                return self._request(budget)
            except KopexaError as error:
                self._failures += 1
                self._failure = copy.copy(error)
                raise

    def invalidate(self, token: str) -> None:
        with self._lock:
            if self._token == token:
                self._token = None

    def headers(self, method: str, url: str, token: str) -> dict[str, str]:
        return {"Authorization": f"DPoP {token}", "DPoP": self._proof(method, url, token)}

    def _proof(self, method: str, url: str, token: str | None) -> str:
        claims: dict[str, object] = {
            "jti": str(uuid.uuid4()),
            "htm": method,
            "htu": url,
            "iat": int(self._clock.time()),
        }
        if token is not None:
            claims["ath"] = b64url(hashlib.sha256(token.encode("ascii")).digest())
        return self._dpop.sign_jwt({"typ": "dpop+jwt", "jwk": self._dpop.public_jwk}, claims)

    def _assertion(self) -> str:
        now = int(self._clock.time())
        return self._key.sign_jwt(
            {"typ": "JWT", "kid": self._key.key_id},
            {
                "iss": self._app_id,
                "sub": self._app_id,
                "aud": self._token_url,
                "iat": now,
                "exp": now + _ASSERTION_LIFETIME,
                "jti": str(uuid.uuid4()),
            },
        )

    def _request(self, budget: Budget) -> str:
        """Gets a token. Kopexa takes each assertion once, so every attempt signs anew."""
        attempt = 0
        while True:
            started = self._clock.monotonic()
            answer = self._send(
                "POST",
                self._token_url,
                {
                    "grant_type": "client_credentials",
                    "client_assertion_type": _ASSERTION_TYPE,
                    "client_assertion": self._assertion(),
                    "installation_id": self._installation_id,
                },
                {"DPoP": self._proof("POST", self._token_url, None)},
            )
            attempt += 1
            error: KopexaError
            if isinstance(answer, NoAnswer):
                error = ConnectionError(f"no access token: {answer.reason}")
                if not answer.worth_repeating:
                    raise error
            elif answer.status == 200:
                token = self._accept(answer, started)
                if token is not None:
                    return token
                error = ConnectionError("no access token: the answer is not one of Kopexa's")
            else:
                error = _parse.api_error(
                    answer.status, answer.headers, answer.body, self._clock.time()
                )
                if isinstance(error, RateLimitError):
                    wait = max(1.0, error.retry_after or 0.0)
                    if budget.wait(wait, spread=0.5):
                        continue
                    error.retry_after = wait
                    raise error
                if not (isinstance(error, APIError) and error.status >= 500):
                    raise error
            if attempt >= self._max_attempts or not budget.back_off(attempt):
                raise error

    def _accept(self, answer: Answer, started: float) -> str | None:
        data = _parse.json_object(answer.body) or {}
        token, lifetime = data.get("access_token"), data.get("expires_in")
        if not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]+", token):
            return None
        if isinstance(lifetime, bool) or not isinstance(lifetime, int | float) or lifetime <= 0:
            return None
        # A very short lifetime still has to allow the call it was asked for.
        self._renew_at = started + max(lifetime - RENEW_BEFORE, lifetime / 2)
        self._token = token
        return token
