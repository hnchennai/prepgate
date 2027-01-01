# SPDX-License-Identifier: Apache-2.0
"""Append-only, hash-chained lineage log."""

import hashlib
import json
import math
import os
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from prepgate_engine import __version__
from prepgate_engine.errors import EngineError, ErrorCode

LINEAGE_NAME = "lineage.jsonl"
GENESIS_HASH = "0" * 64
EVENT_KEYS = frozenset(
    {
        "seq",
        "timestamp",
        "run_id",
        "step",
        "column",
        "operation",
        "parameters",
        "rows_affected",
        "engine_version",
        "config_hashes",
        "prev_hash",
        "hash",
    }
)

# Caps on what one event may hold. A lineage line is a record, not a place for data.
MAX_NAME = 64  # step, operation, parameter key
MAX_TEXT = 256  # string parameter value, list item, column name
MAX_LIST = 64

type ParameterValue = int | float | bool | str | list[str] | None


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def event_hash(event_without_hash: Mapping[str, object]) -> str:
    return hashlib.sha256(canonical_json(event_without_hash).encode("utf-8")).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _clean_text(value: object, limit: int, *, allow_empty: bool = True) -> bool:
    """A str within `limit`, with no control character and no lone surrogate."""
    return (
        isinstance(value, str)
        and len(value) <= limit
        and (allow_empty or bool(value))
        and not any(unicodedata.category(char) in ("Cc", "Cs") for char in value)
    )


def _parameter_allowed(key: object, value: object) -> bool:
    if not _clean_text(key, MAX_NAME, allow_empty=False):
        return False
    if value is None or isinstance(value, bool | int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, str):
        return _clean_text(value, MAX_TEXT)
    return (
        isinstance(value, list)
        and len(value) <= MAX_LIST
        and all(_clean_text(item, MAX_TEXT) for item in value)
    )


@dataclass(frozen=True)
class ChainReport:
    """Result of a chain check. `broken_line` counts from 1. No line content is kept."""

    ok: bool
    events: int
    broken_line: int | None = None
    reason: str | None = None
    head_hash: str | None = None
    run_id: str | None = None


class LineageWriter:
    """Writes one JSON line per event. It only ever appends, and syncs each line to disk.

    PII rule for `parameters`: every value must come from config or from a constant in
    code, for example a rule id, a threshold or a format name. Counts and whole-file
    digests are fine. A value read from a cell is never a parameter, not even one cell,
    not even shortened. The checks below (int, float, bool, None, short str, short list
    of short str, no control characters) block frames, series, nested data and long
    text. They cannot tell a config string from a cell string. That part is on the
    author of the step, and the canary test backs it up.

    A log that ends in a partial line comes from a crashed run. The writer refuses to
    add to it and does not repair it. A crashed run is finished. Start a new one in a
    fresh output folder. The same holds for a line of its own that it could not finish
    (a full disk): once bytes of it may be in the file, nothing is added after them.
    """

    def __init__(
        self,
        path: Path,
        *,
        run_id: str,
        config_hashes: Mapping[str, str],
        engine_version: str = __version__,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.path = path
        self.run_id = run_id
        self._config_hashes = dict(config_hashes)
        self._engine_version = engine_version
        self._clock = clock
        self._next_seq = 0
        self._prev_hash = GENESIS_HASH
        self._emitted: list[tuple[int, str, str | None]] = []
        self._cut = False  # a write failed, and part of its line may be in the file
        if path.exists() and path.stat().st_size > 0:
            self._resume()

    def _resume(self) -> None:
        report = verify_chain(self.path)
        if report.reason == "partial_line":
            raise EngineError(ErrorCode.LINEAGE_PARTIAL_LINE)
        if not report.ok or report.head_hash is None:
            raise EngineError(ErrorCode.LINEAGE_CHAIN_BROKEN)
        if report.run_id != self.run_id:
            raise EngineError(ErrorCode.LINEAGE_RUN_MISMATCH)
        self._next_seq = report.events
        self._prev_hash = report.head_hash

    @property
    def next_seq(self) -> int:
        """Also the number of events in the log."""
        return self._next_seq

    @property
    def head_hash(self) -> str:
        """Hash of the last event. Stored outside the bundle, it anchors the whole log."""
        return self._prev_hash

    def columns_named_since(self, seq: int, step: str) -> set[str]:
        """Columns named by events this writer emitted for `step` from `seq` onward."""
        return {
            column
            for event_seq, event_step, column in self._emitted
            if event_seq >= seq and event_step == step and column is not None
        }

    def frame_event_since(self, seq: int, step: str) -> bool:
        """True when `step` emitted an event with no column (a frame-level event)."""
        return any(
            event_seq >= seq and event_step == step and column is None
            for event_seq, event_step, column in self._emitted
        )

    def _size(self) -> int:
        return self.path.stat().st_size if self.path.exists() else 0

    def emit(
        self,
        *,
        step: str,
        operation: str,
        column: str | None = None,
        parameters: Mapping[str, ParameterValue] | None = None,
        rows_affected: int = 0,
    ) -> dict[str, object]:
        if self._cut:
            raise EngineError(ErrorCode.LINEAGE_PARTIAL_LINE)
        parameters = dict(parameters or {})
        if not all(_parameter_allowed(key, value) for key, value in parameters.items()):
            raise EngineError(ErrorCode.LINEAGE_PARAMETER_REFUSED)
        valid_shape = (
            _clean_text(step, MAX_NAME, allow_empty=False)
            and _clean_text(operation, MAX_NAME, allow_empty=False)
            and (column is None or _clean_text(column, MAX_TEXT))
            and type(rows_affected) is int
            and rows_affected >= 0
        )
        if not valid_shape:
            raise EngineError(ErrorCode.LINEAGE_EVENT_INVALID)

        event: dict[str, object] = {
            "seq": self._next_seq,
            "timestamp": self._clock().astimezone(UTC).isoformat(timespec="microseconds"),
            "run_id": self.run_id,
            "step": step,
            "column": column,
            "operation": operation,
            "parameters": parameters,
            "rows_affected": rows_affected,
            "engine_version": self._engine_version,
            "config_hashes": self._config_hashes,
            "prev_hash": self._prev_hash,
        }
        event["hash"] = event_hash(event)
        before = self._size()
        self._cut = True
        try:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(canonical_json(event) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            self._cut = self._size() != before
            raise
        self._emitted.append((self._next_seq, step, column))
        self._prev_hash = str(event["hash"])
        self._next_seq += 1
        self._cut = False  # last: a Ctrl-C before it must not have this line written again
        return event


def _check_line(raw: bytes, seq: int, prev_hash: str, run_id: str | None) -> str | dict:
    """One complete line. Returns the event, or the reason it is broken."""
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return "not_utf8"
    try:
        event = json.loads(text)
    except ValueError:
        return "not_json"
    if not isinstance(event, dict) or set(event) != EVENT_KEYS:
        return "wrong_fields"
    try:
        # The bytes on disk must be exactly what the writer would write. This catches a
        # repeated key, another key order and added white space, which all parse the same.
        if canonical_json(event) != text:
            return "not_canonical"
    except ValueError:  # a NaN or Infinity literal cannot be canonical JSON
        return "not_canonical"
    if event["seq"] != seq:
        return "seq_mismatch"
    if run_id is not None and event["run_id"] != run_id:
        return "run_id_mismatch"
    if event["prev_hash"] != prev_hash:
        return "prev_hash_mismatch"
    body = {key: value for key, value in event.items() if key != "hash"}
    if event["hash"] != event_hash(body):
        return "hash_mismatch"
    return event


def verify_chain(path: Path) -> ChainReport:
    """Check every line. Report the first broken one.

    What this proves: no line was edited, deleted from the middle, reordered or
    inserted, every line is byte for byte what the writer wrote, and all lines belong
    to one run.

    What it cannot prove, stated plainly:
    - Lines cut from the end. The lines that remain still chain. The manifest records
      the event count and the head hash, and `verify-lineage` checks them by default.
    - A full rewrite. The chain has no key. It catches accidents and partial edits. A
      person who rewrites the whole log and the manifest together is caught only by a
      head hash that was stored outside the bundle (`run` prints it for that purpose).
    """
    pieces = path.read_bytes().split(b"\n")
    partial = pieces.pop()  # empty when the file ends with a newline, as it should
    count = 0
    prev_hash = GENESIS_HASH
    run_id: str | None = None
    for line_number, raw in enumerate(pieces, start=1):
        checked = _check_line(raw, count, prev_hash, run_id)
        if isinstance(checked, str):
            return ChainReport(False, count, line_number, checked)
        prev_hash = checked["hash"]
        run_id = checked["run_id"]
        count += 1
    if partial:
        return ChainReport(False, count, count + 1, "partial_line")
    head = prev_hash if count else None
    return ChainReport(True, count, head_hash=head, run_id=run_id)


def read_events(path: Path) -> list[dict[str, object]]:
    """The events of a log that `verify_chain` has already passed."""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
