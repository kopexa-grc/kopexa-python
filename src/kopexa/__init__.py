"""Python SDK for the Kopexa API."""

from ._version import VERSION as __version__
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
    UncertainError,
)
from .keys import AppKey
from .manifest import AppManifest, install_link, new_state, read_installation, read_registration

__all__ = [
    "APIError",
    "AppKey",
    "AppManifest",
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
    "UncertainError",
    "__version__",
    "install_link",
    "new_state",
    "read_installation",
    "read_registration",
]
