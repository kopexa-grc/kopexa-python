"""The client."""

from __future__ import annotations

import os
import weakref
from collections.abc import Mapping
from types import TracebackType
from typing import Self
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ._auth import AppAuth, BearerAuth
from ._clock import Clock
from ._generated.base import Resources
from ._http import HTTP
from ._transport import Transport
from ._version import VERSION
from .errors import ConfigurationError
from .keys import AppKey

API_URL = "https://api.kopexa.com"


class Kopexa(Resources):
    """Calls Kopexa as an installation of an app, or with an API token.

    Keep one client and use it from as many threads as you like; it holds the
    access token and the connections. A process forked from this one starts
    afresh with both by itself.
    """

    def __init__(
        self,
        *,
        app_id: str | None = None,
        installation_id: str | None = None,
        private_key: AppKey | Ed25519PrivateKey | str | bytes | None = None,
        token: str | None = None,
        api_url: str = API_URL,
        timeout: tuple[float, float] = (10, 60),
        max_wait: float = 120,
        max_attempts: int = 4,
        proxies: Mapping[str, str] | None = None,
        ca_bundle: str | None = None,
        clock: Clock | None = None,
    ) -> None:
        """
        :param app_id: the app, with ``installation_id`` and ``private_key``
        :param token: an API token (``kpx_...``) instead of the three
        :param timeout: seconds to connect and to wait for an answer
        :param max_wait: seconds one call may spend waiting for limits and
            between attempts, before it raises
        :param max_attempts: how often a failing call is tried
        :param proxies: as for ``requests``: ``{"https": "http://proxy:3128"}``
        :param ca_bundle: file with the certificates to trust
        :param clock: for tests
        """
        api_url = _api_url(api_url)
        if max_attempts < 1 or max_wait < 0:
            raise ConfigurationError("max_attempts is at least 1, max_wait at least 0")
        _check_proxies(proxies)
        clock = clock or Clock()
        http = HTTP(
            clock=clock,
            timeout=timeout,
            proxies=proxies,
            ca_bundle=ca_bundle,
            user_agent=f"kopexa-python/{VERSION}",
        )
        transport = Transport(
            api_url=api_url,
            http=http,
            clock=clock,
            max_wait=max_wait,
            max_attempts=max_attempts,
        )
        if token is not None:
            if app_id is not None or installation_id is not None or private_key is not None:
                raise ConfigurationError("pass either token or the three of an app, not both")
            transport.auth = BearerAuth(token)
        elif app_id is None or installation_id is None or private_key is None:
            raise ConfigurationError(
                "an app needs app_id, installation_id and private_key; or pass token"
            )
        else:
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
        self._who = "API token" if token is not None else f"app {app_id}"
        _transports.add(transport)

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
        return f"<Kopexa {self._who} at {self._transport.api_url}>"

    def __reduce__(self) -> str:
        raise TypeError("a Kopexa client holds a key and cannot be pickled")


def _check_proxies(proxies: Mapping[str, str] | None) -> None:
    for proxy in (proxies or {}).values():
        try:
            parts = urlsplit(proxy)
            fine = bool(parts.hostname) and parts.scheme in ("http", "https", "socks5", "socks5h")
        except ValueError:
            fine = False
        if not fine:  # without its address, which may hold a password
            raise ConfigurationError("a proxy is an address like http://proxy.example.com:3128")


def _api_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        parts, port = urlsplit(""), None
    host = parts.hostname
    if not host or parts.path.strip("/") or parts.query or parts.fragment or parts.username:
        raise ConfigurationError("api_url is an address like https://api.kopexa.com")
    if parts.scheme != "https" and not (
        parts.scheme == "http" and host in ("localhost", "127.0.0.1")
    ):
        raise ConfigurationError("api_url must be https")
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "")


# Two processes must not talk over one connection or sign with one DPoP key.
_transports: weakref.WeakSet[Transport] = weakref.WeakSet()


def _after_fork() -> None:
    for transport in list(_transports):
        transport.reset_after_fork()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)
