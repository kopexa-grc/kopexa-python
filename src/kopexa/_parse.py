"""Turns headers and bodies of answers into values. Nothing here ever raises."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any

from .errors import (
    APIError,
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
)

MAX_SECONDS = 86_400
_DIGITS = re.compile(r"[0-9]{1,9}")
_SECRETS = re.compile(r"kp[ix]_[^\s\"'<>]+|eyJ[\w-]+(?:\.[\w-]*)*")
_CODES = {
    1: "CANCELLED",
    2: "UNKNOWN",
    3: "INVALID_ARGUMENT",
    4: "DEADLINE_EXCEEDED",
    5: "NOT_FOUND",
    6: "ALREADY_EXISTS",
    7: "PERMISSION_DENIED",
    8: "RESOURCE_EXHAUSTED",
    9: "FAILED_PRECONDITION",
    10: "ABORTED",
    11: "OUT_OF_RANGE",
    12: "UNIMPLEMENTED",
    13: "INTERNAL",
    14: "UNAVAILABLE",
    15: "DATA_LOSS",
    16: "UNAUTHENTICATED",
}
_CLASSES: dict[int, type[APIError]] = {
    400: InvalidRequestError,
    401: AuthenticationError,
    403: PermissionDeniedError,
    404: NotFoundError,
    409: ConflictError,
    429: RateLimitError,
}


def seconds(value: str | None) -> float | None:
    """A whole number of seconds up to a day; anything else is None."""
    text = (value or "").strip()
    if not _DIGITS.fullmatch(text):
        return None
    number = int(text)
    return float(number) if number <= MAX_SECONDS else None


def http_date(value: str | None) -> float | None:
    """An HTTP date as a Unix time."""
    try:
        return parsedate_to_datetime((value or "").strip()).timestamp()
    except (ValueError, TypeError, OverflowError, IndexError, OSError):
        return None


def retry_after(value: str | None, now: float) -> float | None:
    """``Retry-After``: seconds, or a date. A date in the past means now."""
    number = seconds(value)
    if number is not None:
        return number
    date = http_date(value)
    if date is None or date - now > MAX_SECONDS:
        return None
    return max(0.0, date - now)


@dataclass(frozen=True, slots=True)
class RateLimit:
    limit: int | None
    remaining: int | None
    reset: float | None


def rate_limit(headers: Mapping[str, str]) -> RateLimit:
    def number(name: str) -> int | None:
        text = (headers.get(name) or "").strip()
        return int(text) if _DIGITS.fullmatch(text) else None

    return RateLimit(
        number("RateLimit-Limit"),
        number("RateLimit-Remaining"),
        seconds(headers.get("RateLimit-Reset")),
    )


def json_object(body: bytes) -> dict[str, Any] | None:
    """The body as a JSON object, or None if it is anything else."""
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def excerpt(body: bytes) -> str:
    """The first 200 characters, on one line and without anything secret."""
    text = " ".join(body[:4000].decode("utf-8", "replace").split())
    return _SECRETS.sub("[removed]", text)[:200]


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def error_code(body: bytes) -> str:
    """The code of a ``google.rpc.Status`` body, or empty."""
    code = (json_object(body) or {}).get("code")
    return _CODES.get(code, "") if isinstance(code, int) else ""


def api_error(status: int, headers: Mapping[str, str], body: bytes, now: float) -> APIError:
    """The error for an answer of the API or of the token endpoint."""
    data = json_object(body) or {}
    kind = _CLASSES.get(status, ServerError if status >= 500 else APIError)
    wait = retry_after(headers.get("Retry-After"), now)

    if isinstance(data.get("error"), str):  # OAuth, RFC 6749 section 5.2
        code = data["error"]
        description = _text(data.get("error_description"))
        if code in ("invalid_client", "invalid_grant", "invalid_dpop_proof"):
            kind = AuthenticationError
        return _with_skew(
            kind(
                f"{code}: {excerpt(description.encode())}" if description else code,
                status=status,
                code=code,
                reason=description if code == "access_denied" else "",
                retry_after=wait,
            ),
            headers,
            now,
        )

    raw = data.get("details")
    details = [d for d in raw if isinstance(d, dict)] if isinstance(raw, list) else []
    reason, field, metadata = "", "", dict[str, str]()
    for detail in details:
        if isinstance(detail.get("reason"), str) and not reason:
            reason = detail["reason"]
            if isinstance(detail.get("metadata"), dict):
                metadata = {k: v for k, v in detail["metadata"].items() if isinstance(v, str)}
        violations = detail.get("fieldViolations")
        if isinstance(violations, list) and violations and isinstance(violations[0], dict):
            field = field or _text(violations[0].get("field"))

    message = excerpt(_text(data.get("message")).encode("utf-8", "replace")) or excerpt(body)
    code = error_code(body)
    return _with_skew(
        kind(
            f"{code or f'HTTP {status}'}: {message}" if message else code or f"HTTP {status}",
            status=status,
            code=code,
            reason=reason,
            field=field,
            metadata=metadata,
            details=details,
            retry_after=wait,
        ),
        headers,
        now,
    )


def _with_skew(error: APIError, headers: Mapping[str, str], now: float) -> APIError:
    if isinstance(error, AuthenticationError):
        date = http_date(headers.get("Date"))
        if date is not None:
            error.clock_skew = round(date - now)
            if abs(error.clock_skew) >= 30:
                side = "behind" if error.clock_skew > 0 else "ahead of"
                error.args = (
                    f"{error.args[0]} (the clock of this machine is {abs(error.clock_skew):.0f} "
                    f"seconds {side} Kopexa's; at most 30 are allowed)",
                )
    return error
