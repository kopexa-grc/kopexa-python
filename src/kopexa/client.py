"""The client."""

from __future__ import annotations

import os
import weakref
from collections.abc import Mapping
from importlib.metadata import version
from types import TracebackType
from typing import Self
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ._auth import AppAuth
from ._clock import Clock
from ._generated.base import Resources
from ._http import HTTP
from ._transport import Transport
from .errors import ConfigurationError, InvalidInputError, SetupRefusedError
from .keys import AppKey

API_URL = "https://api.kopexa.com"


class Kopexa(Resources):
    """Calls Kopexa as an installation of an app.

    Keep one client and use it from as many threads as you like; it holds the
    access token and the connections. A process forked from this one starts
    afresh with both by itself.
    """

    def __init__(
        self,
        *,
        app_id: str,
        installation_id: str,
        private_key: AppKey | Ed25519PrivateKey | str | bytes,
        api_url: str = API_URL,
        timeout: tuple[float, float] = (10, 60),
        max_wait: float = 120,
        max_attempts: int = 4,
        proxies: Mapping[str, str] | None = None,
        ca_bundle: str | None = None,
        clock: Clock | None = None,
    ) -> None:
        """
        :param app_id: the app, for example ``"482913057"``
        :param installation_id: which of its installations to act as
        :param private_key: a key of the app: PEM, key object or :class:`AppKey`
        :param timeout: seconds to connect and to wait for an answer
        :param max_wait: seconds one call may spend waiting for limits and
            between attempts, before it raises; not counting how long answers
            take or another thread's sign-in
        :param max_attempts: how often a failing call is tried
        :param proxies: as for ``requests``: ``{"https": "http://proxy:3128"}``
        :param ca_bundle: file with the certificates to trust
        :param clock: for tests
        """
        api_url = _api_url(api_url)
        if not isinstance(max_attempts, int) or max_attempts < 1:
            raise ConfigurationError("max_attempts is a number from 1")
        if not isinstance(max_wait, int | float) or not max_wait >= 0:
            raise ConfigurationError("max_wait is a number of seconds from 0")
        _check_connection(timeout, proxies, ca_bundle)
        clock = clock or Clock()
        http = HTTP(
            clock=clock,
            timeout=timeout,
            proxies=proxies,
            ca_bundle=ca_bundle,
            user_agent=f"kopexa-python/{version('kopexa')}",
        )
        transport = Transport(
            api_url=api_url,
            http=http,
            clock=clock,
            max_wait=max_wait,
            max_attempts=max_attempts,
        )
        transport.auth = AppAuth(
            app_id=app_id,
            installation_id=installation_id,
            key=AppKey.load(private_key),
            api_url=api_url,
            clock=clock,
            max_attempts=max_attempts,
            send=transport.send_form,
        )
        self._transport = transport
        self._app_id = app_id
        self._installation_id = installation_id
        _transports.add(transport)

    def confirm_setup(self, code: str, *, state: str) -> str:
        """Asks Kopexa whether the person at ``setup_url`` may set up this
        installation, and returns its ID.

        ``code`` is from :func:`read_setup`, ``state`` from the person's session,
        never from the address. Afterwards give the person a new session ID, keep
        the installation there and take it only from there.

        Raises SetupRefusedError: start again with a new ``state``. Raises
        SetupUnavailableError: Kopexa cannot tell right now. Raises
        AuthenticationError if the installation is none of your app.
        """
        for name, value in (("code", code), ("state", state)):
            if not isinstance(value, str) or not value:
                raise InvalidInputError(f"{name} is missing", field=name)
        found = self._transport.redeem(code, state)
        if found != self._installation_id:
            raise SetupRefusedError("Kopexa confirmed another installation")
        return found

    def close(self) -> None:
        """Gives the access token back and closes the connections."""
        self._transport.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"<Kopexa app {self._app_id} at {self._transport.api_url}>"

    def __reduce__(self) -> str:
        raise TypeError("a Kopexa client holds a key and cannot be pickled")


def _check_connection(
    timeout: tuple[float, float], proxies: Mapping[str, str] | None, ca_bundle: str | None
) -> None:
    if (
        not isinstance(timeout, tuple)
        or len(timeout) != 2
        or not all(isinstance(part, int | float) and part > 0 for part in timeout)
    ):
        raise ConfigurationError("timeout is a pair of seconds, for example (10, 60)")
    if ca_bundle is not None and not (isinstance(ca_bundle, str) and ca_bundle):
        # requests would take an empty path as "do not check certificates".
        raise ConfigurationError("ca_bundle is the path of a file, or None")
    for proxy in (proxies or {}).values():
        try:
            parts = urlsplit(proxy if isinstance(proxy, str) else "")
            fine = bool(parts.hostname) and parts.scheme in ("http", "https", "socks5", "socks5h")
        except ValueError:
            fine = False
        if not fine:  # without its address, which may hold a password
            raise ConfigurationError("a proxy is an address like http://proxy.example.com:3128")


def _api_url(url: str) -> str:
    try:
        parts = urlsplit(url if isinstance(url, str) else "")
        _ = parts.port  # raises if it is no number
    except ValueError:
        parts = urlsplit("")
    host = parts.hostname
    if not host or parts.path.strip("/") or parts.query or parts.fragment or parts.username:
        raise ConfigurationError("api_url is an address like https://api.kopexa.com")
    if parts.scheme != "https" and not (
        parts.scheme == "http" and host in ("localhost", "127.0.0.1")
    ):
        raise ConfigurationError("api_url must be https")
    return f"{parts.scheme}://{parts.netloc.lower().rstrip(':')}"


# Two processes must not talk over one connection or sign with one DPoP key.
_transports: weakref.WeakSet[Transport] = weakref.WeakSet()


def _after_fork() -> None:
    for transport in list(_transports):
        transport.reset_after_fork()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)
