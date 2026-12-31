"""Python SDK for the Kopexa API."""

from importlib.metadata import version

from .client import Kopexa
from .errors import (
    APIError,
    AuthenticationError,
    ConfigurationError,
    ConflictError,
    ConnectionError,
    InvalidInputError,
    InvalidRequestError,
    KopexaError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
    SetupRefusedError,
    SetupUnavailableError,
    UncertainError,
    WebhookRefusedError,
    WebhookUnavailableError,
)
from .keys import AppKey
from .manifest import (
    AppManifest,
    SetupReturn,
    install_link,
    new_state,
    read_installation,
    read_registration,
    read_setup,
)
from .setup import AppSetup
from .webhooks import WebhookEvent, Webhooks

__version__ = version("kopexa")

__all__ = [
    "APIError",
    "AppKey",
    "AppManifest",
    "AppSetup",
    "AuthenticationError",
    "ConfigurationError",
    "ConflictError",
    "ConnectionError",
    "InvalidInputError",
    "InvalidRequestError",
    "Kopexa",
    "KopexaError",
    "NotFoundError",
    "PermissionDeniedError",
    "RateLimitError",
    "ServerError",
    "SetupRefusedError",
    "SetupReturn",
    "SetupUnavailableError",
    "UncertainError",
    "WebhookEvent",
    "WebhookRefusedError",
    "WebhookUnavailableError",
    "Webhooks",
    "__version__",
    "install_link",
    "new_state",
    "read_installation",
    "read_registration",
    "read_setup",
]
