"""The setup page of an app: who may set up which installation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ._clock import Clock
from .client import API_URL, Kopexa
from .errors import SetupUnavailableError
from .keys import AppKey
from .manifest import APP_URL, install_link, new_state, read_setup

_STARTED = "kopexa_setup_started"
_CONFIRMED = "kopexa_setup_confirmed"
_START_VALID = 60 * 60
_CONFIRMED_VALID = 30 * 60


class Session(Protocol):
    """A person's session, as Django and Flask have it. It holds JSON values. It
    must stay on your server or in a signed cookie."""

    def get(self, key: str, default: Any = None, /) -> Any: ...
    def pop(self, key: str, default: Any = None, /) -> Any: ...
    def __setitem__(self, key: str, value: Any, /) -> None: ...


class AppSetup:
    """Lets Kopexa confirm the person at your setup page.

    Make one per request, with that person's session::

        setup = AppSetup(app_id="482913057", private_key=pem, session=session)

        # The button "Connect to Kopexa":
        return redirect(setup.start())

        # Your setup_url:
        link = setup.finish(request.query_string)
        return redirect(link or "/setup/settings")

        # Every page and form after that:
        if setup.installation_id is None:
            return redirect("/setup")

    After ``finish`` returned None, give the person a new session ID that keeps
    the session's values, for example with ``cycle_key()`` in Django.
    """

    def __init__(
        self,
        *,
        app_id: str,
        private_key: AppKey | Ed25519PrivateKey | str | bytes,
        session: Session,
        app_url: str = APP_URL,
        api_url: str = API_URL,
        timeout: tuple[float, float] = (5, 15),
        max_wait: float = 5,
        proxies: Mapping[str, str] | None = None,
        ca_bundle: str | None = None,
        clock: Clock | None = None,
    ) -> None:
        """The waits are short, because a person is looking on. For the other
        parameters see :class:`Kopexa`."""
        self._app_id = app_id
        self._key = AppKey.load(private_key)
        self._session = session
        self._app_url = app_url
        self._clock = clock or Clock()
        self._options: dict[str, Any] = {
            "api_url": api_url,
            "timeout": timeout,
            "max_wait": max_wait,
            "max_attempts": 2,
            "proxies": proxies,
            "ca_bundle": ca_bundle,
            "clock": self._clock,
        }

    def start(self, installation_id: str | None = None) -> str:
        """The link to Kopexa. The person installs the app there, or only confirms
        that they may manage it, and comes back to ``setup_url``."""
        return self._start(installation_id, sent_back=False)

    def finish(self, query: str | Mapping[str, str]) -> str | None:
        """Takes the return to ``setup_url``: the query string or the parameters.

        None: Kopexa confirmed the person, and ``installation_id`` is set.
        Otherwise a link: the person came without a proof, for example from
        inside Kopexa. Redirect to it.

        On any KopexaError show a page with a button that calls ``start`` again.
        Never redirect to Kopexa from there: that can become a loop.
        SetupUnavailableError means that trying again later helps.
        """
        kept = self._kept(_STARTED)
        self._session.pop(_STARTED, None)  # good for one return
        self._session.pop(_CONFIRMED, None)
        visit = read_setup(query, state=kept.get("state"))
        if visit.code is None:
            if kept.get("sent_back"):
                raise SetupUnavailableError("Kopexa sent the person back without a setup code")
            return self._start(visit.installation_id, sent_back=True)
        with Kopexa(
            app_id=self._app_id,
            installation_id=visit.installation_id,
            private_key=self._key,
            **self._options,
        ) as api:
            found = api.confirm_setup(visit.code, state=kept["state"])
        self._keep(_CONFIRMED, _CONFIRMED_VALID, installation_id=found)
        return None

    @property
    def installation_id(self) -> str | None:
        """The installation this person may set up, for 30 minutes after ``finish``.
        Take it from here on every page, never from an address or a form."""
        found = self._kept(_CONFIRMED).get("installation_id")
        return found if isinstance(found, str) else None

    def end(self) -> None:
        """Forgets the person's setup."""
        self._session.pop(_STARTED, None)
        self._session.pop(_CONFIRMED, None)

    def _start(self, installation_id: str | None, *, sent_back: bool) -> str:
        state = new_state()
        link = install_link(
            self._app_id, state=state, installation_id=installation_id, app_url=self._app_url
        )
        self._keep(_STARTED, _START_VALID, state=state, sent_back=sent_back)
        return link

    def _keep(self, name: str, seconds: int, **values: Any) -> None:
        until = int(self._clock.time()) + seconds
        self._session[name] = {"app_id": self._app_id, "until": until, **values}

    def _kept(self, name: str) -> dict[str, Any]:
        """What the session has under this name, if it is of this app and still valid."""
        kept = self._session.get(name)
        if (
            not isinstance(kept, dict)
            or kept.get("app_id") != self._app_id
            or not isinstance(kept.get("until"), int)
            or self._clock.time() >= kept["until"]
        ):
            return {}
        return kept
