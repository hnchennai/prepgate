# SPDX-License-Identifier: Apache-2.0
"""`prepgate-engine serve`: the engine's HTTP wrapper for the local demo (slice 0b-1).

Spec D30 and D31 (one laptop, network off), AC 13 (the raw file goes after Apply, cancel
or failure), AC 14 (no sentinel in any API response or log) and AC 24 for the local demo
(the engine listens on localhost only and refuses any other origin). The contract with
the web app is `docs/adr/0001-local-engine-http-contract.md`.

- The server binds 127.0.0.1 and nothing else. There is no setting for another address.
- Before any routing, a request is refused with 403 when its Host header is not
  `127.0.0.1:<port>` or `localhost:<port>`, or when it carries an Origin header other
  than the web app's. The refusal never echoes the header.
- A run is a folder `<home>/runs/<run_id>/` that the web app made. The run id must be 32
  lower-case hex characters before any path is built. Every path comes from the home
  folder, the run id and the fixed names below. Nothing a request carries becomes a path,
  a file name or a column name. No route reads a request body: one over
  `MAX_BODY_BYTES` is refused, a smaller one is read and dropped.
- Inspect and Apply run as jobs. A job is the CLI (`prepgate-engine run`) in a child
  process, so a crash in a step cannot take the server down, and cancel is the CLI's own
  SIGTERM path. Apply always passes `--raw-retention delete`: the file in `raw/` is the
  web app's copy of the upload. The child's stdout is dropped. Its stderr is read for
  two things only, the first step starting and the code on its failure line. Neither
  stream reaches a response or the server's log.
- The job's state is written to `<run>/job.json`. A run takes one Inspect, then one
  Apply after a `done` Inspect. At most two jobs run at once.
- Raw file life (constitution, AC 13, D24): a job that ends `failed` or `cancelled`
  leaves no raw file. The CLI deletes it after a failed or cancelled Apply. The server
  deletes what is still there after any failed or cancelled job, through the storage
  adapter, checks it is gone, and records it: in the bundle's lineage when there is one,
  else in `<run>/raw_deletion.json`. Only a `done` Inspect keeps the file, for Apply.
- One server per home folder: a lock file in the home, taken after the port is bound.
- Every response is JSON. An error is `{"error_code", "message"}` with a fixed sentence.

Added in slice 2b-1:
- The idle sweep of spec scenario 8 (D47, T1, T2) runs inside this engine server, not in
  the web app, because only the engine writes lineage. At start and every 60 seconds it
  deletes the raw file of a run whose last job is a `done` Inspect that finished longer
  ago than the idle limit, or of a run with no job whose upload is that old. The deletion
  is recorded as rule 19 records one, with `when: "idle_limit"`, and `expired.json` marks
  the run. Apply on an expired run is refused. A run with a job running is never touched.
- `job.json` holds the step running, the row count once ingest has finished, and the
  child's process id while it runs. Each job's child holds a lock file of its own, so a
  restarted server can tell a live child from a dead one whatever its pid now names.
- `POST /runs/{run_id}/sheets` lists a workbook's worksheets with the CLI's `sheets`.

Added in slice 3b-1:
- `GET /runs/{run_id}/review` answers what Apply would do with the saved review, column
  by column, by position. `PUT` takes the whole draft, checks every field, and writes
  `<run>/reviewed_columns.json` under the runner's lock, beside then renamed. It is the
  one route that reads a body, capped at `MAX_REVIEW_BODY_BYTES`. The engine is the only
  writer of that file from this slice on. Saving does not reset the idle clock.
- Apply is refused with 409 `REVIEW_INCOMPLETE` while the saved review has a choice
  Apply would refuse, before job.json is written. Apply copies Inspect's `columns.json`
  to `<run>/inspect_columns.json` first, so the review stays readable after Apply has
  written its own.

Added in slice 5b (`docs/adr/0001`, "Added in slice 5b"):
- `DELETE /runs/{run_id}` deletes a whole run (D71) and leaves the one record of D73. The
  order, safe to cut anywhere (AC 29): the record, as `not_finished`; the raw file through
  the disposal above; the raw file's facts into the record; the folder out of `runs/` in
  one rename; the tree, following no link; a check that nothing is left; the record, as
  `deleted`. A start finishes what a stopped server left, and each sweep tries again what
  could not be deleted. A run whose delete has begun takes nothing else.
"""

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import signal
import socketserver
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NoReturn

from prepgate_engine import __version__, run_delete
from prepgate_engine.config import load_config
from prepgate_engine.errors import FILE_REFUSALS, EngineError, ErrorCode, exc_type_name
from prepgate_engine.errors import MESSAGES as ENGINE_MESSAGES
from prepgate_engine.ingest.xlsx_reader import has_unshown_character
from prepgate_engine.lineage import LINEAGE_NAME, LineageWriter, read_events, verify_chain
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.manifest import saved_file
from prepgate_engine.pii.config import Recognisers, load_recognisers
from prepgate_engine.pii.text_scanner import NativeScanner
from prepgate_engine.pii.tokens import MaskingSettings, load_masking_settings
from prepgate_engine.preflight import preflight_config
from prepgate_engine.raw_file import (
    OP_DELETED,
    OP_NOT_DELETED,
    PENDING_NAME,
    PENDING_SCHEMA,
    REASON_MOVED,
    STEP_NAME,
    WHEN_AFTER_JOB,
    WHEN_END,
    WHEN_FAILED,
    WHEN_IDLE,
    WHEN_RUN_DELETED,
    WHENS,
    RawRetention,
    load_idle_limit,
    pending_note,
)
from prepgate_engine.review_state import (
    Recorded,
    blocking,
    plans_for,
    read_draft,
    recorded_columns,
    review_body,
)
from prepgate_engine.roles.reviewed import (
    MAX_REVIEWED_BYTES,
    ReviewedColumns,
    outcome_role_elsewhere,
    read_reviewed_columns,
)
from prepgate_engine.settings import Dictionary, load_dictionary, load_ingest_settings
from prepgate_engine.steps import default_pipeline
from prepgate_engine.storage import Fate, LocalFolderStorage, read_small, sync_folder

HOST = "127.0.0.1"
DEFAULT_PORT = 8787
DEFAULT_WEB_ORIGIN = "http://127.0.0.1:3000"
# Defaults for `cd engine && uv run prepgate-engine serve`: relative to the engine folder,
# made absolute at start. A home given by --home or PREPGATE_HOME must be absolute.
HOME_VARIABLE = "PREPGATE_HOME"
DEFAULT_HOME = "../.local/prepgate"
DEFAULT_CONFIG = "../config"
# The local demo has one workspace (spec D1). Its key is found the way every CLI run
# finds one: the environment, PREPGATE_KEY_DIR, then ~/.prepgate/keys.
WORKSPACE_ID = "local"
# `-I`: the child ignores PYTHON* variables and the user site, and does not put its
# working folder on the import path.
ENGINE_COMMAND = (sys.executable, "-I", "-m", "prepgate_engine")
MAX_JOBS = 2
# No route reads a body but `PUT /review`. Far smaller than the CLI's cap for an inputs file.
MAX_BODY_BYTES = 1024
# `PUT /runs/{id}/review` carries the whole draft (slice 3b-1): up to the column cap of
# `ingest.yaml`, each with two typed texts. The cap of the reviewed file the CLI reads.
MAX_REVIEW_BODY_BYTES = MAX_REVIEWED_BYTES
REQUEST_TIMEOUT_SECONDS = 30
SHUTDOWN_SECONDS = 60.0
# While shutdown waits for a child, a log line says so this often (slice 2b-1).
NOTE_SECONDS = 60.0
# How often the main thread looks for a stop signal while the start-up work runs.
STOP_LOOK_SECONDS = 0.1
# The longest wait to take a connection the system has said is there.
ACCEPT_SECONDS = 1.0
# The idle sweep runs at start and then this often (contract T2).
SWEEP_SECONDS = 60.0
# How often a restarted server looks again at a child a stopped server left running.
ORPHAN_POLL_SECONDS = 0.2
# The sheets route waits this long for the CLI's `sheets`, which reads no cell.
SHEETS_SECONDS = 30.0
MAX_SHEETS_OUTPUT = 1024 * 1024
MAX_SHEETS = 4096
MAX_SHEET_NAME = 256  # as run_inputs.py allows for a sheet name
MAX_RECORD_BYTES = 4096
MAX_RUN_META_BYTES = 64 * 1024
_MAX_CHILD_LINE = 64 * 1024

RUNS_DIR = "runs"
RAW_DIR = "raw"
BUNDLE_DIR = "bundle"
INPUTS_NAME = "inputs.json"
REVIEWED_NAME = "reviewed_columns.json"
# Inspect's columns.json, copied when Apply starts: Apply writes its own over it.
INSPECT_COLUMNS_NAME = "inspect_columns.json"
COLUMNS_NAME = "columns.json"
RUN_META_NAME = "run.json"
JOB_NAME = "job.json"
JOB_SCHEMA = 1
RAW_DELETION_NAME = "raw_deletion.json"
# What is about to be unlinked from `raw/`, written before and removed after its record.
# Apply's own `raw_file` step leaves the same note in `bundle/` when it could not record.
RAW_PENDING_NAME = PENDING_NAME
RAW_DELETION_SCHEMA = 1
EXPIRED_NAME = "expired.json"
EXPIRED_SCHEMA = 1
SHEETS_NAME = "sheets.json"
SHEETS_SCHEMA = 1
LOCK_NAME = "server.lock"
# One lock file per job, held by its child for its whole life. Outside the run folders:
# it is the engine's own, not part of the run store the web app reads.
JOB_LOCKS_DIR = "job-locks"
# What `raw_deletion.json` names as the job when the sheets route deleted the file.
SHEETS_JOB = "sheets"
# Sec-Fetch-Site values a browser sends for a request this engine takes.
_FETCH_SITES = frozenset({"same-origin", "none"})

RUN_ID = re.compile(r"[0-9a-f]{32}")
# `DELETE /runs/{run_id}`, the one method that address takes (slice 5b).
_RUN_ROUTE = re.compile(r"/runs/([0-9a-f]{32})")
_ROUTE = re.compile(r"/runs/([0-9a-f]{32})/(inspect|apply|cancel|job|sheets|review)")
# The method each route takes. The review route takes two.
_METHODS = {
    "inspect": ("POST",),
    "apply": ("POST",),
    "cancel": ("POST",),
    "sheets": ("POST",),
    "job": ("GET",),
    "review": ("GET", "PUT"),
}
_WEB_ORIGIN = re.compile(r"http://(?:127\.0\.0\.1|localhost):([0-9]{1,5})")
_CONTENT_LENGTH = re.compile(r"[0-9]{1,10}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+00:00")
_FAILED_LINE = re.compile(rb"prepgate-engine: failed \[([A-Z_]{1,64})\]")
_ENGINE_CODES = frozenset(code.value for code in ErrorCode)
# A record written before slice 2b has the first six keys only. It is served with the
# three new ones as null.
_LEGACY_KEYS = frozenset({"schema", "job", "state", "error_code", "started_at", "finished_at"})
_RECORD_KEYS = _LEGACY_KEYS | {"step", "rows", "pid"}
# The steps `job.json` may name: the engine's own. A name the child logs that is not one
# of them is not written.
STEP_NAMES = frozenset(default_pipeline().names)
_FILE_LOADED = LogEvent.FILE_LOADED.value
_STEP_STARTED = LogEvent.STEP_STARTED.value


class JobKind(StrEnum):
    INSPECT = "inspect"
    APPLY = "apply"


class JobState(StrEnum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


def resolve_home(given: str | None) -> Path:
    """`--home`, else PREPGATE_HOME, must be an absolute path. Without either, the
    documented default is made absolute from the folder the command runs in."""
    value = given if given is not None else os.environ.get(HOME_VARIABLE) or None
    if value is None:
        return Path(DEFAULT_HOME).resolve()
    home = Path(value)
    if not home.is_absolute():
        raise EngineError(ErrorCode.SERVER_HOME_NOT_ABSOLUTE)
    return home


# --- Replies. Every error sentence is fixed here. None takes a value from a request. ---


@dataclass(frozen=True)
class Refusal:
    status: int
    code: str
    message: str


FORBIDDEN = Refusal(403, "HTTP_FORBIDDEN", "This engine answers the local web app only.")
NOT_FOUND = Refusal(404, "HTTP_NOT_FOUND", "There is nothing at this address.")
RUN_NOT_FOUND = Refusal(404, "HTTP_NOT_FOUND", "No run folder has this id.")
NO_JOB = Refusal(404, "HTTP_NOT_FOUND", "No job has run for this run yet.")
METHOD = Refusal(405, "HTTP_METHOD_NOT_ALLOWED", "This address does not take this method.")
JOB_RUNNING = Refusal(409, "HTTP_CONFLICT", "A job is already running for this run.")
INSPECT_DONE = Refusal(
    409, "HTTP_CONFLICT", "This run has had its Inspect. A new Inspect needs a new upload."
)
NO_INSPECT = Refusal(
    409, "HTTP_CONFLICT", "Apply needs a finished Inspect of this run, and runs once."
)
TOO_MANY_JOBS = Refusal(
    409, "HTTP_CONFLICT", "Two jobs are running. Start this one when one has ended."
)
NO_JOB_RUNNING = Refusal(409, "HTTP_CONFLICT", "No job is running for this run.")
STOPPING = Refusal(409, "HTTP_CONFLICT", "The engine is stopping. Start the job again later.")
EXPIRED = Refusal(
    409, "HTTP_CONFLICT", "This run expired at its idle limit. A new upload is needed."
)
TOO_LARGE = Refusal(413, "HTTP_PAYLOAD_TOO_LARGE", "The request body is too large.")
BAD_REQUEST = Refusal(400, "HTTP_BAD_REQUEST", "The request is not one this engine reads.")
INTERNAL = Refusal(500, "HTTP_INTERNAL_ERROR", "The engine server failed. Details are withheld.")
RECORD_UNREADABLE = Refusal(
    500, "HTTP_INTERNAL_ERROR", "The job record of this run could not be read."
)
# Slice 3b-1: the review routes.
NO_REVIEW = Refusal(409, "HTTP_CONFLICT", "The review needs a finished Inspect of this run.")
APPLIED = Refusal(
    409, "HTTP_CONFLICT", "This run has started Apply. Its review can no longer change."
)
RUN_BUSY = Refusal(
    409, "HTTP_CONFLICT", "The engine is working on this run. Save the review again in a moment."
)
REVIEW_UNREADABLE = Refusal(500, "HTTP_INTERNAL_ERROR", "The review of this run could not be read.")
# Slice 5b: deleting a run. Each says what happened to the run.
DELETE_JOB_RUNNING = Refusal(
    409, "HTTP_CONFLICT", "A job is running for this run. Cancel it first. Nothing was deleted."
)
DELETE_BUSY = Refusal(
    409, "HTTP_CONFLICT", "The engine is working on this run. Nothing was deleted by this request."
)
DELETE_STOPPING = Refusal(409, "HTTP_CONFLICT", "The engine is stopping. Nothing was deleted.")
DELETE_UNFINISHED = Refusal(
    500,
    "HTTP_DELETE_UNFINISHED",
    "The delete of this run is not finished. The engine tries again each minute.",
)
# The store's folders are not what a delete needs (`run_delete.store_is_sound`), or its
# record cannot be written. The raw file is still there too.
DELETE_UNAVAILABLE = Refusal(
    500,
    "HTTP_DELETE_UNAVAILABLE",
    "This run cannot be deleted safely where it is stored now. Nothing was deleted.",
)
RUN_DELETING = Refusal(409, "HTTP_CONFLICT", "This run is being deleted.")
REFUSALS = (
    FORBIDDEN,
    NOT_FOUND,
    RUN_NOT_FOUND,
    NO_JOB,
    METHOD,
    JOB_RUNNING,
    INSPECT_DONE,
    NO_INSPECT,
    TOO_MANY_JOBS,
    NO_JOB_RUNNING,
    STOPPING,
    EXPIRED,
    TOO_LARGE,
    BAD_REQUEST,
    INTERNAL,
    RECORD_UNREADABLE,
    NO_REVIEW,
    APPLIED,
    RUN_BUSY,
    REVIEW_UNREADABLE,
    DELETE_JOB_RUNNING,
    DELETE_BUSY,
    DELETE_STOPPING,
    DELETE_UNFINISHED,
    DELETE_UNAVAILABLE,
    RUN_DELETING,
)
# Each fixed sentence and the code it goes with.
MESSAGES: dict[str, str] = {refusal.message: refusal.code for refusal in REFUSALS}
# The sheets route answers a file the engine refused with 422 and the engine's own code
# and sentence. A sentence that takes numbers is not sent: the server reads the child's
# code only, never its text, so it has no numbers to put in. This one goes instead.
REFUSED_FILE_SENTENCE = "The engine refused this file. Nothing was stored."


def sheets_sentence(code: ErrorCode) -> str:
    """The engine's own sentence for `code`, or a fixed one when that sentence takes numbers."""
    text = ENGINE_MESSAGES[code]
    return REFUSED_FILE_SENTENCE if "{" in text else text


class _Refused(Exception):
    """A runner method could not do what was asked. It carries nothing: its class says why."""


class _RunNotFound(_Refused):
    pass


class _JobRunning(_Refused):
    pass


class _InspectDone(_Refused):
    pass


class _NoInspect(_Refused):
    pass


class _TooManyJobs(_Refused):
    pass


class _NoJobRunning(_Refused):
    pass


class _Stopping(_Refused):
    pass


class _RecordUnreadable(_Refused):
    pass


class _Expired(_Refused):
    pass


class _SheetsFailed(_Refused):
    pass


class _NoReview(_Refused):
    pass


class _Applied(_Refused):
    pass


class _RunBusy(_Refused):
    pass


class _ReviewUnreadable(_Refused):
    pass


class _DeleteJobRunning(_Refused):
    pass


class _DeleteBusy(_Refused):
    pass


class _DeleteStopping(_Refused):
    pass


class _DeleteUnfinished(_Refused):
    pass


class _DeleteUnavailable(_Refused):
    pass


class _Deleting(_Refused):
    """A delete of this run has begun. Nothing else may start on it."""


class _ReviewIncomplete(_Refused):
    """Apply refused: the saved review has a choice Apply would refuse."""


class _NotRecordable(Exception):
    """What is known now does not let a deletion be recorded: a note or a record that is
    there and cannot be read, or a folder that is not the one the file was in. Nothing is
    deleted or claimed, and the next sweep tries again. A run delete waits (D74)."""


class _NoRawFile(Exception):
    """`raw/` does not hold exactly one regular file."""


_REFUSAL_OF: dict[type, Refusal] = {
    _SheetsFailed: INTERNAL,
    _Expired: EXPIRED,
    _RunNotFound: RUN_NOT_FOUND,
    _JobRunning: JOB_RUNNING,
    _InspectDone: INSPECT_DONE,
    _NoInspect: NO_INSPECT,
    _TooManyJobs: TOO_MANY_JOBS,
    _NoJobRunning: NO_JOB_RUNNING,
    _Stopping: STOPPING,
    _RecordUnreadable: RECORD_UNREADABLE,
    _NoReview: NO_REVIEW,
    _Applied: APPLIED,
    _RunBusy: RUN_BUSY,
    _ReviewUnreadable: REVIEW_UNREADABLE,
    _DeleteJobRunning: DELETE_JOB_RUNNING,
    _DeleteBusy: DELETE_BUSY,
    _DeleteStopping: DELETE_STOPPING,
    _DeleteUnfinished: DELETE_UNFINISHED,
    _DeleteUnavailable: DELETE_UNAVAILABLE,
    _Deleting: RUN_DELETING,
}
# Why a review can no longer change (`not_editable_because`), and the refusal of a save.
EXPIRED_REASON, RUNNING_REASON, APPLIED_REASON, BUSY_REASON = (
    "expired",
    "job_running",
    "applied",
    "busy",
)
_SAVE_REFUSED: dict[str, type[_Refused]] = {
    EXPIRED_REASON: _Expired,
    RUNNING_REASON: _JobRunning,
    APPLIED_REASON: _Applied,
    BUSY_REASON: _RunBusy,
}


@dataclass(frozen=True)
class _ReviewTools:
    """What the review routes need of the config, loaded once when the server opens."""

    dictionary: Dictionary
    recognisers: Recognisers
    masking: MaskingSettings
    scanner: NativeScanner
    max_columns: int


# --- job.json ---


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _record(
    kind: str, state: JobState, code: str | None, started: str, finished: str | None
) -> dict[str, object]:
    """`step`, `rows` and `pid` start null (slice 2b-1). The job's thread fills them in."""
    return {
        "schema": JOB_SCHEMA,
        "job": kind,
        "state": state.value,
        "error_code": code,
        "started_at": started,
        "finished_at": finished,
        "step": None,
        "rows": None,
        "pid": None,
    }


def _write_json(folder: Path, name: str, record: dict[str, object]) -> None:
    """All of it or nothing: a temporary file moved into place."""
    data = (json.dumps(record, sort_keys=True, indent=2) + "\n").encode("utf-8")
    LocalFolderStorage(folder).write_bytes(name, data, overwrite=True)


def _write_record(folder: Path, record: dict[str, object]) -> None:
    _write_json(folder, JOB_NAME, record)


def _is_timestamp(value: object) -> bool:
    return isinstance(value, str) and bool(_TIMESTAMP.fullmatch(value))


def _is_count(value: object) -> bool:
    return type(value) is int and value >= 0


def _checked_record(data: bytes) -> dict[str, object]:
    """job.json in the contract's shape, or `_RecordUnreadable`. Nothing else in the file
    is ever served. A record from before slice 2b is served with the new keys null."""
    try:
        record = json.loads(data)
    except (ValueError, RecursionError):
        raise _RecordUnreadable from None
    if isinstance(record, dict) and set(record) == _LEGACY_KEYS:
        record = {**record, "step": None, "rows": None, "pid": None}
    if not isinstance(record, dict) or set(record) != _RECORD_KEYS:
        raise _RecordUnreadable
    code, finished = record["error_code"], record["finished_at"]
    step, rows, pid = record["step"], record["rows"], record["pid"]
    fits = (
        type(record["schema"]) is int
        and record["schema"] == JOB_SCHEMA
        and record["job"] in {kind.value for kind in JobKind}
        and record["state"] in {state.value for state in JobState}
        and (code is None or code in _ENGINE_CODES)
        and _is_timestamp(record["started_at"])
        and (finished is None or _is_timestamp(finished))
        and (step is None or (isinstance(step, str) and step in STEP_NAMES))
        and (rows is None or _is_count(rows))
        # A process id while the job runs, null after (contract). 0 and 1 are never a child.
        and (
            pid is None
            or (type(pid) is int and pid > 1 and record["state"] == JobState.RUNNING.value)
        )
    )
    if not fits:
        raise _RecordUnreadable
    return {key: record[key] for key in sorted(_RECORD_KEYS)}


def _parse_time(value: object) -> datetime | None:
    """An ISO 8601 time with an offset, as `run.json` and `job.json` hold it, or None."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def job_lock_path(home: Path, run_id: str) -> Path:
    """The lock file a job's child holds for its whole life (slice 2b-1).

    The server takes an exclusive `flock` on it, hands the open file to the child and
    closes its own copy. The lock then lives exactly as long as the child does, whatever
    happens to the server. A restarted server that can take the lock knows the child is
    gone. One that cannot knows the child lives, and that the pid in `job.json`, if
    there is one, is still that child's: a live process keeps its pid."""
    if not RUN_ID.fullmatch(run_id):
        raise ValueError
    return Path(home) / JOB_LOCKS_DIR / f"{run_id}.lock"


def _open_lock(path: Path) -> int:
    return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


def _try_lock(handle: int) -> bool:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _is_session_leader(pid: int) -> bool:
    """A job's child is the leader of a session of its own (`start_new_session`). A pid
    that some other process now has is very unlikely to be one. A check before a signal,
    on top of the lock."""
    try:
        return os.getsid(pid) == pid
    except OSError:
        return False


# --- Jobs ---


@dataclass
class _Job:
    run_id: str
    kind: JobKind
    folder: Path
    record: dict[str, object]
    process: subprocess.Popen[bytes] | None = None
    ready: bool = False  # the CLI has started a step, so SIGTERM takes its cancel path
    cancel_requested: bool = False
    signalled: bool = False  # SIGTERM went to the CLI: from then on it is never killed
    killed: bool = False  # SIGKILL at shutdown, to a CLI that had not started a step
    thread: threading.Thread | None = field(default=None, repr=False)


@dataclass(frozen=True)
class _Deletion:
    """What the server did with a raw file left after a job. No name, no cell value."""

    verified_absent: bool
    reason: str | None = None
    sha256: str | None = None
    size_bytes: int | None = None
    deleted_at: str | None = None


@dataclass(frozen=True)
class _Pending:
    """`raw_deletion_pending.json`: a disposal that began and has no record yet. Hashes,
    sizes, a time and fixed words."""

    job: str | None
    when: str
    begun_at: str
    folder: int | None  # the inode number of the `raw/` the files were in
    files: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class _SweepPlan:
    kind: str | None  # the job the record names, None when there is none to read
    when: str
    first: bool  # no record of a disposal with this `when` yet
    expire: bool  # this sweep expires the run


# Fixed reasons for an entry of `raw/` the server does not delete (fix round 2).
REASON_NOT_REGULAR = "not_a_regular_file"
REASON_ALREADY_ABSENT = run_delete.ALREADY_ABSENT
# An expired run with no `raw/` of its own to look in (slice 5b, fix round 6).
REASON_FOLDER_MISSING = "raw_folder_missing"
PENDING_KEYS = frozenset({"schema", "job", "when", "begun_at", "folder", "files"})
EXPIRED_KEYS = frozenset({"schema", "expired_at", "idle_limit_minutes", "raw_deleted"})


def _child_event(line: bytes) -> dict[str, object] | None:
    """One log event of the child, or None. Only its event name, a step name and a row
    count are ever read from it."""
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return event if isinstance(event, dict) else None


def _reported_code(line: bytes) -> ErrorCode | None:
    """The code on the CLI's failure line. One the engine does not have is UNEXPECTED_ERROR."""
    found = _FAILED_LINE.match(line)
    if found is None:
        return None
    name = found.group(1).decode("ascii")
    return ErrorCode(name) if name in _ENGINE_CODES else ErrorCode.UNEXPECTED_ERROR


def _lock_home(home: Path) -> int:
    """One server per home folder. The lock goes with the process, however it ends."""
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
    handle = os.open(home / LOCK_NAME, flags, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(handle)
        raise EngineError(ErrorCode.SERVER_HOME_IN_USE) from None
    return handle


def _delete_raw(raw: Path, names: list[str]) -> list[_Deletion | None]:
    """Delete every regular file in `raw/` (2b-1 fix round 1, S4), one result each. The
    web app puts one there. A link or a folder is never followed and is left."""
    return [_delete_one(raw, name) for name in names]


def _delete_one(raw: Path, key: str) -> _Deletion | None:
    """Delete one file in `raw/` through the storage adapter, as the CLI's `raw_file`
    step does: its own name, links not followed, no second name, the same file from the
    hash to the delete, and gone afterwards, as `Storage.fate` says. None when `raw/`
    cannot say whether it went: nothing is claimed then (fix round 5)."""
    storage = LocalFolderStorage(raw)
    try:
        first = storage.identity(key)
        if first is None:
            return _Deletion(False, "not_a_file")
        if first[2] > 1:
            return _Deletion(False, "other_links")
        opened = storage.sha256_open(key, first)
    except (OSError, EngineError):
        return _Deletion(False, "delete_failed")
    if opened is None:
        return _Deletion(False, "changed_since_read")
    with opened.file:
        try:
            again = storage.identity(key)
        except OSError:
            return _Deletion(False, "delete_failed")
        if again is None or again[:2] != first[:2]:
            return _Deletion(False, "changed_since_read")
        if again[2] > 1:
            return _Deletion(False, "other_links")
        if storage.absent(key) is not False:  # nor could it say afterwards (C5)
            return _Deletion(False, "delete_failed")
        unlinked = False
        with contextlib.suppress(OSError):
            storage.unlink_exact(key)
            unlinked = True
        with contextlib.suppress(OSError):
            sync_folder(raw)
        fate = storage.fate(key, opened.file, unlinked=unlinked)
    if fate is Fate.NOT_KNOWN:
        return None
    if fate is Fate.MOVED:
        return _Deletion(False, REASON_MOVED)
    if fate is Fate.THERE:
        return _Deletion(False, "still_present" if unlinked else "delete_failed")
    return _Deletion(True, None, opened.sha256, opened.size, _now())


class JobRunner:
    """Starts, watches and cancels the jobs of the runs under `<home>/runs/`.

    `command` is how a job starts the CLI, `ENGINE_COMMAND` unless a test gives a fake.
    The CLI arguments go after it. No job starts before `open()`.
    """

    def __init__(
        self,
        home: Path,
        config: Path,
        command: Sequence[str] | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
        sweep_seconds: float = SWEEP_SECONDS,
    ) -> None:
        """`clock` gives the time the idle sweep compares with (UTC). Tests move it, so
        none waits two hours. `sweep_seconds` is the time between two sweeps."""
        self.home = Path(home).resolve()
        self.runs = self.home / RUNS_DIR
        self.config = Path(config).resolve()
        self.command = tuple(command) if command is not None else tuple(ENGINE_COMMAND)
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self._sweep_seconds = sweep_seconds
        self._lock = threading.Lock()
        self._jobs: dict[str, _Job] = {}
        # Runs whose job a stopped server left running with its child alive.
        self._orphans: set[str] = set()
        # Runs the sheets route or the sweep is working on. Nothing else starts on them
        # meanwhile, and shutdown waits for them.
        self._busy: set[str] = set()
        # Runs whose delete has begun and is not known to have ended (slice 5b).
        self._deleting: set[str] = set()
        # The last records of jobs this server saw end, when job.json could not be written.
        self._unwritten: dict[str, dict[str, object]] = {}
        # Whether the store's folders are what a delete needs. None before the first look.
        self._store_sound: bool | None = None
        self._closed = True
        self._home_lock: int | None = None
        self._config_hashes: dict[str, str] = {}
        self._idle_limit = 0
        self._stop = threading.Event()
        # Set once the start-up work (stale jobs, the first sweep) is done.
        self._started = threading.Event()
        self._sweeper: threading.Thread | None = None
        # Told when a run leaves `_busy`. Shares the runner's lock.
        self._idle = threading.Condition(self._lock)
        # Threads that wait for a child a stopped server left. Shutdown joins them.
        self._watchers: list[threading.Thread] = []
        # What the review routes need of the config (slice 3b-1). Set by `open()`.
        self._review_tools: _ReviewTools | None = None

    def open(self) -> None:
        """Take the home folder's lock, then deal with the jobs a stopped server left
        running, then sweep once and every `sweep_seconds` after. A second server on the
        same home is refused before it changes anything.

        That work runs on a thread of its own, and this waits for the start-up part. A
        signal reaches the main thread only, so it can never cut a raw file's deletion
        from its record (2b-1 fix round 1, S8). A signal while this waits stops the
        server, after that thread has finished what it began."""
        self.home.mkdir(parents=True, exist_ok=True)
        self._home_lock = _lock_home(self.home)
        run_delete.make_store(self.home)
        (self.home / JOB_LOCKS_DIR).mkdir(mode=0o700, exist_ok=True)
        # Also in a store that is not sound: a run whose delete waits is not usable.
        self._deleting = run_delete.unfinished(self.home)
        self._look_at_store()
        config = load_config(self.config)
        self._config_hashes = dict(config.config_hashes)
        self._idle_limit = load_idle_limit(config)
        recognisers = load_recognisers(config)
        self._review_tools = _ReviewTools(
            dictionary=load_dictionary(config),
            recognisers=recognisers,
            masking=load_masking_settings(config),
            scanner=NativeScanner(recognisers),
            max_columns=load_ingest_settings(config).max_columns,
        )
        self._sweeper = threading.Thread(target=self._background, daemon=True)
        try:
            # The start is inside too: the thread can be in a deletion before it returns.
            self._sweeper.start()
            while not self._started.wait(STOP_LOOK_SECONDS):
                _stop_if_asked()
        except BaseException:
            # A stop signal while the start-up work runs. A second one must not cut the
            # wait below, which lets a deletion in progress write its record (N5).
            _ignore_stop_signals()
            self.shutdown()
            raise
        with self._lock:
            # Routes run only once this returns: `serve` starts serving after it.
            self._closed = False

    def _look_at_store(self) -> bool:
        """Whether a delete may go on. A store that is not sound stops no run, only every
        delete, and is logged once. When it is sound (again), what a cut record write left
        is cleared, and the deletes that wait are known."""
        sound = run_delete.store_is_sound(self.home)
        if sound and not self._store_sound:
            run_delete.clear_cut_writes(self.home / run_delete.DELETED_DIR, run_delete.CUT_RECORD)
            waiting = run_delete.unfinished(self.home)
            with self._lock:
                self._deleting |= waiting
        if not sound and self._store_sound is not False:
            log_event(LogEvent.STORE_NOT_SOUND, level=logging.ERROR)
        self._store_sound = sound
        return sound

    # Paths. The run id is checked before anything is built from it.

    def run_folder(self, run_id: str) -> Path | None:
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            return None
        folder = self.runs / run_id
        if folder.is_symlink() or not folder.is_dir():
            return None
        return folder

    def _folder(self, run_id: str) -> Path:
        folder = self.run_folder(run_id)
        if folder is None:
            raise _RunNotFound
        return folder

    def _still_here(self, run_id: str) -> None:
        """Call with the lock held, before anything is written for the run: a delete may
        have taken it since its folder was looked up, and a write would make the folder
        again."""
        if self.run_folder(run_id) is None:
            raise _RunNotFound
        if run_id in self._deleting:
            raise _Deleting

    def _run_names(self) -> list[str]:
        try:
            with os.scandir(self.runs) as listing:
                names = [entry.name for entry in listing if entry.is_dir(follow_symlinks=False)]
        except FileNotFoundError:
            return []
        return sorted(name for name in names if RUN_ID.fullmatch(name))

    def _read_record(self, folder: Path) -> dict[str, object] | None:
        try:
            data = read_small(folder / JOB_NAME, MAX_RECORD_BYTES)
        except FileNotFoundError:
            return None
        except OSError:
            raise _RecordUnreadable from None
        return _checked_record(data)

    @staticmethod
    def _is_expired(folder: Path) -> bool:
        return os.path.lexists(folder / EXPIRED_NAME)

    def _is_busy(self, run_id: str) -> bool:
        """Call with the lock held."""
        return run_id in self._jobs or run_id in self._orphans or run_id in self._busy

    # Jobs a stopped server left running (decision 16, changed in slice 2b-1).

    def _recover_stale_jobs(self) -> None:
        """A job.json still `running` when the server starts belongs to a server that
        stopped without finishing it. Its child's lock says whether the child lives.

        - Gone (the lock is free): the job fails with INTERRUPTED and its raw file goes,
          as after any failed job (rule 19).
        - Alive: it is sent SIGTERM, when the record names its pid, so it takes the CLI's
          own cancel path. It is never killed. The record says `running` until the child
          has ended. Then the job fails with INTERRUPTED and what is left in `raw/` goes.
          Nothing touches the run meanwhile, so the bundle's lineage has one writer.
        """
        for name in self._run_names():
            if name in self._deleting:
                continue  # its delete is what is left to do, not its job
            try:
                run_delete.clear_cut_writes(self.runs / name, _CUT_NOTE)
                self._recover_run(name)
            except Exception as error:
                # One run that cannot be dealt with does not stop the server (S7).
                log_event(
                    LogEvent.SERVER_ERROR,
                    level=logging.ERROR,
                    run_id=name,
                    exc_type=exc_type_name(type(error)),
                )

    def _recover_run(self, name: str) -> None:
        folder = self.runs / name
        try:
            record = self._read_record(folder)
        except _Refused:
            return
        if record is None or record["state"] != JobState.RUNNING.value:
            return
        lock = job_lock_path(self.home, name)
        try:
            handle = _open_lock(lock)
        except OSError:
            handle = None
        if handle is None or _try_lock(handle):
            if handle is not None:
                os.close(handle)
            with contextlib.suppress(OSError):
                lock.unlink()
            self._fail_left_job(folder, name, record)
            return
        os.close(handle)
        pid = record["pid"]
        signalled = False
        if type(pid) is int and _is_session_leader(pid):
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGTERM)
                signalled = True
        log_event(
            LogEvent.JOB_LEFT_RUNNING,
            level=logging.WARNING,
            phase=str(record["job"]),
            run_id=name,
            signalled=signalled,
        )
        with self._lock:
            self._orphans.add(name)
        watcher = threading.Thread(
            target=self._wait_for_left_child, args=(folder, name, record), daemon=True
        )
        self._watchers.append(watcher)
        watcher.start()

    def _wait_for_left_child(self, folder: Path, run_id: str, record: dict[str, object]) -> None:
        """Wait, however long, until the child a stopped server left has ended, then fail
        its job and dispose of the raw file. A line each minute says the server waits. A
        server that stops meanwhile leaves the record `running` for the next start."""
        lock = job_lock_path(self.home, run_id)
        began = time.monotonic()
        next_note = began + NOTE_SECONDS
        try:
            handle = _open_lock(lock)
            try:
                while not _try_lock(handle):
                    if self._stop.wait(ORPHAN_POLL_SECONDS):
                        return
                    if time.monotonic() >= next_note:
                        next_note += NOTE_SECONDS
                        log_event(
                            LogEvent.SHUTDOWN_WAITING
                            if self._closed
                            else LogEvent.JOB_LEFT_RUNNING,
                            level=logging.WARNING,
                            phase=str(record["job"]),
                            run_id=run_id,
                            waited_seconds=round(time.monotonic() - began, 1),
                        )
            finally:
                os.close(handle)
            with contextlib.suppress(OSError):
                lock.unlink()
            self._fail_left_job(folder, run_id, record)
        except Exception as error:
            log_event(
                LogEvent.SERVER_ERROR,
                level=logging.ERROR,
                run_id=run_id,
                exc_type=exc_type_name(type(error)),
            )
        finally:
            with self._lock:
                self._orphans.discard(run_id)

    def _fail_left_job(self, folder: Path, run_id: str, record: dict[str, object]) -> None:
        """Rule 19 first, then the record: when the server stops in between, or the record
        cannot be written, the job still says `running`, and the next start or sweep does
        this again. A file that stays is recorded once."""
        first = not _has_record(folder, WHEN_AFTER_JOB)
        self._dispose_raw(folder, run_id, str(record["job"]), WHEN_AFTER_JOB, first=first)
        record = dict(record)
        record.update(
            state=JobState.FAILED.value,
            error_code=ErrorCode.INTERRUPTED.value,
            finished_at=_now(),
            step=None,
            pid=None,
        )
        _write_record(folder, record)
        log_event(
            LogEvent.JOB_FAILED,
            level=logging.WARNING,
            phase=str(record["job"]),
            run_id=run_id,
            code=ErrorCode.INTERRUPTED.value,
        )

    # The idle sweep (spec scenario 8, D47, contract T1 and T2).

    def _background(self) -> None:
        """Start-up work, then a sweep every `sweep_seconds` until the server stops. A
        sweep that fails is logged and the next one runs (N1). A stop that came before
        this began does none of it: shutdown cannot wait for a thread not yet running."""
        if self._stop.is_set():
            self._started.set()
            return
        try:
            self._guarded(self.finish_deletes, LogEvent.RECOVERY_FAILED)
            self._guarded(self._recover_stale_jobs, LogEvent.RECOVERY_FAILED)
            self._guarded(self.sweep, LogEvent.SWEEP_FAILED)
        finally:
            self._started.set()
        while not self._stop.wait(self._sweep_seconds):
            self._guarded(self.finish_deletes, LogEvent.SWEEP_FAILED)
            self._guarded(self.sweep, LogEvent.SWEEP_FAILED)

    @staticmethod
    def _guarded(work: Callable[[], None], event: LogEvent) -> None:
        try:
            work()
        except Exception as error:
            log_event(event, level=logging.ERROR, exc_type=exc_type_name(type(error)))

    def sweep(self) -> None:
        """Delete the raw file of every run idle past the limit, record it, and mark the
        run expired. Retry a disposal that failed. One run that cannot be swept does not
        stop the others. A server that stops ends it between two runs."""
        now = self._clock()
        limit = timedelta(minutes=self._idle_limit)
        for name in self._run_names():
            if self._stop.is_set():
                return
            try:
                self._sweep_run(name, now, limit)
            except Exception as error:
                log_event(
                    LogEvent.SERVER_ERROR,
                    level=logging.ERROR,
                    run_id=name,
                    exc_type=exc_type_name(type(error)),
                )

    def _sweep_run(self, run_id: str, now: datetime, limit: timedelta) -> None:
        """Decide under the lock, then work with the run marked busy, outside the lock.
        Hashing a large file then holds up no other run (N4), and no job can start on
        this one meanwhile."""
        folder = self.run_folder(run_id)
        if folder is None:
            return
        with self._lock:
            if self._is_busy(run_id) or run_id in self._deleting:
                return
            if self.run_folder(run_id) is None:
                return  # deleted since the sweep looked it up
            if self._child_lives(run_id):
                return  # a child of an earlier server, whatever job.json says
            left = self._left_running(folder)
            finished = self._unwritten.get(run_id)
            if left is not None and finished is not None:
                # This server saw the job end. Only the write that says how had failed.
                _write_record(folder, finished)
                del self._unwritten[run_id]
                left = None
            plan = None if left else self._sweep_plan(folder, run_id, now, limit)
            if left is None and plan is None:
                return
            self._busy.add(run_id)
        try:
            if left is not None:
                self._fail_left_job(folder, run_id, left)
            elif plan is not None:
                self._carry_out(folder, run_id, plan, now)
        finally:
            with self._lock:
                self._busy.discard(run_id)
                self._idle.notify_all()

    def _left_running(self, folder: Path) -> dict[str, object] | None:
        """The record of a job that says `running` while no job runs, or None. It is
        interrupted, as at the start, unless this server saw it end (`_unwritten`). Call
        with the lock held, for a run that is not busy and whose child does not live: a
        job that starts is listed under the same lock as its record is written."""
        try:
            record = self._read_record(folder)
        except _Refused:
            return None
        return record if record and record["state"] == JobState.RUNNING.value else None

    def _sweep_plan(
        self, folder: Path, run_id: str, now: datetime, limit: timedelta
    ) -> _SweepPlan | None:
        """What the sweep does with one run, or None. Call with the lock held, for a run
        that is not busy and has no job that says `running`.

        - A run with a disposal that a crash cut (`raw_deletion_pending.json`): end it.
        - A run marked expired whose deletion is not known done (`raw_deleted` null or
          false): delete what is left again (S4, R2).
        - A run whose last job is not a `done` Inspect and that still holds a regular
          file: its disposal failed. Delete it again, as `after_job` (S4). Never expired.
        - A `done` Inspect whose `raw/` holds no regular file: it can never be applied,
          so it is marked expired now (S5), and that is recorded (R1).
        - A `done` Inspect idle past the limit, timed from `finished_at` (D47), or a run
          with no job, or with a job.json that cannot be read, timed from the upload
          (T1): marked expired with `raw_deleted: null` first, then its file goes (S5).

        `first` is whether this disposal has no record yet (R1): a failure is recorded
        once, a success always."""
        entries = _raw_entries(folder)
        if entries is None:
            # Not known: no expiry, no record, this sweep. The next one looks again.
            _unreadable(run_id)
            return None
        files, _ = entries
        try:
            record = self._read_record(folder)
        except _Refused:
            record = None  # timed as a run with no job, by its upload
        kind = None if record is None else str(record["job"])
        pending = _take_note(folder)
        if pending is not None:
            # A disposal that began and has no record: its record, and what is left of it.
            # What Apply left is deleted by the server, as after any job.
            by_apply = pending.when in (WHEN_END, WHEN_FAILED)
            when = WHEN_AFTER_JOB if by_apply else pending.when
            return _SweepPlan(pending.job, when, False, False)
        if self._is_expired(folder):
            if _expired_state(folder) is True:
                return None
            return _SweepPlan(kind, WHEN_IDLE, not _has_record(folder, WHEN_IDLE), False)
        done_inspect = record is not None and (record["job"], record["state"]) == (
            JobKind.INSPECT.value,
            JobState.DONE.value,
        )
        if record is not None and not done_inspect:
            if not files:
                return None
            # The job that left the file, as its first record says (N1).
            kind = _recorded_job(folder, kind)
            return _SweepPlan(kind, WHEN_AFTER_JOB, not _has_record(folder, WHEN_AFTER_JOB), False)
        if done_inspect and not files:
            self._write_expired(folder, now)
            return _SweepPlan(kind, WHEN_IDLE, True, True)
        if not files:
            return None
        if done_inspect:
            assert record is not None
            since = _parse_time(record["finished_at"])
        else:
            since = self._uploaded_at(folder, files, now)
        if since is None or now - min(since, now) <= limit:
            return None
        self._write_expired(folder, now)
        return _SweepPlan(kind, WHEN_IDLE, True, True)

    def _carry_out(self, folder: Path, run_id: str, plan: _SweepPlan, now: datetime) -> None:
        self._dispose_raw(
            folder,
            run_id,
            plan.kind,
            plan.when,
            first=plan.first,
            absent=plan.when == WHEN_IDLE,
        )
        look = _look_in_raw(folder)
        if look is None:
            _unreadable(run_id)
        # Gone is an empty `raw/`, not a missing or linked one (fix round 5). A note that
        # stays says there is a file whose end is not known, or not recorded.
        gone = (
            look is not None and look[2] is not None and not look[0] and _note_at(folder) is False
        )
        if self._is_expired(folder) and look is not None:
            _set_raw_deleted(folder, gone)
        if plan.expire:
            log_event(
                LogEvent.RUN_EXPIRED,
                level=logging.INFO if gone else logging.ERROR,
                run_id=run_id,
                raw_deleted=gone,
                idle_limit_minutes=self._idle_limit,
            )

    def _write_expired(self, folder: Path, now: datetime) -> None:
        """`raw_deleted: null` says the deletion has begun and its outcome is not known
        yet. A crash leaves it so, and the next sweep tries again (R2)."""
        expired = {
            "schema": EXPIRED_SCHEMA,
            "expired_at": now.astimezone(UTC).isoformat(timespec="seconds"),
            "idle_limit_minutes": self._idle_limit,
            "raw_deleted": None,
        }
        _write_json(folder, EXPIRED_NAME, expired)

    @staticmethod
    def _uploaded_at(folder: Path, names: list[str], now: datetime) -> datetime | None:
        """The earlier of `run.json` `created_at` (T1) and the upload's own write time,
        and never later than now. A time the web wrote wrong, or a record that cannot be
        read, must not keep a raw file for ever (S4)."""
        times: list[datetime] = []
        meta = _read_json(folder / RUN_META_NAME, MAX_RUN_META_BYTES)
        if meta is not None:
            created = _parse_time(meta.get("created_at"))
            if created is not None:
                times.append(created)
        for name in names:
            with contextlib.suppress(OSError):
                times.append(
                    datetime.fromtimestamp(os.lstat(folder / RAW_DIR / name).st_mtime, UTC)
                )
        return min(min(times), now) if times else None

    # What the routes call.

    def running(self) -> set[str]:
        with self._lock:
            return set(self._jobs)

    def job(self, run_id: str) -> dict[str, object] | None:
        return self._read_record(self._folder(run_id))

    def start(self, run_id: str, kind: JobKind) -> dict[str, object]:
        """Inspect on a run with no job yet. Apply when the last job is a `done` Inspect
        and the run has not expired. Anything else is refused, and job.json is left as
        it is."""
        folder = self._folder(run_id)
        # The saved review is judged before the lock is taken, so a long review does not
        # hold up the other runs; under the lock it is only checked unchanged (item 4).
        judged = self._judge_review(folder) if kind is JobKind.APPLY else None
        with self._lock:
            if self._closed:
                raise _Stopping
            self._still_here(run_id)
            if self._is_busy(run_id):
                raise _JobRunning
            if len(self._jobs) + len(self._orphans) >= MAX_JOBS:
                raise _TooManyJobs
            last = self._read_record(folder)
            if kind is JobKind.INSPECT and last is not None:
                raise _InspectDone
            if self._is_expired(folder):
                raise _Expired
            if kind is JobKind.APPLY and (
                last is None
                or last["job"] != JobKind.INSPECT.value
                or last["state"] != JobState.DONE.value
            ):
                raise _NoInspect
            if kind is JobKind.APPLY:
                self._ready_to_apply(folder, judged)
            record = _record(kind.value, JobState.RUNNING, None, _now(), None)
            _write_record(folder, record)
            job = _Job(run_id, kind, folder, record)
            self._jobs[run_id] = job
            job.thread = threading.Thread(target=self._run, args=(job,), daemon=True)
            job.thread.start()
        log_event(LogEvent.JOB_STARTED, phase=kind.value, run_id=run_id)
        return dict(record)

    # The review routes (slice 3b-1).

    def _tools(self) -> _ReviewTools:
        if self._review_tools is None:
            raise _Stopping  # not open yet: no route runs before `open()`
        return self._review_tools

    def _not_editable_because(self, folder: Path, run_id: str) -> str | None:
        """Why the review of this run can no longer change, or None. `_NoReview` when no
        Inspect finished. Call with the lock held.

        An Inspect is known finished when the last job is a `done` Inspect, or is an
        Apply, which starts after a `done` Inspect only."""
        self._still_here(run_id)
        record = self._read_record(folder)
        if record is None:
            raise _NoReview
        inspect_done = (record["job"], record["state"]) == (
            JobKind.INSPECT.value,
            JobState.DONE.value,
        )
        if not inspect_done and record["job"] != JobKind.APPLY.value:
            raise _NoReview
        if self._is_expired(folder):
            return EXPIRED_REASON
        if run_id in self._jobs or run_id in self._orphans:
            return RUNNING_REASON
        if not inspect_done:
            return APPLIED_REASON
        if run_id in self._busy:
            return BUSY_REASON
        return None

    @staticmethod
    def _recorded(folder: Path) -> Recorded:
        """What Inspect recorded: the copy Apply took, else the bundle's `columns.json`
        checked against the bundle's manifest."""
        try:
            copy = folder / INSPECT_COLUMNS_NAME
            if os.path.lexists(copy):
                data = read_small(copy, MAX_REVIEWED_BYTES)
            else:
                data = saved_file(folder / BUNDLE_DIR, COLUMNS_NAME)
            return recorded_columns(data)
        except (OSError, ValueError, RecursionError, EngineError):
            raise _ReviewUnreadable from None

    def _recorded_of(self, folder: Path, run_id: str) -> Recorded:
        """As `_recorded`, for a route that holds no lock: a run deleted meanwhile is not
        found, not unreadable."""
        try:
            return self._recorded(folder)
        except _ReviewUnreadable:
            if self.run_folder(run_id) is None:
                raise _RunNotFound from None
            raise

    @staticmethod
    def _review_bytes(folder: Path) -> bytes | None:
        """The saved review's bytes, read once, or None when nothing was saved yet."""
        path = folder / REVIEWED_NAME
        if not os.path.lexists(path):
            return None
        try:
            return read_small(path, MAX_REVIEWED_BYTES)
        except OSError:
            raise _ReviewUnreadable from None

    def _reviewed(self, folder: Path, recorded: Recorded) -> ReviewedColumns | None:
        """The saved review, or None when nothing was saved yet."""
        data = self._review_bytes(folder)
        return None if data is None else self._reviewed_from(data, recorded)

    def _reviewed_from(self, data: bytes, recorded: Recorded) -> ReviewedColumns:
        """The saved review read from bytes already read."""
        tools = self._tools()
        try:
            reviewed = read_reviewed_columns(data, tools.dictionary, tools.max_columns)
        except EngineError:
            raise _ReviewUnreadable from None
        if not reviewed.names <= set(recorded.names):
            raise _ReviewUnreadable
        # A file Apply would refuse once started is unreadable here (fix round 3, item 2).
        outcome = {name for name, meta in recorded.columns.items() if meta.get("outcome") is True}
        if outcome_role_elsewhere(reviewed.roles, outcome):
            raise _ReviewUnreadable
        return reviewed

    def _body(
        self, recorded: Recorded, reviewed: ReviewedColumns | None, because: str | None
    ) -> dict[str, object]:
        tools = self._tools()
        return review_body(
            recorded,
            reviewed,
            tools.dictionary,
            tools.recognisers,
            tools.masking,
            tools.scanner,
            because,
        )

    def review(self, run_id: str) -> dict[str, object]:
        """`GET /runs/{id}/review`: what Apply would do with the saved review."""
        folder = self._folder(run_id)
        with self._lock:
            because = self._not_editable_because(folder, run_id)
        recorded = self._recorded_of(folder, run_id)
        return self._body(recorded, self._reviewed(folder, recorded), because)

    def save_review(self, run_id: str, body: bytes) -> tuple[int, dict[str, object]]:
        """`PUT /runs/{id}/review`: the whole draft, checked, then written under the lock
        beside the file and renamed. Checked outside the lock, so the scan of typed text
        holds up no other run. The run is checked again under the lock before the write.
        The last save wins. The idle clock is not touched (D47)."""
        folder = self._folder(run_id)
        with self._lock:
            because = self._not_editable_because(folder, run_id)
        if because is not None:
            self._refused_save(run_id, because)
        recorded = self._recorded_of(folder, run_id)
        tools = self._tools()
        try:
            draft = read_draft(
                body, recorded, tools.dictionary, tools.recognisers, tools.masking, tools.scanner
            )
        except ValueError:
            raise _ReviewUnreadable from None
        if draft.data is None:
            log_event(
                LogEvent.REVIEW_REFUSED,
                run_id=run_id,
                code=ErrorCode.REVIEW_INVALID.value,
                columns=draft.columns,
                problems=len(draft.problems),
            )
            return 422, {
                "error_code": ErrorCode.REVIEW_INVALID.value,
                "message": ENGINE_MESSAGES[ErrorCode.REVIEW_INVALID],
                "problems": list(draft.problems),
            }
        written: list[ReviewedColumns] = []

        def reads_back(data: bytes) -> None:
            # The reader Apply uses, on the bytes as written, before the rename (item 9).
            try:
                written.append(read_reviewed_columns(data, tools.dictionary, tools.max_columns))
            except EngineError:
                raise _ReviewUnreadable from None

        with self._lock:
            because = self._not_editable_because(folder, run_id)
            if because is not None:
                self._refused_save(run_id, because)
            LocalFolderStorage(folder).write_bytes(
                REVIEWED_NAME, draft.data, overwrite=True, check=reads_back
            )
        log_event(
            LogEvent.REVIEW_SAVED,
            run_id=run_id,
            columns=draft.columns,
            problems=0,
        )
        return 200, self._body(recorded, written[0], None)

    @staticmethod
    def _refused_save(run_id: str, because: str) -> NoReturn:
        """A save the run's state refuses (409): the log line holds the code and one of
        the four words of `not_editable_because` only."""
        log_event(
            LogEvent.REVIEW_REFUSED,
            run_id=run_id,
            code="HTTP_CONFLICT",
            not_editable_because=because,
        )
        raise _SAVE_REFUSED[because]

    def _blocked(self, data: bytes, recorded: Recorded) -> bool:
        """Whether the review in `data` has a choice Apply would refuse."""
        reviewed = self._reviewed_from(data, recorded)
        tools = self._tools()
        plans = plans_for(recorded, reviewed, tools.recognisers, tools.masking)
        return bool(blocking(plans, reviewed, tools.masking, tools.scanner))

    def _judge_review(self, folder: Path) -> tuple[str, bool] | None:
        """Outside the lock: the saved review's digest and whether it blocks Apply, both
        of the same bytes, read once (fix round 2, item 1). None when there is nothing to
        judge or it cannot be judged here; the lock then does it, in the order of the
        start rules."""
        try:
            data = self._review_bytes(folder)
            if data is None:
                return None
            return hashlib.sha256(data).hexdigest(), self._blocked(data, self._recorded(folder))
        except (_Refused, EngineError, OSError, ValueError):
            return None

    def _ready_to_apply(self, folder: Path, judged: tuple[str, bool] | None = None) -> None:
        """Before Apply's job.json is written (lock held): refuse while the saved review
        has a choice Apply would refuse, and copy Inspect's `columns.json` aside, so the
        review stays readable once Apply has written its own.

        `judged` is the verdict reached before the lock: it is used when the saved
        review's bytes are still the ones judged, so the lock is held for a hash only.
        The bytes are read once here too, and the hash and any judging are of them.

        With no saved review, Apply takes every default and nothing can block it. A
        bundle that does not check out is then left to the command line, which refuses
        it with its own code."""
        saved = os.path.lexists(folder / REVIEWED_NAME)
        try:
            recorded = self._recorded(folder)
        except _ReviewUnreadable:
            if saved:
                raise
            return
        data = self._review_bytes(folder) if saved else None
        if data is not None:
            if judged is not None and judged[0] == hashlib.sha256(data).hexdigest():
                blocked = judged[1]
            else:
                blocked = self._blocked(data, recorded)
            if blocked:
                raise _ReviewIncomplete
        if not os.path.lexists(folder / INSPECT_COLUMNS_NAME):
            columns = saved_file(folder / BUNDLE_DIR, COLUMNS_NAME)
            LocalFolderStorage(folder).write_bytes(INSPECT_COLUMNS_NAME, columns, overwrite=False)

    def cancel(self, run_id: str) -> dict[str, object]:
        self._folder(run_id)
        with self._lock:
            job = self._jobs.get(run_id)
            if job is None:
                raise _NoJobRunning
            job.cancel_requested = True
            if job.ready:
                self._signal(job)
            return dict(job.record)

    def shutdown(
        self, timeout: float = SHUTDOWN_SECONDS, note_seconds: float = NOTE_SECONDS
    ) -> None:
        """Cancel every job and wait for them. A CLI that has taken SIGTERM is waited for
        to its end, however long, so it can delete the raw file and record that. A line
        each `note_seconds` says so. A child that has not started a step by the deadline
        is killed, and its job fails."""
        with self._lock:
            self._closed = True
            jobs = list(self._jobs.values())
            for job in jobs:
                job.cancel_requested = True
                if job.ready:
                    self._signal(job)
        self._stop.set()
        began = time.monotonic()
        deadline = began + timeout
        for job in jobs:
            if job.thread is not None:
                job.thread.join(max(0.0, deadline - time.monotonic()))
        for job in jobs:
            if job.thread is None or not job.thread.is_alive():
                continue
            with self._lock:
                if not job.signalled:
                    job.killed = True
                    if job.process is not None and job.process.poll() is None:
                        job.process.kill()
            next_note = time.monotonic() + note_seconds
            while job.thread.is_alive():
                job.thread.join(max(0.0, next_note - time.monotonic()))
                if job.thread.is_alive():
                    next_note += note_seconds
                    log_event(
                        LogEvent.SHUTDOWN_WAITING,
                        level=logging.WARNING,
                        phase=job.kind.value,
                        run_id=job.run_id,
                        waited_seconds=round(time.monotonic() - began, 1),
                    )
        # The sweep, the sheets route and the waits for children a stopped server left
        # finish what they began: a deletion and its record are never cut apart (S8).
        self._wait_for_busy(began, note_seconds)
        for thread in [self._sweeper, *self._watchers]:
            if thread is not None and thread is not threading.current_thread():
                self._join_noting(thread, began, note_seconds)
        with self._lock:
            handle, self._home_lock = self._home_lock, None
        if handle is not None:
            os.close(handle)

    def _wait_for_busy(self, began: float, note_seconds: float) -> None:
        with self._lock:
            while self._busy:
                if not self._idle.wait(note_seconds):
                    for run_id in sorted(self._busy):
                        log_event(
                            LogEvent.SHUTDOWN_WAITING,
                            level=logging.WARNING,
                            run_id=run_id,
                            waited_seconds=round(time.monotonic() - began, 1),
                        )

    @staticmethod
    def _join_noting(thread: threading.Thread, began: float, note_seconds: float) -> None:
        while thread.is_alive():
            thread.join(note_seconds)
            if thread.is_alive():
                log_event(
                    LogEvent.SHUTDOWN_WAITING,
                    level=logging.WARNING,
                    waited_seconds=round(time.monotonic() - began, 1),
                )

    # The sheets route (contract: POST /runs/{run_id}/sheets).

    def sheets(self, run_id: str) -> tuple[int, dict[str, object]]:
        """List the worksheets of the run's upload with the CLI's `sheets`, in a child.

        Only on a run with no job. 200 with `{"sheets": [{index, name, hidden}]}` and
        `sheets.json`. A file the engine refuses (a code in `FILE_REFUSALS`) gives 422
        with the engine's code and sentence. Then the raw file goes, recorded in
        `raw_deletion.json`, and job.json says `inspect` `failed`, so the run ends as a
        refused Inspect would end it. Any other failure (no child, a time-out, a crash,
        another code) is 500 and leaves the run as it was (2b-1 fix round 1, S6)."""
        folder = self._folder(run_id)
        with self._lock:
            if self._closed:
                raise _Stopping
            self._still_here(run_id)
            if self._is_busy(run_id):
                raise _JobRunning
            if self._read_record(folder) is not None:
                raise _InspectDone
            if self._is_expired(folder):
                raise _Expired
            self._busy.add(run_id)
        try:
            started = _now()
            listed = self._list_sheets(folder)
            if isinstance(listed, ErrorCode):
                if listed in FILE_REFUSALS:
                    return self._refuse_file(folder, run_id, listed, started)
                log_event(
                    LogEvent.SERVER_ERROR, level=logging.ERROR, run_id=run_id, code=listed.value
                )
                raise _SheetsFailed
            _write_json(folder, SHEETS_NAME, {"schema": SHEETS_SCHEMA, "sheets": listed})
            return 200, {"sheets": listed}
        finally:
            with self._lock:
                self._busy.discard(run_id)
                self._idle.notify_all()

    def _list_sheets(self, folder: Path) -> list[dict[str, object]] | ErrorCode:
        """The child's listing, checked, as the index and the name the CLI shows. The CLI
        lists a name that could hold a cell value as `sheet_N`, as headers are judged.
        A file refused, or a child that failed, gives the engine code instead."""
        try:
            path = folder / RAW_DIR / self._raw_name(folder)
        except _NoRawFile:
            return ErrorCode.RAW_FILE_MISSING
        argv = [*self.command, "sheets", "--input", str(path), "--config", str(self.config)]
        try:
            done = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                cwd=self.runs,
                start_new_session=True,
                timeout=SHEETS_SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return ErrorCode.UNEXPECTED_ERROR
        if done.returncode != 0:
            code = None
            if done.returncode > 0:
                for line in done.stderr.splitlines()[-64:]:
                    code = _reported_code(line[:_MAX_CHILD_LINE]) or code
            return code or ErrorCode.UNEXPECTED_ERROR
        listed = _checked_sheets(done.stdout)
        return ErrorCode.UNEXPECTED_ERROR if listed is None else listed

    @staticmethod
    def _raw_name(folder: Path) -> str:
        raw = folder / RAW_DIR
        if raw.is_symlink() or not raw.is_dir():
            raise _NoRawFile
        with os.scandir(raw) as listing:
            entries = list(listing)
        if len(entries) != 1 or not entries[0].is_file(follow_symlinks=False):
            raise _NoRawFile
        return entries[0].name

    def _refuse_file(
        self, folder: Path, run_id: str, code: ErrorCode, started: str
    ) -> tuple[int, dict[str, object]]:
        """Rule 19, then a failed Inspect in job.json, then 422. The run is over."""
        self._dispose_raw(folder, run_id, SHEETS_JOB, WHEN_AFTER_JOB)
        record = _record(JobKind.INSPECT.value, JobState.FAILED, code.value, started, _now())
        with self._lock:
            _write_record(folder, record)
        log_event(
            LogEvent.JOB_FAILED,
            level=logging.WARNING,
            phase=SHEETS_JOB,
            run_id=run_id,
            code=code.value,
        )
        return 422, {"error_code": code.value, "message": sheets_sentence(code)}

    # Deleting a run (slice 5b, D71, D73, AC 29).

    def delete(self, run_id: str) -> dict[str, object]:
        """`DELETE /runs/{run_id}`: the whole run goes, and its D73 record is the answer.
        Refused, with nothing touched, while a job or a child of an earlier server runs
        for it, or the sweep, the sheets route or another delete is at work on it. A run
        whose earlier delete could not finish is tried again."""
        with self._lock:
            if self._closed:
                raise _DeleteStopping
            folder = self.run_folder(run_id)
            if folder is None and run_id not in self._deleting:
                raise _RunNotFound
            if run_id in self._busy:
                raise _DeleteBusy
            if run_id in self._jobs or run_id in self._orphans or self._child_lives(run_id):
                raise _DeleteJobRunning
            if run_id not in self._deleting:
                assert folder is not None
                self._ask_for_delete(run_id, folder)
            elif (
                folder is not None
                and not run_delete.is_waiting(self.home, run_id)
                and run_delete.store_is_sound(self.home)
            ):
                # Asked for before, but the record of it went. Asked for again now.
                run_delete.write_record(self.home, run_delete.new_record(run_id, _now()))
            self._busy.add(run_id)
        record = self._carry_out_delete(run_id)
        if record is None:
            raise _DeleteUnfinished
        return record

    def _ask_for_delete(self, run_id: str, folder: Path) -> None:
        """The checks before anything goes, then the record. From the record on, a crash is
        finished by the next start. Call with the lock held.

        A write that fails can still have left the record in place (it is renamed, then
        the folder is synced). So the record is read back: the run is usable only when no
        next start could find a delete waiting for it."""
        try:
            safe = run_delete.store_is_sound(self.home) and run_delete.on_one_disk(folder)
        except OSError:
            safe = False
        if not safe:
            log_event(LogEvent.STORE_NOT_SOUND, level=logging.ERROR, run_id=run_id)
            raise _DeleteUnavailable
        before = run_delete.read_record(self.home, run_id)
        try:
            run_delete.write_record(self.home, run_delete.new_record(run_id, _now()))
        except (OSError, EngineError) as error:
            log_event(
                LogEvent.SERVER_ERROR,
                level=logging.ERROR,
                run_id=run_id,
                exc_type=exc_type_name(type(error)),
            )
            if run_delete.no_record(self.home, run_id) or (
                before is not None and run_delete.read_record(self.home, run_id) == before
            ):
                raise _DeleteUnavailable from None
        self._deleting.add(run_id)

    def _child_lives(self, run_id: str) -> bool:
        """Whether some process holds the run's job lock. A run whose job.json cannot be
        read is not recovered at the start, so its child is known by its lock only."""
        lock = job_lock_path(self.home, run_id)
        if not lock.is_file() or lock.is_symlink():
            return False
        handle = _open_lock(lock)
        try:
            return not _try_lock(handle)
        finally:
            os.close(handle)

    def finish_deletes(self) -> None:
        """Finish every delete a stopped server cut, or that could not end. At the start
        and with each sweep. None while the store is not sound."""
        if not self._look_at_store():
            return
        self._remove_leftovers()
        with self._lock:
            names = sorted(self._deleting)
        for run_id in names:
            if self._stop.is_set():
                return
            with self._lock:
                if run_id not in self._deleting or self._is_busy(run_id):
                    continue
                self._busy.add(run_id)
            self._carry_out_delete(run_id)

    def _remove_leftovers(self) -> None:
        """A set-aside folder that no record names, beside a run of the same id: the
        folder goes, the run stays as it is and can be used."""
        for run_id in sorted(run_delete.leftovers(self.home)):
            with self._lock:
                if run_id in self._deleting or self._is_busy(run_id):
                    continue
                self._busy.add(run_id)
            try:
                aside = self.home / run_delete.DELETING_DIR / run_id
                if run_delete.on_one_disk(aside):
                    run_delete.remove_tree(aside)
                    log_event(LogEvent.LEFTOVER_REMOVED, level=logging.WARNING, run_id=run_id)
            except OSError as error:
                log_event(
                    LogEvent.SERVER_ERROR,
                    level=logging.ERROR,
                    run_id=run_id,
                    exc_type=exc_type_name(type(error)),
                )
            finally:
                with self._lock:
                    self._busy.discard(run_id)
                    self._idle.notify_all()

    def _carry_out_delete(self, run_id: str) -> dict[str, object] | None:
        """The delete itself, with the run marked busy and the lock not held. The finished
        record, or None when something is left: the run then stays in `_deleting`."""
        record = None
        try:
            record = self._delete_steps(run_id)
        except Exception as error:
            log_event(
                LogEvent.SERVER_ERROR,
                level=logging.ERROR,
                run_id=run_id,
                exc_type=exc_type_name(type(error)),
            )
        finally:
            with self._lock:
                self._busy.discard(run_id)
                if record is not None:
                    self._deleting.discard(run_id)
                self._idle.notify_all()
        if record is None:
            log_event(LogEvent.RUN_DELETE_UNFINISHED, level=logging.ERROR, run_id=run_id)
        else:
            log_event(LogEvent.RUN_DELETED, run_id=run_id)
        return record

    def _delete_steps(self, run_id: str) -> dict[str, object] | None:
        """Each step can be the last before a crash, and all of them can run again. The
        run under `runs/` is touched only when a record says its delete is waiting."""
        if not run_delete.store_is_sound(self.home):
            return None
        record = run_delete.read_record(self.home, run_id)
        if record is None or record["state"] != run_delete.NOT_FINISHED:
            if os.path.lexists(self.runs / run_id):
                return None
            raw_file = None if record is None else record["raw_file"]
            record = {**run_delete.new_record(run_id, _now()), "raw_file": raw_file}
        if run_delete.unlink_stand_ins(self.home, run_id) and record["raw_file"] is None:
            record["raw_file"] = dict(run_delete.RAW_NOT_CONFIRMED)
        folder = run_delete.where(self.home, run_id)
        if folder is not None:
            if not run_delete.on_one_disk(folder):
                return None
            try:
                facts = self._raw_file_goes(folder, run_id)
            except _NotRecordable:
                return None  # all of it stays where it is, and the next sweep tries again
            if facts is not None and (facts["verified_absent"] or record["raw_file"] is None):
                record["raw_file"] = facts
            run_delete.write_record(self.home, record)
            if folder.parent == self.runs:
                run_delete.set_aside(self.home, run_id)
            run_delete.remove_tree(self.home / run_delete.DELETING_DIR / run_id)
        lock = job_lock_path(self.home, run_id)
        lock.unlink(missing_ok=True)
        if not run_delete.is_gone(self.home, run_id):
            return None
        record.update(state=run_delete.DELETED, finished_at=_now(), verified_absent=True)
        run_delete.write_record(self.home, record)
        return record

    def _raw_file_goes(self, folder: Path, run_id: str) -> dict[str, object] | None:
        """The raw file through the disposal every other deletion takes, if one is still
        there, then what the run's records say of it. `_NotRecordable` when its deletion
        cannot be recorded: the run then stays whole."""
        try:
            job = self._read_record(folder)
        except _Refused:
            job = None
        kind = _recorded_job(folder, None if job is None else str(job["job"]))
        first = not _has_record(folder, WHEN_RUN_DELETED)
        self._dispose_raw(folder, run_id, kind, WHEN_RUN_DELETED, first=first)
        left = _raw_entries(folder)
        if folder.is_symlink() or (left is not None and left[0]):
            # Swapped, so its records are not ours. Or a file that could not be confirmed.
            return dict(run_delete.RAW_NOT_CONFIRMED)
        if any(_note_at(place) is not False for place in (folder, folder / BUNDLE_DIR)):
            raise _NotRecordable  # it holds a hash that is not on record yet (C4)
        facts = None if left is None else run_delete.raw_facts(folder)
        if left is None or (facts is None and any(folder.glob(f"{RAW_PENDING_NAME}.*.aside"))):
            return dict(run_delete.RAW_NOT_CONFIRMED)
        return facts

    # The job's own thread.

    def _signal(self, job: _Job) -> None:
        """SIGTERM, once. Call with the lock held."""
        if job.signalled or job.killed or job.process is None or job.process.poll() is not None:
            return
        job.process.send_signal(signal.SIGTERM)
        job.signalled = True

    def _argv(self, job: _Job) -> list[str]:
        raw = job.folder / RAW_DIR
        argv = [
            *self.command,
            "run",
            *("--input", str(raw / self._raw_name(job.folder))),
            *("--out", str(job.folder / BUNDLE_DIR)),
            *("--config", str(self.config)),
            *("--phase", job.kind.value),
            *("--workspace", WORKSPACE_ID),
        ]
        if job.kind is JobKind.INSPECT:
            # One id for a run, on the screen, in the log, in the lineage and on the pack.
            # It passed `RUN_ID` at the route, and again where the folder was looked up.
            argv += ["--inputs", str(job.folder / INPUTS_NAME), "--run-id", job.run_id]
        else:
            argv += ["--raw-retention", "delete"]
            reviewed = job.folder / REVIEWED_NAME
            if reviewed.is_file() and not reviewed.is_symlink():
                argv += ["--columns", str(reviewed)]
        return argv

    def _note(self, job: _Job, **changes: object) -> None:
        """Write the step, the row count or the pid into job.json while the job runs. A
        write that fails is not the job's failure: the next one tries again."""
        with self._lock:
            if job.run_id not in self._jobs:
                return
            record = {**job.record, **changes}
            if record == job.record:
                return
            job.record = record
            with contextlib.suppress(OSError, EngineError):
                _write_record(job.folder, record)

    def _read_child_line(self, job: _Job, line: bytes) -> None:
        """A step starting and the row count at ingest's end, from the child's log."""
        event = _child_event(line)
        if event is None:
            return
        name = event.get("event")
        if name == _STEP_STARTED:
            if not job.ready:
                with self._lock:
                    job.ready = True
                    if job.cancel_requested:
                        self._signal(job)
            step = event.get("step")
            if isinstance(step, str) and step in STEP_NAMES:
                self._note(job, step=step)
        elif name == _FILE_LOADED:
            rows = event.get("rows")
            if _is_count(rows):
                self._note(job, rows=rows)

    def _supervise(self, job: _Job, argv: list[str]) -> tuple[JobState, ErrorCode | None]:
        """Run the child to its end. Its stdout is dropped. Its stderr is read for the
        steps it starts, its row count, and the code on its failure line, nothing else.

        The child holds the job's lock file for its whole life (`job_lock_path`)."""
        lock = job_lock_path(self.home, job.run_id)
        handle = _open_lock(lock)
        try:
            if not _try_lock(handle):
                return JobState.FAILED, ErrorCode.UNEXPECTED_ERROR
            try:
                process = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    cwd=self.runs,
                    start_new_session=True,  # a Ctrl-C at the terminal reaches the server only
                    pass_fds=(handle,),
                )
            except OSError:
                return JobState.FAILED, ErrorCode.UNEXPECTED_ERROR
        finally:
            # The child has its own copy now. The lock lives as long as the child does.
            os.close(handle)
        with self._lock:
            job.process = process
            if job.killed:
                process.kill()
        self._note(job, pid=process.pid)
        stderr = process.stderr
        assert stderr is not None
        reported: ErrorCode | None = None
        with stderr:
            for line in iter(lambda: stderr.readline(_MAX_CHILD_LINE), b""):
                self._read_child_line(job, line)
                if reported is None:
                    reported = _reported_code(line)
        returncode = process.wait()
        if returncode == 0:
            return JobState.DONE, None
        if returncode < 0:
            # A signal the CLI could not handle, SIGKILL among them, ended it. Whatever
            # it was doing with the raw file may not have finished. Never `cancelled`.
            return JobState.FAILED, ErrorCode.RAW_DELETE_UNCONFIRMED
        if job.signalled and reported is ErrorCode.INTERRUPTED:
            return JobState.CANCELLED, ErrorCode.INTERRUPTED
        return JobState.FAILED, reported or ErrorCode.UNEXPECTED_ERROR

    def _run(self, job: _Job) -> None:
        state, code = JobState.FAILED, ErrorCode.UNEXPECTED_ERROR
        try:
            try:
                state, code = self._supervise(job, self._argv(job))
            except _NoRawFile:
                code = ErrorCode.RAW_FILE_MISSING
            except Exception as error:
                self._log_error(job, type(error))
            if state is not JobState.DONE:
                # Only a done Inspect keeps the raw file. A child ended by a signal left
                # it unconfirmed, unless the server has now deleted it and seen it gone.
                deleted = self._dispose_raw(job.folder, job.run_id, job.kind.value, WHEN_AFTER_JOB)
                if deleted and code is ErrorCode.RAW_DELETE_UNCONFIRMED:
                    code = ErrorCode.UNEXPECTED_ERROR
        except Exception as error:
            self._log_error(job, type(error))
        finally:
            self._finish(job, state, code)

    def _log_error(self, job: _Job, exc_class: type) -> None:
        log_event(
            LogEvent.SERVER_ERROR,
            level=logging.ERROR,
            run_id=job.run_id,
            exc_type=exc_type_name(exc_class),
        )

    # The raw file after a job that failed or was cancelled, or at the idle limit.

    def _dispose_raw(
        self,
        folder: Path,
        run_id: str,
        kind: str | None,
        when: str,
        *,
        first: bool = True,
        absent: bool = False,
    ) -> bool:
        """Delete every regular file left in `raw/`, check each is gone, and record it.
        True only when there was a regular file, here or in the note of a deletion this
        call settled, and this call saw every one gone.

        `first` is a disposal with no record yet: every outcome is recorded, and so is
        each link or folder in `raw/`, which is never followed or deleted, as not deleted
        with `not_a_regular_file`. A retry (`first` False) records only what it deleted:
        its failure was recorded before, and a `raw_file_kept` line says it again.
        `absent` records a first disposal that found nothing at all in a real `raw/`, as
        not deleted with `already_absent` (R1), and one that found no `raw/`, or a link in
        its place, once, with `raw_folder_missing` (fix round 6).

        What goes is written down first (`raw_deletion_pending.json`: hash and size) and
        is on disk before the file is unlinked. So a crash, or a folder that takes no
        record, never loses it: the next disposal records what the last one deleted. When
        that note cannot be written, nothing is deleted. A run delete then takes nothing
        else either: `_NotRecordable`. When `raw/` cannot say whether a file went, nothing
        is recorded and the note stays (fix round 5). While a note cannot be read, or not
        be settled, nothing is deleted and no note is written or removed (fix round 6)."""
        look = _look_in_raw(folder)
        if look is None:
            _unreadable(run_id)
            return False
        files, others, inode = look
        try:
            pending = _take_note(folder)
            settled = self._settle(folder, run_id, pending, files, inode, when)
        except _NotRecordable:
            if when == WHEN_RUN_DELETED:
                raise
            pending = settled = None
        known = settled is not None
        settled, elsewhere = settled or ([], False)
        if not files:
            deletions = []
        elif known and self._note_pending(folder, run_id, kind, when, files, inode, settled):
            tried = _delete_raw(folder / RAW_DIR, files)
            deletions = [deletion for deletion in tried if deletion is not None]
            if len(deletions) < len(tried):
                _unreadable(run_id)
                return False
            if any(deletion.reason == REASON_MOVED for deletion in deletions):
                # First, so that a crash here cannot have the note claim that file (C2).
                _drop_pending(folder)
        elif when == WHEN_RUN_DELETED and _could_be_confirmed(folder / RAW_DIR, files):
            raise _NotRecordable
        else:
            deletions = [_Deletion(False, "delete_failed") for _ in files]
        deletions = settled + deletions
        deleted = (bool(deletions) or elsewhere) and all(
            deletion.verified_absent for deletion in deletions
        )
        if first:
            recorded = deletions + [_Deletion(False, REASON_NOT_REGULAR) for _ in others]
            if not recorded and absent and known and inode is not None:
                recorded = [_Deletion(False, REASON_ALREADY_ABSENT)]
        else:
            recorded = [d for d in deletions if d.verified_absent or d.reason == REASON_MOVED]
            if not all(deletion.verified_absent for deletion in deletions):
                log_event(
                    LogEvent.RAW_FILE_KEPT,
                    level=logging.ERROR,
                    run_id=run_id,
                    code=ErrorCode.RAW_DELETE_FAILED.value,
                )
        if absent and inode is None and not _has_record(folder, when):
            recorded = [_Deletion(False, REASON_FOLDER_MISSING)]
        if recorded:
            self._record_deletion(folder, run_id, kind, recorded, when)
        if known and (files or pending is not None):
            _drop_pending(folder)
        return deleted

    def _settle(
        self,
        folder: Path,
        run_id: str,
        pending: _Pending | None,
        files: list[str],
        inode: int | None,
        when: str,
    ) -> tuple[list[_Deletion], bool] | None:
        """What an earlier disposal, or Apply itself, deleted and did not record: the files
        its note names that are no longer in `raw/`. They are returned to be recorded with
        this disposal when it has the same `when`, else recorded here, under their own, and
        the flag says so. The time is when the engine saw the file gone, which is no
        earlier than it went. `inode` is the folder `files` was read from, None when there
        is no `raw/`. None while a file in it cannot be read, since it may be one the note
        names. `_NotRecordable` while it is not the folder the note's files were in. The
        note then stays as it is and nothing is deleted."""
        if pending is None:
            return [], False
        left = [facts for facts in _hashes(folder / RAW_DIR, files) if facts is not None]
        if len(left) < len(files):
            return None
        gone: list[_Deletion] = []
        for sha, size in pending.files:
            if (sha, size) in left:
                left.remove((sha, size))
            elif not _recorded_since(folder, pending, sha):
                gone.append(_Deletion(True, None, sha, size, _now()))
        if gone and (inode is None or pending.folder != inode):
            raise _NotRecordable
        if pending.when == when:
            return gone, False
        if gone:
            self._record_deletion(folder, run_id, pending.job, gone, pending.when)
        _drop_pending(folder)
        return [], bool(gone)

    def _note_pending(
        self,
        folder: Path,
        run_id: str,
        kind: str | None,
        when: str,
        files: list[str],
        inode: int | None,
        settled: list[_Deletion],
    ) -> bool:
        """The note, on disk. False when it could not be written. A file that cannot be
        hashed is not in it: it is not deleted either."""
        hashes = [facts for facts in _hashes(folder / RAW_DIR, files) if facts is not None]
        hashes += [(str(one.sha256), one.size_bytes or 0) for one in settled]
        try:
            _make_room(folder / RAW_PENDING_NAME)
            _write_json(folder, RAW_PENDING_NAME, pending_note(kind, when, hashes, inode))
        except (OSError, EngineError) as error:
            log_event(
                LogEvent.SERVER_ERROR,
                level=logging.ERROR,
                run_id=run_id,
                exc_type=exc_type_name(type(error)),
            )
            return False
        return True

    def _record_deletion(
        self,
        folder: Path,
        run_id: str,
        kind: str | None,
        deletions: list[_Deletion],
        when: str,
    ) -> None:
        """In the bundle's lineage when it has an intact one, one event per file, as the
        CLI records its own deletion. Else in `<run>/raw_deletion.json`, one record for
        the run: the file's hash and size when there was one file, null when there were
        more. Hashes, sizes and fixed words only. `kind` is the job that left the file:
        `inspect`, `apply`, `sheets`, or None when there is no job to read.

        A run delete takes its facts from these records, so it writes to the lineage only
        when it would believe it."""
        in_lineage = when != WHEN_RUN_DELETED or run_delete.is_own_lineage(
            folder / BUNDLE_DIR / LINEAGE_NAME
        )
        for deletion in deletions:
            in_lineage = in_lineage and self._append_lineage(
                folder / BUNDLE_DIR, *_lineage_event(deletion, when)
            )
        if not in_lineage:
            one = deletions[0] if len(deletions) == 1 else None
            # An empty `raw/` was read, so its absence is verified (fix round 3, N2).
            failed = [
                deletion
                for deletion in deletions
                if not deletion.verified_absent and deletion.reason != REASON_ALREADY_ABSENT
            ]
            record = {
                "schema": RAW_DELETION_SCHEMA,
                "job": kind,
                "when": when,
                "deleted_at": max((d.deleted_at or "" for d in deletions), default="") or None,
                "sha256": one.sha256 if one else None,
                "size_bytes": one.size_bytes if one else None,
                "verified_absent": not failed,
                "reason": next((d.reason for d in deletions if not d.verified_absent), None),
            }
            _write_json(folder, RAW_DELETION_NAME, record)
        for deletion in deletions:
            if deletion.verified_absent:
                log_event(
                    LogEvent.RAW_FILE_DELETED,
                    level=logging.INFO,
                    run_id=run_id,
                    size_bytes=deletion.size_bytes,
                    in_lineage=in_lineage,
                )
            else:
                log_event(
                    LogEvent.RAW_FILE_KEPT,
                    level=logging.ERROR,
                    run_id=run_id,
                    code=ErrorCode.RAW_DELETE_FAILED.value,
                    in_lineage=in_lineage,
                )

    def _append_lineage(
        self, bundle: Path, operation: str, parameters: dict[str, str | int | bool | None]
    ) -> bool:
        """One event added to an intact chain. False when there is none to add to."""
        path = bundle / LINEAGE_NAME
        if bundle.is_symlink() or path.is_symlink() or not path.is_file():
            return False
        try:
            report = verify_chain(path)
            if not report.ok or report.run_id is None:
                return False
            writer = LineageWriter(path, run_id=report.run_id, config_hashes=self._config_hashes)
            writer.emit(step=STEP_NAME, operation=operation, parameters=parameters)
        except (OSError, EngineError):
            return False
        return True

    def _finish(self, job: _Job, state: JobState, code: ErrorCode | None) -> None:
        error_code = code.value if code is not None else None
        written = True
        with self._lock:
            record = dict(job.record)
            # The row count stays. The step and the pid were only while it ran.
            record.update(
                state=state.value,
                error_code=error_code,
                finished_at=_now(),
                step=None,
                pid=None,
            )
            try:
                if job.folder.is_dir():
                    _write_record(job.folder, record)
            except (OSError, EngineError):
                written = False
                self._unwritten[job.run_id] = record  # the next sweep writes it
            job.record = record
            # The child has ended, so no one holds its lock. It goes before the run can
            # take another job, which would take a lock file of its own (S1).
            with contextlib.suppress(OSError):
                job_lock_path(self.home, job.run_id).unlink()
            self._jobs.pop(job.run_id, None)
        event = {
            JobState.DONE: LogEvent.JOB_DONE,
            JobState.FAILED: LogEvent.JOB_FAILED,
            JobState.CANCELLED: LogEvent.JOB_CANCELLED,
        }[state]
        log_event(
            event,
            level=logging.INFO if state is JobState.DONE else logging.WARNING,
            phase=job.kind.value,
            run_id=job.run_id,
            code=error_code,
            record_written=written,
        )


def _lineage_event(
    deletion: _Deletion, when: str
) -> tuple[str, dict[str, str | int | bool | None]]:
    """The operation and parameters of a deletion's lineage event."""
    if deletion.verified_absent:
        return OP_DELETED, {
            "sha256": deletion.sha256,
            "size_bytes": deletion.size_bytes,
            "verified_absent": True,
            "when": when,
            "retention": RawRetention.DELETE.value,
            "deleted_at": deletion.deleted_at,
        }
    return OP_NOT_DELETED, {
        "reason": deletion.reason,
        "retention": RawRetention.DELETE.value,
        "when": when,
    }


def _raw_entries(folder: Path) -> tuple[list[str], list[str]] | None:
    """What `raw/` holds: its regular files, then everything else (links, folders), by
    name. No link is followed. Both empty when there is no `raw/` to look in. None when
    `raw/` cannot be read: that is never taken for an empty folder (fix round 3)."""
    look = _look_in_raw(folder)
    return None if look is None else look[:2]


def _look_in_raw(folder: Path) -> tuple[list[str], list[str], int | None] | None:
    """`_raw_entries`, and the inode number of the folder they were read from. That is None
    when there is no `raw/` to look in."""
    raw = folder / RAW_DIR
    try:
        if folder.is_symlink() or raw.is_symlink() or not raw.is_dir():
            return [], [], None
        files: list[str] = []
        others: list[str] = []
        handle = os.open(raw, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            with os.scandir(handle) as listing:
                for entry in listing:
                    (files if entry.is_file(follow_symlinks=False) else others).append(entry.name)
            inode = os.fstat(handle).st_ino
        finally:
            os.close(handle)
    except FileNotFoundError:
        return [], [], None
    except OSError:
        return None
    return sorted(files), sorted(others), inode


def _read_json(path: Path, limit: int = MAX_RECORD_BYTES) -> dict[str, object] | None:
    """A small record's object, or None: missing, not a regular file, too big, not JSON."""
    try:
        return _read_known(path, limit)
    except _NotRecordable:
        return None


def _read_known(path: Path, limit: int = MAX_RECORD_BYTES) -> dict[str, object] | None:
    """`_read_json` for a record that decides about a deletion: `_NotRecordable` when
    something is there and cannot be read. That is not "no record" (fix round 6, C1). A
    link, a folder, a pipe or a file that is too big was looked at, and is no record."""
    try:
        found = json.loads(read_small(path, limit))
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        try:
            there = os.lstat(path)
        except OSError:
            raise _NotRecordable from None
        if stat.S_ISREG(there.st_mode) and there.st_size <= limit:
            raise _NotRecordable from None
        return None
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def _bundle_log(folder: Path) -> Path | None:
    """The bundle's lineage when there is one, not behind a link. `_NotRecordable` when it
    is there and cannot be opened."""
    path = folder / BUNDLE_DIR / LINEAGE_NAME
    try:
        if not run_delete.is_real_folder(path.parent) or not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with path.open("rb"):
            return path
    except FileNotFoundError:
        return None
    except OSError:
        raise _NotRecordable from None


def _hashes(raw: Path, names: list[str]) -> list[tuple[str, int] | None]:
    """Hash and size of each file of `raw/`, None for one that cannot be read."""
    if not names:
        return []  # the storage would make a `raw/` that is not there
    storage = LocalFolderStorage(raw)
    found: list[tuple[str, int] | None] = []
    for name in names:
        opened = None
        with contextlib.suppress(OSError, EngineError):
            identity = storage.identity(name)
            opened = None if identity is None else storage.sha256_open(name, identity)
        if opened is not None:
            opened.file.close()
        found.append(None if opened is None else (opened.sha256, opened.size))
    return found


def _could_be_confirmed(raw: Path, names: list[str]) -> bool:
    """Every file of `raw/` can be read and has one name. Only then could its deletion be
    recorded as confirmed, so only then is there something for a run delete to wait for."""
    storage = LocalFolderStorage(raw)
    return None not in _hashes(raw, names) and all(
        (storage.identity(name) or (0, 0, 0))[2] == 1 for name in names
    )


def _read_pending(folder: Path) -> _Pending | None:
    """The note of a disposal with no record yet. Three answers (fix round 6, C1): the
    note, None when there is none, and `_NotRecordable` when that is not known. A regular
    file that was read and is not in the note's shape is no note: it is set beside itself
    as it is, with a log line, so it is not lost and stops no deletion."""
    there = _note_at(folder)
    if there is None:
        raise _NotRecordable
    if not there:
        return None
    pending = _as_pending(_read_known(folder / RAW_PENDING_NAME))
    if pending is None:
        try:
            _set_beside(folder / RAW_PENDING_NAME)
        except OSError:
            raise _NotRecordable from None
        log_event(LogEvent.RAW_NOTE_SET_ASIDE, level=logging.ERROR, run_id=folder.name)
    return pending


def _as_pending(note: dict[str, object] | None) -> _Pending | None:
    if note is None or set(note) != PENDING_KEYS:
        return None
    job, when, begun_at, files = (note[key] for key in ("job", "when", "begun_at", "files"))
    if (
        note["schema"] != PENDING_SCHEMA
        or job not in {None, SHEETS_JOB, *(kind.value for kind in JobKind)}
        or when not in WHENS
        or not _is_timestamp(begun_at)
        or not (note["folder"] is None or _is_count(note["folder"]))
        or not isinstance(files, list)
    ):
        return None
    listed: list[tuple[str, int]] = []
    for one in files:
        if not isinstance(one, dict) or set(one) != {"sha256", "size_bytes"}:
            return None
        sha, size = one["sha256"], one["size_bytes"]
        if not isinstance(sha, str) or not _SHA256.fullmatch(sha) or not _is_count(size):
            return None
        listed.append((sha, size))
    return _Pending(job, str(when), str(begun_at), note["folder"], tuple(listed))


# What a write of the note leaves when it is cut before its rename.
_CUT_NOTE = re.compile(re.escape(f".{RAW_PENDING_NAME}.") + r"[0-9a-f]{16}\.tmp")


def _note_at(folder: Path) -> bool | None:
    """Whether a regular file has the note's name in this folder. A link, a folder or a
    pipe there is not a note: it is never followed and stops no deletion (fix round 5).
    None when that cannot be looked at: there may be one."""
    try:
        return stat.S_ISREG(os.lstat(folder / RAW_PENDING_NAME).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None


def _make_room(place: Path) -> None:
    """A folder where the note goes is set beside it as it is. A file cannot replace it.
    Anything else that is there is replaced by the note's own rename."""
    if run_delete.is_real_folder(place):
        _set_beside(place)


def _set_beside(place: Path) -> None:
    os.rename(place, place.with_name(f"{place.name}.{secrets.token_hex(8)}.aside"))


def _take_note(folder: Path) -> _Pending | None:
    """Move the note Apply left in `bundle/` beside `raw/`, where the server keeps its own.
    One rename, so it is always at one of the two. Apply leaves one when it was killed or
    its disk was full. Returns the note that is now there, or None. `_NotRecordable` when
    one cannot be read or moved, or the bundle cannot be looked at.
    Call only when no child of the run lives, since a live Apply may be writing it."""
    bundle = folder / BUNDLE_DIR
    if not run_delete.is_real_folder(folder):
        return None
    noted: bool | None = False
    if run_delete.is_real_folder(bundle):
        run_delete.clear_cut_writes(bundle, _CUT_NOTE)
        noted = _note_at(bundle)
    if noted is None:
        raise _NotRecordable
    pending = _read_pending(folder)
    if pending is not None or not noted:
        return pending  # the server's own is settled first
    try:
        _make_room(folder / RAW_PENDING_NAME)
        os.replace(bundle / RAW_PENDING_NAME, folder / RAW_PENDING_NAME)
        sync_folder(folder)
        sync_folder(bundle)
    except OSError:
        raise _NotRecordable from None
    return _read_pending(folder)


def _drop_pending(folder: Path) -> None:
    """The disposal is recorded. A note that stays is seen to be recorded next time."""
    with contextlib.suppress(OSError):
        os.unlink(folder / RAW_PENDING_NAME)
        sync_folder(folder)


def _recorded_since(folder: Path, pending: _Pending, sha: str) -> bool:
    """Whether this file's deletion was recorded after the note was written. A lineage is
    believed only when its chain is intact: a line cut by a full disk is no record, even
    when only its newline is missing (fix round 5). Apply's one file is settled too when
    the lineage says that another program moved it (fix round 6)."""
    records = [_read_known(folder / RAW_DELETION_NAME)]
    path = _bundle_log(folder)
    try:
        events = read_events(path) if path is not None and verify_chain(path).ok else []
    except OSError:
        raise _NotRecordable from None
    for event in events:
        parameters = event.get("parameters")
        if event.get("step") != STEP_NAME or not isinstance(parameters, dict):
            continue
        if event.get("operation") == OP_DELETED:
            records.append(parameters)
        elif (
            parameters.get("reason") == REASON_MOVED
            and len(pending.files) == 1
            and str(event.get("timestamp")) >= pending.begun_at
        ):
            return True
    return any(
        record is not None
        and record.get("when") == pending.when
        and record.get("verified_absent") is True
        # Null: one record for several files, which a run without a lineage has.
        and record.get("sha256") in (sha, None)
        and str(record.get("deleted_at") or "") >= pending.begun_at
        for record in records
    )


def _unreadable(run_id: str) -> None:
    log_event(LogEvent.RAW_FOLDER_UNREADABLE, level=logging.ERROR, run_id=run_id)


def _expired_state(folder: Path) -> object:
    """`raw_deleted` in expired.json: True, False, None, or None when unreadable."""
    expired = _read_json(folder / EXPIRED_NAME)
    return None if expired is None else expired.get("raw_deleted")


def _set_raw_deleted(folder: Path, gone: bool) -> None:
    """`raw_deleted` true when no regular file is left, else false (an attempt failed).
    The rest of expired.json as it was."""
    expired = _read_json(folder / EXPIRED_NAME)
    if expired is None or set(expired) != EXPIRED_KEYS:
        return
    if expired["raw_deleted"] is not gone:
        _write_json(folder, EXPIRED_NAME, {**expired, "raw_deleted": gone})


def _has_record(folder: Path, when: str) -> bool:
    """Whether a disposal with this `when` is recorded already: in `raw_deletion.json`,
    or as a server disposal in the bundle's lineage."""
    deletion = _read_known(folder / RAW_DELETION_NAME)
    if deletion is not None and deletion.get("when") == when:
        return True
    path = _bundle_log(folder)
    if path is None:
        return False
    try:
        with path.open("rb") as lines:
            for line in lines:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                parameters = event.get("parameters") if isinstance(event, dict) else None
                if (
                    isinstance(parameters, dict)
                    and event.get("step") == STEP_NAME
                    and event.get("operation") in {OP_DELETED, OP_NOT_DELETED}
                    and parameters.get("when") == when
                ):
                    return True
    except OSError:
        raise _NotRecordable from None
    return False


def _recorded_job(folder: Path, default: str | None) -> str | None:
    """The `job` of the run's `raw_deletion.json`, when it has one: the sheets route
    records `sheets` there, while job.json says `inspect`."""
    deletion = _read_known(folder / RAW_DELETION_NAME)
    if deletion is None:
        return default
    job = deletion.get("job")
    if job is not None and job not in (SHEETS_JOB, *(kind.value for kind in JobKind)):
        return default
    return None if job is None else str(job)


def _checked_sheets(stdout: bytes) -> list[dict[str, object]] | None:
    """The CLI's `sheets` line in its own shape, as `[{index, name}]`, or None."""
    if len(stdout) > MAX_SHEETS_OUTPUT:
        return None
    try:
        result = json.loads(stdout)
    except (ValueError, RecursionError):
        return None
    if not isinstance(result, dict) or not isinstance(result.get("sheets"), list):
        return None
    sheets = result["sheets"]
    if len(sheets) > MAX_SHEETS:
        return None
    listed: list[dict[str, object]] = []
    for sheet in sheets:
        if not isinstance(sheet, dict):
            return None
        index, name = sheet.get("index"), sheet.get("name")
        shown, visible = sheet.get("name_shown"), sheet.get("visible")
        if type(index) is not int or index < 1 or type(shown) is not bool:
            return None
        if type(visible) is not bool:
            return None
        if not isinstance(name, str) or not 1 <= len(name) <= MAX_SHEET_NAME:
            return None
        if not shown or has_unshown_character(name):
            # The CLI did not show it, or it holds what no sheet name should: its number.
            name = f"sheet_{index}"
        # Hidden sheets are listed with a mark (2b-1 fix round 1, D1).
        listed.append({"index": index, "name": name, "hidden": not visible})
    return listed


# --- HTTP ---


def check_web_origin(web_origin: str) -> None:
    """The web app's origin is on this machine: `http://127.0.0.1:<port>` or
    `http://localhost:<port>`. Anything else refuses to start."""
    found = _WEB_ORIGIN.fullmatch(web_origin) if isinstance(web_origin, str) else None
    if found is None or not 1 <= int(found.group(1)) <= 65535:
        raise EngineError(ErrorCode.USAGE)


class LocalServer(ThreadingHTTPServer):
    """Bound to 127.0.0.1. The port is the one asked for, or one the system picks for 0."""

    daemon_threads = True
    block_on_close = False
    # The base class queues 5 connections. A burst of clicks can bring more at once.
    request_queue_size = 64

    def __init__(self, runner: JobRunner, port: int, web_origin: str) -> None:
        check_web_origin(web_origin)
        if type(port) is not int or not 0 <= port <= 65535:
            raise EngineError(ErrorCode.USAGE)
        self.runner = runner
        self.web_origin = web_origin
        super().__init__((HOST, port), _Handler)
        # A connection can go away before it is taken. The loop must not wait for the
        # next one then: it could not see that it was asked to stop.
        self.socket.settimeout(ACCEPT_SECONDS)
        self.port: int = self.server_address[1]
        self.allowed_hosts = frozenset({f"{HOST}:{self.port}", f"localhost:{self.port}"})

    def server_bind(self) -> None:
        # HTTPServer looks up the host's name here. A local server has no need to.
        socketserver.TCPServer.server_bind(self)
        self.server_name = "localhost"
        self.server_port = self.server_address[1]

    def service_actions(self) -> None:
        """The serving loop calls this after each request, and at least twice a second."""
        _stop_if_asked()

    def handle_error(self, request: object, client_address: object) -> None:
        """The base class prints a traceback. This logs the event only."""
        log_event(LogEvent.SERVER_ERROR, level=logging.ERROR)


def make_server(runner: JobRunner, port: int, web_origin: str) -> LocalServer:
    return LocalServer(runner, port, web_origin)


class _Handler(BaseHTTPRequestHandler):
    server: LocalServer
    protocol_version = "HTTP/1.0"
    server_version = "prepgate-engine"
    timeout = REQUEST_TIMEOUT_SECONDS

    _status = 0
    _code: str | None = None
    # The body of `PUT /review`, the one route that reads one (slice 3b-1).
    _body: bytes = b""
    # The review routes answer in UTF-8, not in `\u` escapes (3b-1 fix round 1, item 5).
    _unicode = False

    def version_string(self) -> str:
        return self.server_version

    def log_message(self, format: str, *args: object) -> None:
        """The base class writes the request line, which the caller controls. Not here."""

    def log_request(self, code: object = "-", size: object = "-") -> None:
        """Each request is logged once by `_handle`, as a status and a code."""

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """The base class answers a request it cannot parse with HTML that quotes it. This
        answer is fixed JSON. A method with no handler gets 405."""
        refusal = METHOD if code == 501 else BAD_REQUEST
        with contextlib.suppress(OSError):
            self._refuse(refusal)
        self._log()

    def _reply(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, sort_keys=True, ensure_ascii=not self._unicode).encode("utf-8")
        if self.request_version == "HTTP/0.9":
            # HTTP/0.9 has no status line or headers. This reply has both.
            self.request_version = "HTTP/1.0"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True
        self._status = status
        error_code = payload.get("error_code")
        self._code = error_code if isinstance(error_code, str) else None

    def _refuse(self, refusal: Refusal) -> None:
        self._reply(refusal.status, {"error_code": refusal.code, "message": refusal.message})

    def _log(self) -> None:
        log_event(LogEvent.HTTP_REQUEST, status=self._status, code=self._code)

    def _screen(self) -> Refusal | None:
        """Host, Origin, Sec-Fetch-Site and body size, before any routing."""
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or hosts[0].strip().lower() not in self.server.allowed_hosts:
            return FORBIDDEN
        origins = self.headers.get_all("Origin")
        if origins is not None and (len(origins) != 1 or origins[0] != self.server.web_origin):
            return FORBIDDEN
        # A browser says where a request comes from. Only its own page, or a person
        # typing the address, may reach the engine that way.
        sites = self.headers.get_all("Sec-Fetch-Site")
        if sites is not None and (len(sites) != 1 or sites[0].strip() not in _FETCH_SITES):
            return FORBIDDEN
        if self.headers.get_all("Transfer-Encoding") is not None:
            return BAD_REQUEST
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) > 1:
            return BAD_REQUEST
        found = _ROUTE.fullmatch(self.path)
        takes_body = self.command == "PUT" and found is not None and found.group(2) == "review"
        if lengths:
            text = lengths[0].strip()
            if not _CONTENT_LENGTH.fullmatch(text):
                return BAD_REQUEST
            size = int(text)
            if size > (MAX_REVIEW_BODY_BYTES if takes_body else MAX_BODY_BYTES):
                return TOO_LARGE
            if size:
                data = self.rfile.read(size)
                if not takes_body:
                    return None  # no other route reads a body: it is dropped unread
                if len(data) != size:
                    return BAD_REQUEST
                self._body = data
        return None

    def _route(self) -> tuple[int, dict[str, object]] | Refusal:
        runner = self.server.runner
        if self.path == "/health":
            if self.command != "GET":
                return METHOD
            return 200, {"status": "ok", "engine_version": __version__}
        whole = _RUN_ROUTE.fullmatch(self.path)
        if whole is not None:
            if self.command != "DELETE":
                return METHOD
            try:
                return 200, runner.delete(whole.group(1))
            except _Refused as refused:
                return _REFUSAL_OF[type(refused)]
        found = _ROUTE.fullmatch(self.path)
        if found is None:
            return NOT_FOUND
        run_id, action = found.group(1), found.group(2)
        if self.command not in _METHODS[action]:
            return METHOD
        if runner.run_folder(run_id) is None:
            return RUN_NOT_FOUND
        try:
            if action == "job":
                record = runner.job(run_id)
                return NO_JOB if record is None else (200, record)
            if action == "cancel":
                return 202, runner.cancel(run_id)
            if action == "sheets":
                return runner.sheets(run_id)
            if action == "review":
                self._unicode = True
                if self.command == "GET":
                    return 200, runner.review(run_id)
                return runner.save_review(run_id, self._body)
            return 202, runner.start(run_id, JobKind(action))
        except _ReviewIncomplete:
            # An engine code with the engine's own sentence, as the contract names it.
            code = ErrorCode.REVIEW_INCOMPLETE
            return 409, {"error_code": code.value, "message": ENGINE_MESSAGES[code]}
        except _Refused as refused:
            return _REFUSAL_OF[type(refused)]

    def _handle(self) -> None:
        try:
            refusal = self._screen()
            outcome = refusal if refusal is not None else self._route()
            if isinstance(outcome, Refusal):
                self._refuse(outcome)
            else:
                self._reply(*outcome)
        except Exception as error:
            log_event(
                LogEvent.SERVER_ERROR, level=logging.ERROR, exc_type=exc_type_name(type(error))
            )
            with contextlib.suppress(Exception):
                self._refuse(INTERNAL)
        self._log()

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _handle


# --- The command ---

# A closed terminal sends SIGHUP. It stops the server the way SIGTERM and Ctrl-C do.
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP)


class _Stopped(KeyboardInterrupt):
    """SIGTERM or SIGHUP to the server. It stops the way Ctrl-C does."""


class _StopAsked:
    """Whether a stop signal came. The handler raises nothing: Python drops an exception
    raised inside a cleanup callback, and one raised before it can be caught would end
    the process with the start's thread inside a deletion (fix rounds 2 and 3 of 5b)."""

    yes = False


def _ask_to_stop(signum: int, frame: object) -> None:
    _StopAsked.yes = True


def _stop_if_asked() -> None:
    """The main thread calls this where it can stop: while it waits for the start-up
    work, and after each turn of the serving loop."""
    if _StopAsked.yes:
        raise _Stopped


@contextlib.contextmanager
def _stop_signals() -> Iterator[None]:
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    _StopAsked.yes = False
    previous = {number: signal.signal(number, _ask_to_stop) for number in _STOP_SIGNALS}
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
        _StopAsked.yes = False


def _ignore_stop_signals() -> None:
    """While the server stops, a second SIGTERM or SIGHUP must not cut short the wait for
    a job that is deleting its raw file. A second Ctrl-C still stops it at once."""
    if threading.current_thread() is threading.main_thread():
        for number in _STOP_SIGNALS:
            signal.signal(number, signal.SIG_IGN)


def serve(
    home: str | None,
    config: Path,
    port: int,
    web_origin: str,
    announce: Callable[[int], None],
) -> int:
    """Serve until Ctrl-C, SIGTERM or SIGHUP. Then cancel the running jobs, wait for
    them, and return 0. A bad config, port, web origin or home refuses to start.

    The port is bound first, then the home folder's lock is taken, and only then are the
    jobs a stopped server left `running` failed. A second server on the same port or the
    same home stops with a plain message and changes nothing."""
    check_web_origin(web_origin)
    home_path = resolve_home(home)
    preflight_config(load_config(config))
    runner = JobRunner(home_path, config)
    try:
        server = make_server(runner, port, web_origin)
    except OSError:
        raise EngineError(ErrorCode.SERVER_PORT_UNAVAILABLE) from None
    with _stop_signals():
        try:
            runner.open()
        except BaseException:
            server.server_close()
            raise
        try:
            log_event(LogEvent.SERVER_STARTED, port=server.port)
            announce(server.port)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            _ignore_stop_signals()
            server.server_close()
            runner.shutdown(SHUTDOWN_SECONDS)
            log_event(LogEvent.SERVER_STOPPED)
    return 0
