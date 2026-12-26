"""Checks what a caller passes in, before anything is sent."""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping, Sequence
from typing import Any

from ._generated.fields import CLEARABLE, ENUMS, FIELDS, NESTED
from .errors import InvalidInputError

_ID = re.compile(r"[A-Za-z0-9_~-][A-Za-z0-9._~-]*")


def space_path(space: str) -> str:
    """``spaces/123`` or ``123``."""
    if isinstance(space, str) and "/" not in space:
        space = f"spaces/{space}"
    return resource_path(space, "spaces/*")


def resource_path(name: str, pattern: str) -> str:
    """The path of a record, if ``name`` looks like ``pattern``. IDs hold nothing
    that means something in a URL, so no name can lead to another path."""
    parts = name.split("/") if isinstance(name, str) else []
    expected = pattern.split("/")
    if len(parts) != len(expected) or not all(
        _ID.fullmatch(part) if want == "*" else part == want
        for part, want in zip(parts, expected, strict=True)
    ):
        raise InvalidInputError(f"{name!r} is not a name like {pattern.replace('*', '...')}")
    return "/v1/" + name


def _known(kind: str, key: object, path: str, allow_unknown: bool) -> tuple[bool, str]:
    if not isinstance(key, str):
        raise InvalidInputError(f"the field names of {kind} are texts, not {key!r}")
    entry = FIELDS[kind].get(key)
    if entry is not None:
        return entry
    if allow_unknown:
        return True, "*"
    close = difflib.get_close_matches(key, FIELDS[kind], n=1, cutoff=0.5)
    hint = f"; did you mean {close[0]}?" if close else ""
    raise InvalidInputError(f"{kind} has no field {path + key}{hint}", field=path + key)


def check(kind: str, record: object, *, allow_unknown: bool, path: str = "") -> dict[str, Any]:
    """A copy of the record for creating or upserting it."""
    if not isinstance(record, Mapping):
        raise InvalidInputError(f"{path or kind} is a dictionary, not {type(record).__name__}")
    clearable = CLEARABLE.get(kind, ())
    cleared: list[str] = []
    result: dict[str, Any] = {}
    for key, value in record.items():
        writable, inner = _known(kind, key, path, allow_unknown)
        if not writable:
            raise InvalidInputError(f"only Kopexa writes {path + key}", field=path + key)
        if value is None:
            if key not in clearable:
                raise InvalidInputError(
                    f"{path + key} is None: leave it out to keep it, send it empty to clear it",
                    field=path + key,
                )
            cleared.append(key)
        elif key == "clearFields" and clearable:
            result[key] = _clear_fields(value)
        else:
            result[key] = _inside(inner, value, allow_unknown, path + key)
    if cleared:
        named = str(result.get("clearFields", "")).split(",")
        result["clearFields"] = ",".join(dict.fromkeys([*filter(None, named), *cleared]))
    return result


def _clear_fields(value: object) -> str:
    names = [value] if isinstance(value, str) else value
    if not isinstance(names, Sequence) or not all(isinstance(name, str) for name in names):
        raise InvalidInputError("clearFields is a list of field names", field="clearFields")
    return ",".join(names)


def _inside(inner: str, value: object, allow_unknown: bool, path: str) -> object:
    if inner in ("", "*"):
        return value
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return [
            _enum(inner, item, allow_unknown, f"{path}[{index}]")
            if inner in ENUMS
            else check(inner, item, allow_unknown=allow_unknown, path=f"{path}[{index}].")
            for index, item in enumerate(value)
        ]
    if inner in ENUMS:
        return _enum(inner, value, allow_unknown, path)
    return check(inner, value, allow_unknown=allow_unknown, path=path + ".")


def _enum(kind: str, value: object, allow_unknown: bool, path: str) -> object:
    """Kopexa drops a value it does not know without a word, and an update would
    then clear the field."""
    known = ENUMS[kind]
    if value in known or (allow_unknown and isinstance(value, str)):
        return value
    text = str(value).upper()
    close = [name for name in known if name.endswith("_" + text)]
    close = close or difflib.get_close_matches(text, known, n=1)
    hint = f"did you mean {close[0]}?" if close else f"known are {', '.join(known)}"
    raise InvalidInputError(f"{path} cannot be {value!r}; {hint}", field=path)


def changes(
    kind: str,
    record: object,
    mask: Sequence[str] | None,
    *,
    allow_unknown: bool,
) -> tuple[str, dict[str, Any]]:
    """The update mask and the body for an update. ``None`` clears a field: it is
    in the mask and not in the body."""
    if not isinstance(record, Mapping):
        raise InvalidInputError(f"changes is a dictionary, not {type(record).__name__}")
    paths: list[str] = []
    body: dict[str, Any] = {}
    for key, value in record.items():
        writable, inner = _known(kind, key, "", allow_unknown)
        if not writable:
            raise InvalidInputError(f"only Kopexa writes {key}", field=key)
        if key in NESTED.get(kind, ()):
            if value is None:
                paths += [f"{key}.{name}" for name, (free, _) in FIELDS[inner].items() if free]
                continue
            if not isinstance(value, Mapping):
                raise InvalidInputError(f"{key} is a dictionary", field=key)
            present = {name: item for name, item in value.items() if item is not None}
            body[key] = check(inner, present, allow_unknown=allow_unknown, path=key + ".")
            for name in value:
                if not _known(inner, name, key + ".", allow_unknown)[0]:
                    raise InvalidInputError(f"only Kopexa writes {key}.{name}", field=key)
                paths.append(f"{key}.{name}")
            continue
        if key != "etag":  # says what was read, and is not itself a change
            paths.append(key)
        if value is not None:
            body[key] = _inside(inner, value, allow_unknown, key)
    if mask is not None:
        if isinstance(mask, str) or not all(isinstance(path, str) for path in mask):
            raise InvalidInputError("update_mask is a list of field names")
        paths = list(mask)
    if not paths:
        raise InvalidInputError("nothing to change")
    return ",".join(paths), body
