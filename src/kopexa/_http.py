"""One HTTP exchange. Knows nothing of Kopexa but what may be said about failures."""

from __future__ import annotations

import http.client
import logging
import ssl
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from http.cookiejar import DefaultCookiePolicy

import requests
import urllib3
from requests.adapters import HTTPAdapter

from ._clock import Clock

log = logging.getLogger("kopexa")

_CONNECTIONS = 20
_FAILURES = (
    OSError,  # with all of requests' own
    urllib3.exceptions.HTTPError,
    http.client.HTTPException,
    # What requests makes of a malformed proxy in the environment.
    ValueError,
    TypeError,
)
"""Nothing wider: a job queue stops a job by raising its own exception in here."""


@dataclass(frozen=True, slots=True)
class Answer:
    status: int
    headers: Mapping[str, str]
    body: bytes


@dataclass(frozen=True, slots=True)
class NoAnswer:
    reason: str
    sent: bool
    """Whether Kopexa may have received the request."""
    worth_repeating: bool = True


class _Headers(requests.auth.AuthBase):
    """Sets our headers last. Without an ``auth``, requests would replace the
    ``Authorization`` header by what a ``.netrc`` file has for the host."""

    def __init__(self, headers: Mapping[str, str]) -> None:
        self._headers = headers

    def __call__(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        request.headers.update(self._headers)
        return request


def _causes(error: BaseException) -> Iterator[BaseException]:
    """The error with all it wraps; urllib3 keeps causes in ``reason`` and ``args``.

    Not ``__context__``: a caller who opens a ticket because another system is
    down has that system's error there.
    """
    todo, seen = [error], set[int]()
    while todo:
        current = todo.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        linked = [current.__cause__, getattr(current, "reason", None), *current.args]
        todo += [e for e in linked if isinstance(e, BaseException)]


def _explain(error: Exception) -> NoAnswer:
    """Sorts a failure. The text names no URL: a proxy's may hold a password.

    ``sent=False`` only with proof: a write goes out again then.
    """
    causes = list(_causes(error))

    def has(*kinds: type[BaseException]) -> bool:
        return any(isinstance(cause, kinds) for cause in causes)

    if has(ssl.SSLCertVerificationError):
        return NoAnswer(
            "the TLS certificate is not trusted; a proxy with its own CA needs ca_bundle",
            sent=False,
            worth_repeating=False,
        )
    if type(error) is OSError:  # requests: the CA bundle does not exist
        return NoAnswer("ca_bundle cannot be read", sent=False, worth_repeating=False)
    if isinstance(error, TypeError | ValueError) and not isinstance(
        error, requests.exceptions.JSONDecodeError
    ):
        return NoAnswer("the proxy address is wrong", sent=False, worth_repeating=False)
    proxy = has(requests.exceptions.ProxyError, urllib3.exceptions.ProxyError)
    tunnel = any(
        isinstance(cause, OSError) and str(cause).startswith("Tunnel connection failed")
        for cause in causes
    )
    refused = has(urllib3.exceptions.NewConnectionError)
    late = has(requests.exceptions.ConnectTimeout, urllib3.exceptions.ConnectTimeoutError)
    if tunnel or (proxy and (refused or late)):
        return NoAnswer("the proxy does not connect to Kopexa", sent=False)
    if refused:
        return NoAnswer("Kopexa cannot be reached", sent=False)
    if late:
        return NoAnswer("Kopexa cannot be reached in time", sent=False)
    if has(requests.exceptions.Timeout, urllib3.exceptions.TimeoutError, TimeoutError):
        return NoAnswer("Kopexa did not answer in time", sent=True)
    return NoAnswer("the connection broke", sent=True)


class HTTP:
    """Keeps connections open. Safe to use from several threads."""

    def __init__(
        self,
        *,
        clock: Clock,
        timeout: tuple[float, float],
        proxies: Mapping[str, str] | None,
        ca_bundle: str | None,
        user_agent: str,
    ) -> None:
        self._clock = clock
        self._timeout = timeout
        self._proxies = dict(proxies) if proxies else None
        self._ca_bundle = ca_bundle
        self._user_agent = user_agent
        self.reset_after_fork()

    def reset_after_fork(self) -> None:
        session = requests.Session()
        session.headers = requests.structures.CaseInsensitiveDict(
            {
                "User-Agent": self._user_agent,
                "Accept": "application/json",
                "Accept-Encoding": "gzip, deflate",
            }
        )
        session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        adapter = HTTPAdapter(pool_connections=2, pool_maxsize=_CONNECTIONS, max_retries=0)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        self._session = session

    def close(self) -> None:
        self._session.close()

    def _proxy_for(self, url: str) -> dict[str, str] | None:
        """The caller's proxy under the one key that beats the environment's."""
        proxy = requests.utils.select_proxy(url, self._proxies)
        return {url.partition(":")[0]: proxy} if proxy else None

    def send(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        params: list[tuple[str, str]] | None = None,
        body: bytes | dict[str, str] | None = None,
        attempt: int = 1,
        timeout: tuple[float, float] | None = None,
    ) -> Answer | NoAnswer:
        started = self._clock.monotonic()
        result: Answer | NoAnswer
        try:
            # Proxies and CA go with the request: on the session, the
            # environment would win over what the caller asked for.
            response = self._session.request(
                method,
                url,
                params=params,
                data=body,
                auth=_Headers(headers),
                timeout=timeout or self._timeout,
                proxies=self._proxy_for(url),
                verify=self._ca_bundle,
                allow_redirects=False,
            )
            result = Answer(response.status_code, response.headers, response.content)
        except _FAILURES as error:
            # Only the explanation leaves this function: the exception holds
            # the request with its token.
            result = _explain(error)
        if log.isEnabledFor(logging.DEBUG):
            log.debug(
                "%s %s: %s in %.0f ms, attempt %d",
                method,
                url,
                result.status if isinstance(result, Answer) else result.reason,
                (self._clock.monotonic() - started) * 1000,
                attempt,
            )
        return result
