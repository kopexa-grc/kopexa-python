"""Calls Kopexa and decides what may be repeated."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from . import _parse
from ._auth import AppAuth
from ._clock import Budget, Clock
from ._http import HTTP, Answer, NoAnswer
from ._limiter import Limiter
from .errors import (
    ConfigurationError,
    ConnectionError,
    InvalidInputError,
    KopexaError,
    ServerError,
    SetupRefusedError,
    SetupUnavailableError,
    UncertainError,
)

Param = str | int | bool | datetime | Sequence[str] | None


@dataclass(frozen=True, slots=True)
class Reply:
    data: dict[str, Any]
    repeated: bool
    """An earlier attempt may have been carried out already."""


def timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        raise InvalidInputError("a datetime needs a time zone, for example datetime.now(UTC)")
    return value.isoformat()


def encode(body: object) -> bytes:
    def default(value: object) -> str:
        if isinstance(value, datetime):
            return timestamp(value)
        raise InvalidInputError(f"{type(value).__name__} cannot be sent as JSON")

    problem = ""
    try:
        return json.dumps(
            body, default=default, allow_nan=False, ensure_ascii=False, separators=(",", ":")
        ).encode()
    except InvalidInputError:
        raise
    except (ValueError, TypeError, RecursionError) as error:
        problem = str(error)
    raise InvalidInputError(f"the record cannot be sent as JSON: {problem}")


def query(params: Mapping[str, Param]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for name, value in params.items():
        if value is None:
            continue
        if isinstance(value, bool):
            pairs.append((name, "true" if value else "false"))
        elif isinstance(value, datetime):
            pairs.append((name, timestamp(value)))
        elif isinstance(value, str | int):
            pairs.append((name, str(value)))
        else:
            pairs += [(name, str(item)) for item in value]
    return pairs


class Transport:
    def __init__(
        self, *, api_url: str, http: HTTP, clock: Clock, max_wait: float, max_attempts: int
    ) -> None:
        self.api_url = api_url
        self._http = http
        self._clock = clock
        self._limiter = Limiter(clock)
        self._max_wait = max_wait
        self._max_attempts = max_attempts
        self._closed = False
        self.auth: AppAuth

    def send_form(
        self, method: str, url: str, form: dict[str, str], headers: dict[str, str]
    ) -> Answer | NoAnswer:
        """For the token endpoint."""
        return self._http.send(method, url, headers=headers, body=form)

    def reset_after_fork(self) -> None:
        self._http.reset_after_fork()
        self._limiter.reset_after_fork()
        self.auth.reset_after_fork()

    def close(self) -> None:
        """Gives the token back, if there is one. It ends by itself anyway."""
        if self._closed:
            return
        self._closed = True
        token = self.auth.current()
        if token is not None:
            url = self.api_url + "/v1/oauth/revoke"
            self._http.send(
                "POST",
                url,
                headers=self.auth.headers("POST", url, token),
                body={"token": token, "token_type_hint": "access_token"},
                timeout=(3, 5),
            )
        self._http.close()

    def redeem(self, code: str, state: str) -> str:
        """Redeems a setup code and returns the installation Kopexa names."""
        url = self.api_url + "/v1/oauth/setup"
        budget = Budget(self._clock, self._max_wait)
        renewed = again = False
        while True:
            if self._closed:
                raise ConfigurationError("this client is closed")
            token = self.auth.token(budget)
            answer = self._http.send(
                "POST",
                url,
                headers=self.auth.headers("POST", url, token),
                body={"setup_code": code, "state": state},
            )
            wait = None
            if isinstance(answer, NoAnswer):
                problem = answer.reason
                again = again or not answer.worth_repeating
            elif answer.status == 200:
                found = (_parse.json_object(answer.body) or {}).get("installation_id")
                if isinstance(found, str) and found:
                    return found
                problem = "the answer is not one of Kopexa's"
            elif answer.status == 401 and not renewed:
                self.auth.invalidate(token)
                renewed = True
                continue
            else:
                now = self._clock.time()
                refusal = _parse.api_error(answer.status, answer.headers, answer.body, now)
                if answer.status == 429:
                    wait = max(1.0, refusal.retry_after or 0.0)
                    if budget.wait(wait, spread=0.5):
                        continue
                    again = True
                elif refusal.code == "invalid_grant":
                    raise SetupRefusedError(str(refusal), status=answer.status, code=refusal.code)
                elif answer.status < 500:
                    raise refusal
                problem = str(refusal)
            # Once more only: the first attempt may have used up the code.
            if again or not budget.back_off(1):
                raise SetupUnavailableError(
                    f"the setup code could not be checked: {problem}", retry_after=wait
                )
            again = True

    def call(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Param] | None = None,
        body: object = None,
        repeatable: bool = True,
        keyed: bool = False,
    ) -> Reply:
        """Makes one call. ``repeatable``: doing it twice is the same as once.
        ``keyed``: Kopexa knows a repetition by its key and carries it out once."""
        key = str(uuid.uuid4()) if keyed else ""
        url = self.api_url + path
        pairs = query(params or {})
        payload = body if body is None or isinstance(body, bytes) else encode(body)
        budget = Budget(self._clock, self._max_wait)
        uncertain = renewed = False
        attempt = failures = 0

        while True:
            token, stopped = "", None
            try:
                if self._closed:
                    raise ConfigurationError("this client is closed")
                self._limiter.wait(budget)
                token = self.auth.token(budget)
            except KopexaError as reason:
                stopped = reason
            if stopped is not None:
                if uncertain and method != "GET":
                    raise UncertainError(f"nobody knows whether this was done; then: {stopped}")
                raise stopped
            headers = self.auth.headers(method, url, token)
            if payload is not None:
                headers["Content-Type"] = "application/json"
            if key:
                headers["Idempotency-Key"] = key
            attempt += 1
            answer = self._http.send(
                method, url, headers=headers, params=pairs, body=payload, attempt=attempt
            )

            error: KopexaError
            if isinstance(answer, NoAnswer):
                lost, again, problem = answer.sent, answer.worth_repeating, answer.reason
                error = ConnectionError(problem)
            else:
                self._limiter.update(_parse.rate_limit(answer.headers))
                if 200 <= answer.status < 300:
                    data = _parse.json_object(answer.body)
                    if data is not None:
                        return Reply(data, uncertain)
                    # A proxy's own page, or an answer cut short.
                    lost, again, problem = True, True, "the answer is not one of Kopexa's"
                    error = ConnectionError(problem)
                elif answer.status == 401 and not renewed:
                    # Refused before anything ran, so this is safe for every call.
                    self.auth.invalidate(token)
                    renewed = True
                    continue
                elif answer.status == 404 and method == "DELETE" and uncertain:
                    return Reply({}, True)
                else:
                    now = self._clock.time()
                    refusal = _parse.api_error(answer.status, answer.headers, answer.body, now)
                    if answer.status == 429:
                        reset = _parse.rate_limit(answer.headers).reset
                        self._limiter.block(max(1.0, refusal.retry_after or reset or 0.0))
                        continue
                    # The attempt whose answer was lost is still running.
                    running = refusal.reason == "IDEMPOTENCY_KEY_IN_USE"
                    if (answer.status < 500 or answer.status == 501) and not running:
                        raise refusal
                    # Kopexa's own 503 comes before a call runs; a proxy's may not.
                    lost = not (answer.status == 503 and refusal.code == "UNAVAILABLE")
                    again, problem, error = True, f"HTTP {answer.status}", refusal

            failures += 1
            uncertain = uncertain or lost
            if lost and not repeatable and not key:
                again = False
            if not again or failures >= self._max_attempts or not budget.back_off(failures):
                unknown = uncertain and method != "GET"
                if unknown and not (repeatable and isinstance(error, ServerError)):
                    raise UncertainError(
                        f"nobody knows whether this was done: {problem}",
                        status=answer.status if isinstance(answer, Answer) else None,
                    )
                raise error
