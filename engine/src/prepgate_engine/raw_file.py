# SPDX-License-Identifier: Apache-2.0
"""What Apply does with the raw input file it was given: keep it or delete it.

Spec "raw file life", AC 13, scenarios 7, 8 and 10, decisions D22 and D30.

- `keep`, the command-line default (D22): the local input is never deleted. Lineage
  records `raw_file_not_deleted` with the reason `local_run`.
- `delete`: the input is deleted at the end of Apply by the `raw_file` step, and also
  when Apply fails or is cancelled (`dispose_after_failure`, called by the command line).
  The deletion goes through the storage adapter the run read the file with, names the one
  key it was given, never follows a link, and is refused when that name is no longer the
  upload Apply read (another device or inode, a link, or another SHA-256) or when the file
  has a second name (a hard link), since deleting one name would not remove its
  contents. The engine then checks the name is gone and records the time, the SHA-256
  and the size in lineage. A file that cannot be deleted, or is still there,
  fails the run.
- The deletion is never without its record (D74, fix round 4 of slice 5b). The SHA-256
  and the size are in the output folder and synced (`raw_deletion_pending.json`, the
  local server's own note) before the unlink, and the note goes once lineage holds the
  deletion. When it cannot be written, the file is not touched and the run fails. When the
  event cannot be written, the note stays: the local server records the deletion from it.
- Gone means that the file that was hashed, still open, has no name left, and that its own
  name is not found in the folder it was read from (`Storage.fate`, fix rounds 5 and 6).
  When the name is free and the file still has another, a different program moved it: that
  is recorded as not deleted, with `moved`. When the folder cannot be read it is not
  known: nothing is recorded and the note stays.
- Every outcome that is recorded ends the note. A file is not touched when `absent` could
  not say afterwards whether it went (fix round 6).

The setting comes from `--raw-retention` or, without the flag, from
`config/retention/raw_file.yaml`. Only Apply takes it.

The same file holds `idle_limit_minutes` (slice 2b-1, spec scenario 8, D47): how long a
raw file waits after a done Inspect before the local server's idle sweep deletes it.
A command-line run checks the value with the rest of the config, but never acts on it.
"""

import contextlib
import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from prepgate_engine.config import LoadedConfig
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode, exc_type_name
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.settings import _load, _Reader, _Refused
from prepgate_engine.sigterm import held
from prepgate_engine.storage import Fate

RETENTION_FILE = "retention/raw_file.yaml"
STEP_NAME = "raw_file"
OP_DELETED = "raw_file_deleted"
OP_NOT_DELETED = "raw_file_not_deleted"
# Another program moved the file as it was being deleted, or gave it a second name.
REASON_MOVED = "moved"
WHEN_END = "end_of_apply"
WHEN_FAILED = "after_failure"
# The local server's own deletions: after a job that failed or was cancelled, and at its
# idle sweep (slice 2b-1).
WHEN_AFTER_JOB = "after_job"
WHEN_IDLE = "idle_limit"
# And when a person deletes the whole run (slice 5b, D71).
WHEN_RUN_DELETED = "run_deleted"
# Every `when` a deletion record may hold.
WHENS = frozenset({WHEN_END, WHEN_FAILED, WHEN_AFTER_JOB, WHEN_IDLE, WHEN_RUN_DELETED})
# What is about to be unlinked, written before and removed once the deletion is recorded.
# Apply keeps it in its output folder, the local server beside `raw/`.
PENDING_NAME = "raw_deletion_pending.json"
PENDING_SCHEMA = 1
# A whole number of minutes, from one minute to one week. A value off this range is a
# mistake in the file, not a choice.
IDLE_LIMIT_MIN = 1
IDLE_LIMIT_MAX = 7 * 24 * 60


class RawRetention(StrEnum):
    KEEP = "keep"
    DELETE = "delete"


def load_retention(config: LoadedConfig) -> RawRetention:
    """The retention the config names. Refused with CONFIG_VALUE_INVALID otherwise."""
    choices = tuple(item.value for item in RawRetention)
    return _load(
        config,
        RETENTION_FILE,
        lambda data: RawRetention(_Reader(data).text("raw_file.retention", choices=choices)),
    )


def load_idle_limit(config: LoadedConfig) -> int:
    """`raw_file.idle_limit_minutes`. Refused with CONFIG_VALUE_INVALID otherwise."""

    def read(data: Mapping[str, Any]) -> int:
        minutes = _Reader(data).integer("raw_file.idle_limit_minutes", minimum=IDLE_LIMIT_MIN)
        if minutes > IDLE_LIMIT_MAX:
            raise _Refused
        return minutes

    return _load(config, RETENTION_FILE, read)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def pending_note(
    job: str | None, when: str, files: list[tuple[str, int]], folder: int | None
) -> dict[str, object]:
    """The note of a deletion that is about to begin: hashes, sizes, a time, fixed words,
    and the inode number of the folder the files are in. Only that folder can say later
    that they are gone. An empty one that a disk left behind cannot (fix round 5)."""
    return {
        "schema": PENDING_SCHEMA,
        "job": job,
        "when": when,
        "begun_at": _now(),
        "folder": folder,
        "files": [{"sha256": sha, "size_bytes": size} for sha, size in files],
    }


def _drop_note(ctx: RunContext) -> None:
    """Nothing waits for a record any more. A note that cannot be removed does no harm:
    the manifest leaves it out, and the local server sees that it is settled."""
    with contextlib.suppress(OSError, EngineError):
        ctx.storage.delete(PENDING_NAME)


def _not_deleted(ctx: RunContext, reason: str) -> None:
    """The note goes even when the event cannot be written. Nothing was deleted, so it
    must not have the local server record a deletion later."""
    try:
        ctx.lineage.emit(
            step=STEP_NAME,
            operation=OP_NOT_DELETED,
            parameters={"reason": reason, "retention": ctx.raw_retention},
        )
        ctx.raw_disposed = True
    finally:
        if ctx.raw_open is not None:  # only then can this run have written one
            _drop_note(ctx)


def dispose(ctx: RunContext, when: str) -> None:
    """Keep or delete the raw input, once per run, and record which in lineage.

    `raw_disposed` is set only once the outcome is in lineage (fix round 1 of slice 0b-1).
    A delete cut short, by Ctrl-C or a failure of the disk, leaves it unset, so the
    disposal after the failure tries again: to delete, or only to record what this run
    has deleted already. A SIGTERM waits until this has finished.
    """
    if ctx.raw_disposed:
        return
    with held():
        try:
            _dispose(ctx, when)
        finally:
            if ctx.raw_open is not None and (ctx.raw_disposed or when == WHEN_FAILED):
                ctx.raw_open.close()


def _dispose(ctx: RunContext, when: str) -> None:
    if ctx.raw_retention != RawRetention.DELETE:
        _not_deleted(ctx, "local_run")
        log_event(LogEvent.RAW_FILE_KEPT, level=logging.INFO)
        return
    raw = ctx.raw
    if raw is None or "/" in raw.key:
        _not_deleted(ctx, "not_found")
        raise EngineError(ErrorCode.RAW_FILE_MISSING)
    storage = raw.storage
    if ctx.raw_deletion is not None:
        if _ended(ctx, ctx.raw_deletion):
            return
        ctx.raw_deletion = None  # its name is still taken: it is all still to do
    # The upload's own name, links not followed (fix round 1, S1). A link or another
    # file put in its place is not the upload, and nothing behind it is touched.
    current = storage.identity(raw.key)
    if current is None:
        reason, code = {
            True: ("not_found", ErrorCode.RAW_FILE_MISSING),
            False: ("changed_since_read", ErrorCode.RAW_FILE_CHANGED),
            None: ("delete_failed", ErrorCode.RAW_DELETE_FAILED),
        }[storage.absent(raw.key)]
        _not_deleted(ctx, reason)
        raise EngineError(code)
    if raw.identity is None or current[:2] != raw.identity[:2]:
        _not_deleted(ctx, "changed_since_read")
        raise EngineError(ErrorCode.RAW_FILE_CHANGED)
    if current[2] > 1:
        # Another name holds the same contents: deleting this one would not remove them.
        _not_deleted(ctx, "other_links")
        raise EngineError(ErrorCode.RAW_FILE_HAS_LINKS)
    # The hash is read from one open file that is that identity, never by name again, and
    # the name is checked once more right before the unlink (fix round 2, R2). A file
    # renamed over the input meanwhile is not the upload, and it stays.
    opened = storage.sha256_open(raw.key, raw.identity)
    if opened is not None:
        ctx.raw_open = opened.file
    if opened is None or raw.sha256 is None or opened.sha256 != raw.sha256:
        _not_deleted(ctx, "changed_since_read")
        raise EngineError(ErrorCode.RAW_FILE_CHANGED)
    size = opened.size
    folder = None if storage.root_id is None else storage.root_id[1]
    facts = pending_note(Phase.APPLY.value, when, [(raw.sha256, size)], folder)
    note = json.dumps(facts, sort_keys=True)
    noted = False
    with contextlib.suppress(OSError, EngineError):
        ctx.storage.write_bytes(PENDING_NAME, (note + "\n").encode("utf-8"), overwrite=True)
        noted = True
    if not noted:
        with contextlib.suppress(OSError, EngineError):  # it may be the same full disk
            _not_deleted(ctx, "delete_failed")
        raise EngineError(ErrorCode.RAW_DELETE_FAILED)
    again = storage.identity(raw.key)
    if again is None or again[:2] != raw.identity[:2]:
        _not_deleted(ctx, "changed_since_read")
        raise EngineError(ErrorCode.RAW_FILE_CHANGED)
    if again[2] > 1:
        _not_deleted(ctx, "other_links")
        raise EngineError(ErrorCode.RAW_FILE_HAS_LINKS)
    if storage.absent(raw.key) is not False:  # nor could it say afterwards (C5)
        _not_deleted(ctx, "delete_failed")
        raise EngineError(ErrorCode.RAW_DELETE_FAILED)
    ctx.raw_deletion = {
        "sha256": raw.sha256,
        "size_bytes": size,
        "verified_absent": False,
        "when": when,
        "retention": ctx.raw_retention,
        "deleted_at": None,
    }
    ctx.raw_unlinked = False
    with contextlib.suppress(OSError):  # whatever it says, the file tells what happened
        storage.unlink_exact(raw.key)
        ctx.raw_unlinked = True
    if not _ended(ctx, ctx.raw_deletion):
        if ctx.raw_unlinked:
            _not_deleted(ctx, "still_present")
        # Else it was refused: the note stays with the file, and a later try begins again.
        raise EngineError(ErrorCode.RAW_DELETE_FAILED)


def _ended(ctx: RunContext, deletion: dict[str, int | bool | str | None]) -> bool:
    """After a try to unlink the file: record what became of it. False when its name is
    still taken. A deletion seen once stays seen, whatever is put at the name later."""
    if not deletion["verified_absent"]:
        assert ctx.raw is not None and ctx.raw_open is not None
        fate = ctx.raw.storage.fate(ctx.raw.key, ctx.raw_open, unlinked=ctx.raw_unlinked)
        if fate is Fate.THERE:
            return False
        if fate is Fate.MOVED:
            _not_deleted(ctx, REASON_MOVED)
        if fate is not Fate.GONE:  # not known: nothing is said, and the note stays
            raise EngineError(ErrorCode.RAW_DELETE_FAILED)
        deletion.update(verified_absent=True, deleted_at=_now())
    _record_deleted(ctx, deletion)
    return True


def _record_deleted(ctx: RunContext, deletion: dict[str, int | bool | str | None]) -> None:
    """The file is gone. Its event, once, then the note goes. A try after one that failed
    keeps the time and the `when` of the deletion itself."""
    seq = ctx.lineage.next_seq
    try:
        ctx.lineage.emit(step=STEP_NAME, operation=OP_DELETED, parameters=deletion)
    finally:  # a Ctrl-C right after the event must not have it written again
        ctx.raw_disposed = ctx.lineage.next_seq > seq
    log_event(LogEvent.RAW_FILE_DELETED, level=logging.INFO, size_bytes=deletion["size_bytes"])
    _drop_note(ctx)


def _what_failed(ctx: RunContext) -> LogEvent:
    """Gone and not recorded, not known, or still there."""
    if ctx.raw is None or ctx.raw_deletion is None:
        return LogEvent.RAW_FILE_KEPT
    if ctx.raw_deletion["verified_absent"]:
        return LogEvent.LINEAGE_WRITE_FAILED
    if ctx.raw_disposed:  # recorded as not deleted
        return LogEvent.RAW_FILE_KEPT
    there = ctx.raw.storage.absent(ctx.raw.key) is False
    return LogEvent.RAW_FILE_KEPT if there else LogEvent.RAW_FOLDER_UNREADABLE


def dispose_after_failure(ctx: RunContext) -> None:
    """Apply failed or was cancelled. With `delete` the input goes all the same.

    Never raises: the run's own failure is what the caller reports. A deletion that
    fails here is in lineage as `raw_file_not_deleted` and in the log by its code. A file
    that went and could not be recorded is not said to be kept: its note is still there.
    """
    if ctx.phase is not Phase.APPLY or ctx.raw_retention != RawRetention.DELETE:
        return
    try:
        dispose(ctx, WHEN_FAILED)
    except EngineError as error:
        log_event(_what_failed(ctx), level=logging.ERROR, code=error.code.value)
    except BaseException as error:  # never its text, only its class name
        log_event(
            _what_failed(ctx),
            level=logging.ERROR,
            code=ErrorCode.RAW_DELETE_FAILED.value,
            exc_type=exc_type_name(type(error)),
        )


class RawFileStep:
    """After `score`: the raw file is no longer read. Keep it or delete it."""

    name = STEP_NAME
    phase = Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        dispose(ctx, WHEN_END)
        return ctx
