# SPDX-License-Identifier: Apache-2.0
"""One logging setup for the engine. JSON lines to stderr.

A log line cannot carry free text. This module enforces it:
- The event name is a member of `LogEvent`. Nothing else is accepted.
- A field value is an int, a float, a bool or None. A str is taken only under a key
  in `STR_FIELD_KEYS`, and only if it looks like a name written in code, or under
  `not_editable_because`, and only if it is one of four fixed words.
- Columns are logged by position (`column_index`), never by name.
- A record that did not come through `log_event` keeps its level and, when it is a
  dotted identifier, its logger name. Its text, arguments and traceback are dropped.
  This covers other libraries and a stray `logger.info(...)` in the engine alike.
- A Python warning keeps its category and line number and loses its text.
"""

import json
import logging
import math
import re
import sys
import warnings
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import TextIO

from prepgate_engine.errors import SAFE_TOKEN, EngineError, ErrorCode, exc_type_name

LOGGER_NAME = "prepgate_engine"

STR_FIELD_KEYS = frozenset(
    {"step", "phase", "code", "exc_type", "run_id", "check_id", "config_file"}
)
# Why a review cannot change (slice 3b-1 fix round 2, item 2). The key takes one of these
# four words and nothing else. `serve.py` has the same four.
NOT_EDITABLE_WORDS = frozenset({"expired", "job_running", "applied", "busy"})
_FIXED_STR_FIELDS = {"not_editable_because": NOT_EDITABLE_WORDS}
_FIELD_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
_DOTTED_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")
_LEVEL_NAMES = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})

type LogField = str | int | float | bool | None


class LogEvent(StrEnum):
    STEP_STARTED = "step_started"
    STEP_COMPLETED = "step_completed"
    STEP_FAILED = "step_failed"
    RUN_FAILED = "run_failed"
    LINEAGE_WRITE_FAILED = "lineage_write_failed"
    CONFIG_REFUSED = "config_refused"
    FILE_LOADED = "file_loaded"
    FILE_REFUSED = "file_refused"
    PROFILE_WRITTEN = "profile_written"
    FINDINGS_WRITTEN = "findings_written"
    PII_DETECTED = "pii_detected"
    GATE_COMPLETED = "gate_completed"
    APPLY_REVIEWED = "apply_reviewed"
    STANDARDISED = "standardised"
    MASKED = "masked"
    EXPORT_WRITTEN = "export_written"
    SCORES_WRITTEN = "scores_written"
    RAW_FILE_DELETED = "raw_file_deleted"
    RAW_FILE_KEPT = "raw_file_kept"
    PACK_WRITTEN = "pack_written"
    WORKSPACE_KEY_CREATED = "workspace_key_created"
    WARNING = "warning"
    UNHANDLED_ERROR = "unhandled_error"
    THREAD_ERROR = "thread_error"
    UNRAISABLE_ERROR = "unraisable_error"
    # The local server (slice 0b-1).
    SERVER_STARTED = "server_started"
    SERVER_STOPPED = "server_stopped"
    SERVER_ERROR = "server_error"
    HTTP_REQUEST = "http_request"
    JOB_STARTED = "job_started"
    JOB_DONE = "job_done"
    JOB_FAILED = "job_failed"
    JOB_CANCELLED = "job_cancelled"
    # Slice 2b-1: the idle sweep, a shutdown that waits, a job a stopped server left.
    RUN_EXPIRED = "run_expired"
    SHUTDOWN_WAITING = "shutdown_waiting"
    JOB_LEFT_RUNNING = "job_left_running"
    SWEEP_FAILED = "sweep_failed"
    RECOVERY_FAILED = "recovery_failed"
    RAW_FOLDER_UNREADABLE = "raw_folder_unreadable"
    RAW_NOTE_SET_ASIDE = "raw_note_set_aside"
    # Slice 3b-1: a review saved through the server, or refused.
    REVIEW_SAVED = "review_saved"
    REVIEW_REFUSED = "review_refused"
    RESIDUAL_PREVIEWED = "residual_previewed"
    # Slice 5b: a whole run deleted, or what of it could not be yet.
    RUN_DELETED = "run_deleted"
    RUN_DELETE_UNFINISHED = "run_delete_unfinished"
    # Its folders are not what a delete needs: links, missing, or on two disks. No delete.
    STORE_NOT_SOUND = "store_not_sound"
    # A set-aside folder that no record names, beside a live run of the same id, removed.
    LEFTOVER_REMOVED = "leftover_removed"


@dataclass(frozen=True)
class _Checked:
    """Marks a record as built by `log_event`. The formatter trusts nothing else."""

    event: LogEvent
    fields: dict[str, LogField]


def _field_allowed(key: str, value: object) -> bool:
    if not isinstance(key, str) or not _FIELD_KEY.fullmatch(key):
        return False
    if value is None or isinstance(value, bool | int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if key in _FIXED_STR_FIELDS:
        return isinstance(value, str) and value in _FIXED_STR_FIELDS[key]
    return isinstance(value, str) and key in STR_FIELD_KEYS and bool(SAFE_TOKEN.fullmatch(value))


class JsonLineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {}
        checked = getattr(record, "prepgate_event", None)
        if isinstance(checked, _Checked):
            payload.update(checked.fields)
            payload["event"] = checked.event.value
        else:
            payload["event"] = "foreign_log"
            if len(record.name) <= 128 and _DOTTED_IDENTIFIER.fullmatch(record.name):
                payload["logger"] = record.name
            if record.exc_info and record.exc_info[0] is not None:
                payload["exc_type"] = exc_type_name(record.exc_info[0])
        known_level = record.levelname in _LEVEL_NAMES
        payload["level"] = record.levelname if known_level else str(record.levelno)
        payload["ts"] = datetime.fromtimestamp(record.created, UTC).isoformat(
            timespec="milliseconds"
        )
        return json.dumps(payload, sort_keys=True)


def _show_warning(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: TextIO | None = None,
    line: str | None = None,
) -> None:
    log_event(
        LogEvent.WARNING,
        level=logging.WARNING,
        exc_type=exc_type_name(category),
        line=lineno,
    )


def setup_logging(stream: TextIO | None = None, level: int = logging.INFO) -> None:
    """Install the one handler. Safe to call again, the old handler is replaced."""
    root = logging.getLogger()
    for old in [h for h in root.handlers if getattr(h, "prepgate_handler", False)]:
        root.removeHandler(old)
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(JsonLineFormatter())
    handler.prepgate_handler = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(logging.WARNING)
    logging.getLogger(LOGGER_NAME).setLevel(level)
    # A handler that fails must not dump the record and its arguments to stderr.
    logging.raiseExceptions = False
    warnings.showwarning = _show_warning


def log_event(event: LogEvent, *, level: int = logging.INFO, **fields: LogField) -> None:
    """Log one event. See the module docstring for what a field may hold."""
    if not isinstance(event, LogEvent):
        raise EngineError(ErrorCode.LOG_EVENT_REFUSED)
    if not all(_field_allowed(key, value) for key, value in fields.items()):
        raise EngineError(ErrorCode.LOG_FIELD_REFUSED)
    logging.getLogger(LOGGER_NAME).log(
        level, event.value, extra={"prepgate_event": _Checked(event, dict(fields))}
    )
