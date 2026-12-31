"""Everything the SDK raises.

Attributes always have a default, so that every error survives ``pickle``: job
queues store them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class KopexaError(Exception):
    """Base of all errors of this package."""

    confirmed: int | None = None
    """In a batch: how many records Kopexa had answered before this error."""


class ConfigurationError(KopexaError):
    """The client cannot work with these settings. Raised before any call."""


class InvalidInputError(KopexaError, ValueError):
    """The arguments of a call are wrong. Raised before the call."""

    def __init__(self, message: str = "", *, field: str = "") -> None:
        super().__init__(message)
        self.field = field


class ConnectionError(KopexaError):
    """Kopexa was not reached, or a read got no usable answer. Nothing was changed."""


class UncertainError(KopexaError):
    """A write was sent, but nobody knows whether Kopexa carried it out.

    Look before you send it again.
    """

    def __init__(self, message: str = "", *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class APIError(KopexaError):
    """Kopexa refused the call. Branch on the class, ``code`` and ``reason``."""

    def __init__(
        self,
        message: str = "",
        *,
        status: int = 0,
        code: str = "",
        reason: str = "",
        field: str = "",
        metadata: Mapping[str, str] | None = None,
        details: list[dict[str, Any]] | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.reason = reason
        self.field = field
        self.metadata = dict(metadata or {})
        self.details = details or []
        self.retry_after = retry_after


class AuthenticationError(APIError):
    """Kopexa does not accept the login.

    ``clock_skew`` is how many seconds Kopexa's clock is ahead of this one, if
    known. More than 30 either way makes every login fail.
    """

    clock_skew: float | None = None


class SetupRefusedError(APIError):
    """Kopexa does not confirm the person at the setup URL.

    The code is wrong, expired or used, or the person may not manage apps. Start
    again with a new ``state``.
    """


class SetupUnavailableError(KopexaError):
    """Kopexa cannot confirm anybody right now.

    Show an error with a button to try again. Do not redirect to Kopexa by
    yourself: that can become a loop.
    """

    def __init__(self, message: str = "", *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class WebhookRefusedError(KopexaError):
    """This message is not from Kopexa, not for your app or too old. Do not use it.

    Answer with 401.
    """


class WebhookUnavailableError(KopexaError):
    """Kopexa's public keys cannot be loaded, so the message cannot be checked.

    Answer with 503: Kopexa sends the message again.
    """


class PermissionDeniedError(APIError):
    """The app or token may not do this."""


class NotFoundError(APIError):
    """The record does not exist, or lies outside the installation."""


class ConflictError(APIError):
    """Another record is in the way, or somebody changed this one meanwhile."""


class InvalidRequestError(APIError):
    """Kopexa refuses the content of the call; ``field`` names the field."""


class RateLimitError(APIError):
    """The limit is used up for longer than ``max_wait``; see ``retry_after``."""


class ServerError(APIError):
    """Kopexa failed, also after trying again."""
