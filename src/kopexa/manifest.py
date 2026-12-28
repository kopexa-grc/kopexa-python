"""Registers an app through a link: the app manifest.

The app makes its key pair and sends a person to :meth:`AppManifest.link`. They
confirm in Kopexa, and their browser comes back with the ID of the new app.
Kopexa only ever sees the public key.
"""

from __future__ import annotations

import base64
import hmac
import json
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from .errors import InvalidInputError, SetupUnavailableError
from .keys import AppKey

APP_URL = "https://app.kopexa.com"
MAX_ENCODED = 16_000
MAX_STATE = 500
MAX_NAME = 34
_INSTALLATION = r"[A-Za-z0-9_-]{1,100}"
_LOCAL = ("localhost", "127.0.0.1", "::1")


def new_state() -> str:
    """A random ``state``. Keep it in the person's session, use it once."""
    return secrets.token_urlsafe(32)


def install_link(
    app_id: str,
    *,
    state: str | None = None,
    installation_id: str | None = None,
    app_url: str = APP_URL,
) -> str:
    """Where a person installs the app and chooses its spaces.

    With a ``state`` from :func:`new_state`, Kopexa also confirms who comes back
    to ``setup_url``: see :func:`read_setup`. Keep it in the person's session on
    your server or in a signed cookie, never in a plain one. ``installation_id``
    names the installation, if you know it.
    """
    if not isinstance(app_id, str) or not re.fullmatch(r"[0-9]+", app_id):
        raise InvalidInputError("app_id has digits only", field="app_id")
    params = {}
    if state is not None:
        if not isinstance(state, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{22,500}", state):
            raise InvalidInputError("state is not one of new_state()", field="state")
        params["state"] = state
    if installation_id is not None:
        if not isinstance(installation_id, str) or not re.fullmatch(_INSTALLATION, installation_id):
            raise InvalidInputError("installation_id is not an ID", field="installation_id")
        params["installation_id"] = installation_id
    query = f"?{urlencode(params)}" if params else ""
    return f"{_origin(app_url)}/apps/{app_id}/install{query}"


@dataclass(frozen=True, kw_only=True)
class AppManifest:
    """What an app asks for. Kopexa checks it again and shows it to the person."""

    name: str
    """At most 34 characters, unique in Kopexa. The person can change it."""
    permissions: Mapping[str, str]
    """Area to ``read`` or ``write``, for example ``{"assets": "write"}``."""
    key: AppKey
    description: str = ""
    homepage_url: str = ""
    setup_url: str = ""
    """Where the browser goes after the app was installed."""
    redirect_url: str = ""
    """Where the browser goes after the app was registered: https, or http on
    this machine. Without one, Kopexa shows the app ID for copying."""
    webhook_url: str = ""
    webhook_active: bool = True
    events: Sequence[str] = ()
    logo_url: str = ""
    """A square PNG or JPEG, 64 to 4096 pixels wide, at most 1 MiB, on a public
    https address. Kopexa loads it once, when the app is registered."""

    def to_dict(self) -> dict[str, Any]:
        """The manifest as Kopexa reads it. Raises InvalidInputError."""
        if not self.name.strip() or len(self.name) > MAX_NAME:
            raise InvalidInputError(f"name needs 1 to {MAX_NAME} characters", field="name")
        for area, level in self.permissions.items():
            if level not in ("read", "write"):
                raise InvalidInputError(f"{area}: read or write", field="permissions")
        for field in ("homepage_url", "setup_url", "redirect_url", "webhook_url", "logo_url"):
            _check_url(field, getattr(self, field))
        redirect = urlsplit(self.redirect_url)
        if redirect.scheme == "http" and redirect.hostname not in _LOCAL[:2]:
            raise InvalidInputError(
                "redirect_url must be https; leave it out and let the person copy the app ID",
                field="redirect_url",
            )
        _check_public("webhook_url", self.webhook_url)
        _check_public("logo_url", self.logo_url)
        if self.logo_url and urlsplit(self.logo_url).port not in (None, 443):
            raise InvalidInputError("logo_url must use the default port", field="logo_url")
        manifest: dict[str, Any] = {
            "version": 1,
            "name": self.name,
            "permissions": dict(self.permissions),
            "public_key": self.key.public_jwk,
        }
        for field in ("description", "homepage_url", "logo_url", "setup_url", "redirect_url"):
            if value := getattr(self, field):
                manifest[field] = value
        if self.webhook_url:
            manifest["webhook"] = {"url": self.webhook_url, "active": self.webhook_active}
        if self.events:
            manifest["events"] = list(self.events)
        return manifest

    def link(self, state: str, *, app_url: str = APP_URL) -> str:
        """The link to open. Manifest and state stand behind the ``#``: a browser
        sends that part to no server."""
        if not _is_text(state) or not 0 < len(state) <= MAX_STATE:
            raise InvalidInputError(f"state needs 1 to {MAX_STATE} characters", field="state")
        raw = json.dumps(self.to_dict(), separators=(",", ":"), ensure_ascii=False)
        encoded = base64.urlsafe_b64encode(raw.encode("utf-8", "replace")).rstrip(b"=").decode()
        if len(encoded) > MAX_ENCODED:
            raise InvalidInputError(f"the manifest is longer than {MAX_ENCODED} characters")
        return f"{_origin(app_url)}/apps/new#manifest={encoded}&state={quote(state, safe='')}"


def read_registration(query: str | Mapping[str, str], *, state: str) -> str:
    """The app ID from the return to ``redirect_url``.

    ``query`` is the query string or the parameters, ``state`` what was kept in
    this person's session. A matching state shows that this browser started the
    registration. Before sending any data, get a token with the key and let the
    person confirm the spaces it reaches: anybody can register a public key.
    """
    values = _values(query)
    _check_state(values.get("state", ""), state)
    app_id = values.get("app_id", "")
    if not re.fullmatch(r"[0-9]{1,20}", app_id):
        raise InvalidInputError("the return names no app", field="app_id")
    return app_id


def read_installation(query: str | Mapping[str, str]) -> str:
    """The installation ID from the return to ``setup_url``, unchecked.

    Anybody can open that address with any ID. Where people change settings or
    enter credentials, use :func:`read_setup` instead.
    """
    return _installation(_values(query))


@dataclass(frozen=True, slots=True)
class SetupReturn:
    """A visit to ``setup_url``. Nothing of it is confirmed yet."""

    installation_id: str
    action: str
    """``install``, ``update`` or ``configure``. Treat others like ``install``."""
    code: str | None = dataclass_field(default=None, repr=False)
    """For :meth:`Kopexa.confirm_setup`. None: the person did not come from your
    install link. Send them there once, with a new ``state``."""


def read_setup(query: str | Mapping[str, str], *, state: str | None) -> SetupReturn:
    """Reads the return to ``setup_url``.

    ``query`` is the query string or the parameters. ``state`` is what you kept
    in this person's session, or None if there is nothing; never take it from
    the address. Forget it after this call, whatever the result.

    Raises InvalidInputError if the return does not belong to this session, and
    SetupUnavailableError if Kopexa could not issue a code.
    """
    values = _values(query)
    # A parameter given twice is missing in values, but it was not left out.
    given = _names(query) & {"state", "setup_code"}
    installation_id = _installation(values)
    action = values.get("setup_action", "")
    if not given:
        return SetupReturn(installation_id, action)
    _check_state(values.get("state", ""), state)
    if "setup_code" not in given:
        raise SetupUnavailableError("Kopexa could not issue a setup code")
    code = values.get("setup_code", "")
    if not re.fullmatch(r"[\x21-\x7e]{1,500}", code):
        raise InvalidInputError("the return has no usable setup code", field="setup_code")
    return SetupReturn(installation_id, action, code)


def _installation(values: Mapping[str, str]) -> str:
    installation_id = values.get("installation_id", "")
    if not re.fullmatch(_INSTALLATION, installation_id):
        raise InvalidInputError("the return names no installation", field="installation_id")
    return installation_id


def _check_state(given: str, kept: str | None) -> None:
    if (
        not isinstance(kept, str)
        or not _is_text(kept)
        or not kept
        or not hmac.compare_digest(given.encode("utf-8", "surrogatepass"), kept.encode())
    ):
        raise InvalidInputError("this return does not belong to this session", field="state")


def _names(query: str | Mapping[str, str]) -> set[str]:
    if not isinstance(query, str):
        return set(query)
    try:
        return set(parse_qs(query.removeprefix("?"), keep_blank_values=True, max_num_fields=50))
    except ValueError:
        return set()


def _is_text(value: object) -> bool:
    """Whether it is a str that can be encoded."""
    try:
        return isinstance(value, str) and value.encode() is not None
    except UnicodeEncodeError:
        return False


def _values(query: str | Mapping[str, str]) -> dict[str, str]:
    if not isinstance(query, str):
        return {k: v for k, v in query.items() if isinstance(v, str)}
    try:
        parsed = parse_qs(query.removeprefix("?"), max_num_fields=50)
    except ValueError:
        return {}
    # A parameter given twice is ambiguous, so it counts as missing.
    return {name: found[0] for name, found in parsed.items() if len(found) == 1}


def _check_url(field: str, url: str) -> None:
    if not url:
        return
    try:
        parts = urlsplit(url)
        # Reading the port raises ValueError if it is none.
        fine = parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0
    except ValueError:
        fine = False
    if not fine:
        raise InvalidInputError(f"{field} is not an http or https address", field=field)


def _check_public(field: str, url: str) -> None:
    """For addresses that Kopexa's servers call."""
    parts = urlsplit(url)
    if url and (parts.scheme != "https" or parts.username or parts.hostname in _LOCAL):
        raise InvalidInputError(
            f"{field} must be https, public and without a password", field=field
        )


def _origin(app_url: str) -> str:
    _check_url("app_url", app_url or "-")
    parts = urlsplit(app_url)
    if parts.scheme != "https" and parts.hostname not in _LOCAL:
        raise InvalidInputError("app_url must be https", field="app_url")
    return f"{parts.scheme}://{parts.netloc}"
