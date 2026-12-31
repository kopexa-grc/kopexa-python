"""What the generated classes are made of: single calls, pages and batches."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

from . import _input
from ._transport import Param, Transport, encode
from .errors import InvalidInputError, KopexaError, UncertainError

BATCH = 200
MAX_BYTES = 4_000_000
"""Of the records of one call. Kopexa takes bodies of up to 4 MiB."""


class Resource:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    # -- one call: reads and what can be repeated -------------------------------

    def _get(self, path: str) -> dict[str, Any]:
        return self._transport.call("GET", path).data

    def _delete(self, path: str) -> None:
        self._transport.call("DELETE", path, keyed=True)

    def _update(
        self,
        path: str,
        kind: str,
        changes: object,
        mask: Sequence[str] | None,
        allow_unknown: bool,
    ) -> dict[str, Any]:
        paths, body = _input.changes(kind, changes, mask, allow_unknown=allow_unknown)
        params: dict[str, Param] = {"updateMask": paths}
        return self._transport.call("PATCH", path, params=params, body=body, keyed=True).data

    # -- one call that must not run twice: its key lets Kopexa see a repetition ----

    def _create(self, path: str, kind: str, record: object, allow_unknown: bool) -> dict[str, Any]:
        body = _input.check(kind, record, allow_unknown=allow_unknown)
        return self._transport.call("POST", path, body=body, repeatable=False, keyed=True).data

    def _act(self, path: str, body: dict[str, object]) -> dict[str, Any]:
        return self._transport.call("POST", path, body=body, repeatable=False, keyed=True).data

    # -- lists --------------------------------------------------------------------

    def _all(self, path: str, items: str) -> list[Any]:
        return _items(self._transport.call("GET", path).data, items)

    def _page(self, path: str, params: Mapping[str, Param]) -> dict[str, Any]:
        return self._transport.call("GET", path, params=params).data

    def _iterate(self, path: str, items: str, params: Mapping[str, Param]) -> Iterator[Any]:
        seen: set[str] = set()
        token: str | None = None
        while True:
            page = self._page(path, {**params, "pageToken": token})
            yield from _items(page, items)
            token = page.get("nextPageToken")
            if not token:
                return
            if not isinstance(token, str):
                raise KopexaError("the answer has no usable nextPageToken")
            if token in seen:
                raise KopexaError("Kopexa sent the same page token twice")
            seen.add(token)

    # -- batches --------------------------------------------------------------------

    def _batch(
        self,
        path: str,
        items: str,
        kind: str,
        records: Iterable[object],
        allow_unknown: bool,
    ) -> Iterator[dict[str, Any]]:
        if isinstance(records, Mapping | str | bytes) or not isinstance(records, Iterable):
            raise InvalidInputError("records is a list of dictionaries")
        return self._send_batches(path, items, kind, iter(records), allow_unknown)

    def _send_batches(
        self,
        path: str,
        items: str,
        kind: str,
        records: Iterator[object],
        allow_unknown: bool,
    ) -> Iterator[dict[str, Any]]:
        confirmed = 0
        held: tuple[object, bytes] | None = None  # read, but too large for the last call
        while True:
            batch: list[object] = []
            parts: list[bytes] = []
            size = 0
            try:
                while len(batch) < BATCH:
                    if held is None:
                        try:
                            record = next(records)
                        except StopIteration:
                            break
                        checked = _input.check(
                            kind,
                            record,
                            allow_unknown=allow_unknown,
                            path=f"records[{confirmed + len(batch)}].",
                        )
                        held = record, encode(checked)
                    if batch and size + len(held[1]) + 1 > MAX_BYTES:
                        break
                    batch.append(held[0])
                    parts.append(held[1])
                    size += len(held[1]) + 1
                    held = None
                if not batch:
                    return
                body = b'{"%s":[%s]}' % (items.encode(), b",".join(parts))
                reply = self._transport.call("POST", path, body=body)
                results = _items(reply.data, "results")
                if len(results) != len(batch):
                    raise UncertainError(
                        f"Kopexa answered {len(results)} results for {len(batch)} records"
                    )
            except KopexaError as error:
                error.confirmed = confirmed
                raise
            for record, result in zip(batch, results, strict=True):
                yield {**result, "record": record, "repeated": reply.repeated}
            confirmed += len(batch)


def _items(data: dict[str, Any], name: str) -> list[Any]:
    value = data.get(name) or []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise KopexaError(f"the answer has no usable {name}")
    return value
