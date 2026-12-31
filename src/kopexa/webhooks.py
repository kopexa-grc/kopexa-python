"""Checks that a webhook is from Kopexa and for this app, and reads it.

Kopexa signs with Ed25519, in the asymmetric scheme ``v2a`` of Standard Webhooks.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import threading
import weakref
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ._clock import Clock
from ._http import HTTP, Answer
from .client import API_URL, _api_url, _check_connection
from .errors import (
    ConfigurationError,
    InvalidInputError,
    WebhookRefusedError,
    WebhookUnavailableError,
)

_TOLERANCE = 5 * 60
_FRESH = 5 * 60
_USABLE = 60 * 60
"""How long keys serve while newer ones cannot be loaded. After a leak Kopexa takes
a key away, so they must not serve forever."""
_PAUSE = 30
"""Between two requests for the keys, whoever sends us forged signatures."""
_MAX_SIGNATURES = 10


@dataclass(frozen=True, slots=True, kw_only=True)
class WebhookEvent:
    """What happened. It names the record, never its values: read them with the API."""

    id: str
    """The same when Kopexa sends the message again. Remember it to skip those."""
    type: str
    """For example ``com.kopexa.asset.updated``. Ignore types you do not know."""
    resource: str
    """The record's ``name`` in the API, for example ``spaces/123/assets/456``."""
    space: str
    """The space's ``name`` in the API, for example ``spaces/123``."""
    time: datetime | None
    """When it happened. Messages can arrive in another order."""
    installation_id: str
    """The ``installation_id`` to make a client with."""
    changed_fields: tuple[str, ...]
    """The fields of the API that changed. Empty unless it is an update."""
    actor_type: str
    """``USER``, ``APP``, ``API_TOKEN`` or ``SYSTEM``."""
    actor_id: str
    """Who did it; empty for ``SYSTEM``."""


class Webhooks:
    """Receives the webhooks of your app.

    Keep one for the whole process, from as many threads as you like: it loads
    Kopexa's public keys when it needs them and keeps them::

        webhooks = Webhooks(app_id="482913057")

        def receive(request):
            try:
                event = webhooks.verify(request.body, request.headers)
            except WebhookRefusedError:
                return HttpResponse(status=401)
            except WebhookUnavailableError:
                return HttpResponse(status=503)
            queue(event.id, event.type, event.resource, event.installation_id)
            return HttpResponse(status=204)

    Answer within ten seconds and do the work afterwards. ``verify`` can wait for the
    keys: in async code call it with ``await asyncio.to_thread(webhooks.verify, ...)``.
    """

    def __init__(
        self,
        *,
        app_id: str,
        api_url: str = API_URL,
        timeout: tuple[float, float] = (3, 5),
        proxies: Mapping[str, str] | None = None,
        ca_bundle: str | None = None,
        clock: Clock | None = None,
    ) -> None:
        """For the parameters see :class:`Kopexa`. No private key is needed."""
        if not isinstance(app_id, str) or not re.fullmatch(r"[0-9]+", app_id):
            raise ConfigurationError("app_id has digits only")
        _check_connection(timeout, proxies, ca_bundle)
        self._app_id = app_id
        self._url = f"{_api_url(api_url)}/.well-known/webhook-jwks.json"
        self._clock = clock or Clock()
        self._http = HTTP(
            clock=self._clock,
            timeout=timeout,
            proxies=proxies,
            ca_bundle=ca_bundle,
            user_agent=f"kopexa-python/{version('kopexa')}",
        )
        self._keys: tuple[Ed25519PublicKey, ...] = ()
        self._loaded = self._asked = float("-inf")
        self._lock = threading.Lock()
        _receivers.add(self)

    def verify(self, body: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        """Returns the event if Kopexa sent this message to your app.

        ``body`` is the raw body, before any JSON parser: ``request.body`` in
        Django, ``request.get_data()`` in Flask, ``await request.body()`` in
        FastAPI. ``headers`` are the headers of the request.

        Raises WebhookRefusedError: answer 401. Raises WebhookUnavailableError:
        answer 503, and Kopexa sends it again. A message can arrive more than
        once; its ``id`` stays the same.
        """
        if not isinstance(body, bytes | bytearray | memoryview):
            raise InvalidInputError("body is the raw body in bytes, not parsed", field="body")
        body = bytes(body)
        given = {str(name).lower(): value for name, value in headers.items()}
        message_id = _header(given, "webhook-id")
        timestamp = _header(given, "webhook-timestamp")
        # Without a dot, or parts of the signed text could change places.
        if not re.fullmatch(r"[\x21-\x2d\x2f-\x7e]{1,200}", message_id):
            raise WebhookRefusedError("webhook-id is missing or wrong")
        if not re.fullmatch(r"[0-9]{1,12}", timestamp):
            raise WebhookRefusedError("webhook-timestamp is missing or wrong")
        if abs(self._clock.time() - int(timestamp)) > _TOLERANCE:
            raise WebhookRefusedError("the message is too old, or a clock is wrong")
        signatures = _signatures(_header(given, "webhook-signature"))
        if not signatures:
            raise WebhookRefusedError("webhook-signature has no v2a signature")
        signed = f"{self._app_id}.{message_id}.{timestamp}.".encode() + body
        self._check(signatures, hashlib.sha256(signed).digest())
        return _event(message_id, body)

    def _check(self, signatures: list[bytes], digest: bytes) -> None:
        now = self._clock.monotonic()
        if now - self._loaded >= _FRESH:
            # Nobody waits for another thread's request while there are keys to go on with.
            self._load(self._loaded, wait=now - self._loaded >= _USABLE)
        keys, loaded = self._keys, self._loaded
        if not keys or self._clock.monotonic() - loaded >= _USABLE:
            raise WebhookUnavailableError("Kopexa's public keys cannot be loaded")
        if _fits(keys, signatures, digest):
            return
        # Perhaps Kopexa signs with a new key.
        if not self._load(loaded):
            raise WebhookUnavailableError("Kopexa's public keys cannot be loaded")
        if self._keys is keys or not _fits(self._keys, signatures, digest):
            raise WebhookRefusedError("no signature is by Kopexa for this app")

    def _load(self, seen: float, *, wait: bool = True) -> bool:
        """Loads the keys, unless somebody did since ``seen`` or just now. False if
        that failed, or if another thread is at it and we do not ``wait``."""
        if not self._lock.acquire(blocking=wait):
            return False
        try:
            if self._loaded != seen:
                return True
            now = self._clock.monotonic()
            if now - self._asked < _PAUSE:
                return self._loaded == self._asked
            self._asked = now
            answer = self._http.send("GET", self._url, headers={})
            keys = _keys(answer.body) if isinstance(answer, Answer) and answer.status == 200 else ()
            if not keys:
                self._asked = self._clock.monotonic()  # the pause starts after a slow failure
                return False
            self._keys = keys
            self._loaded = now
            return True
        finally:
            self._lock.release()

    def _reset_after_fork(self) -> None:
        self._lock = threading.Lock()
        self._asked = self._loaded  # the parent's request is none of ours
        self._http.reset_after_fork()

    def __repr__(self) -> str:
        return f"<Webhooks of app {self._app_id}>"


def _header(given: Mapping[str, Any], name: str) -> str:
    value = given.get(name)
    return value.strip(" \t") if isinstance(value, str) else ""


def _signatures(header: str) -> list[bytes]:
    found = []
    for part in header.split()[:_MAX_SIGNATURES]:
        scheme, _, value = part.partition(",")
        if scheme != "v2a":
            continue
        try:
            signature = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            continue
        if len(signature) == 64:
            found.append(signature)
    return found


def _fits(keys: tuple[Ed25519PublicKey, ...], signatures: list[bytes], digest: bytes) -> bool:
    for signature in signatures:
        for key in keys:
            try:
                key.verify(signature, digest)
            except InvalidSignature:
                continue
            return True
    return False


def _keys(body: bytes) -> tuple[Ed25519PublicKey, ...]:
    """The Ed25519 keys of a key set; others are left out."""
    try:
        listed = json.loads(body)["keys"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return ()
    found = []
    for jwk in listed if isinstance(listed, list) else ():
        if not isinstance(jwk, dict) or (jwk.get("kty"), jwk.get("crv")) != ("OKP", "Ed25519"):
            continue
        x = jwk.get("x")
        try:
            raw = base64.urlsafe_b64decode(f"{x}==") if isinstance(x, str) else b""
            found.append(Ed25519PublicKey.from_public_bytes(raw))
        except ValueError:
            continue
    return tuple(found)


def _event(message_id: str, body: bytes) -> WebhookEvent:
    try:
        message = json.loads(body)
    except (ValueError, RecursionError):
        message = None
    if not isinstance(message, dict):
        raise WebhookRefusedError("the message is no JSON object")

    def text(holder: Any, name: str) -> str:
        value = holder.get(name) if isinstance(holder, dict) else None
        return value if isinstance(value, str) else ""

    data = message.get("data")
    data = data if isinstance(data, dict) else {}
    fields = data.get("changedFields")
    resource = text(message, "subject")
    space = re.match(r"spaces/[^/]+", resource)
    return WebhookEvent(
        id=message_id,
        type=text(message, "type"),
        resource=resource,
        space=space[0] if space else "",
        time=_time(text(message, "time")),
        installation_id=text(data, "installation"),
        changed_fields=tuple(f for f in fields if isinstance(f, str))
        if isinstance(fields, list)
        else (),
        actor_type=text(data.get("actor"), "type"),
        actor_id=text(data.get("actor"), "id"),
    )


def _time(value: str) -> datetime | None:
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


_receivers: weakref.WeakSet[Webhooks] = weakref.WeakSet()


def _after_fork() -> None:
    for receiver in list(_receivers):
        receiver._reset_after_fork()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)
