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

The setting comes from `--raw-retention` or, without the flag, from
`config/retention/raw_file.yaml`. Only Apply takes it.
"""

import logging
from datetime import UTC, datetime
from enum import StrEnum

from prepgate_engine.config import LoadedConfig
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode, exc_type_name
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.settings import _load, _Reader

RETENTION_FILE = "retention/raw_file.yaml"
STEP_NAME = "raw_file"
OP_DELETED = "raw_file_deleted"
OP_NOT_DELETED = "raw_file_not_deleted"
WHEN_END = "end_of_apply"
WHEN_FAILED = "after_failure"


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


def _not_deleted(ctx: RunContext, reason: str) -> None:
    ctx.lineage.emit(
        step=STEP_NAME,
        operation=OP_NOT_DELETED,
        parameters={"reason": reason, "retention": ctx.raw_retention},
    )


def dispose(ctx: RunContext, when: str) -> None:
    """Keep or delete the raw input, once per run, and record which in lineage."""
    if ctx.raw_disposed:
        return
    ctx.raw_disposed = True
    if ctx.raw_retention != RawRetention.DELETE:
        _not_deleted(ctx, "local_run")
        log_event(LogEvent.RAW_FILE_KEPT, level=logging.INFO)
        return
    raw = ctx.raw
    if raw is None or "/" in raw.key:
        _not_deleted(ctx, "not_found")
        raise EngineError(ErrorCode.RAW_FILE_MISSING)
    storage = raw.storage
    # The upload's own name, links not followed (fix round 1, S1). A link or another
    # file put in its place is not the upload, and nothing behind it is touched.
    current = storage.identity(raw.key)
    if current is None:
        there = storage.lexists(raw.key)
        _not_deleted(ctx, "changed_since_read" if there else "not_found")
        raise EngineError(ErrorCode.RAW_FILE_CHANGED if there else ErrorCode.RAW_FILE_MISSING)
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
    if opened is None or raw.sha256 is None or opened[0] != raw.sha256:
        _not_deleted(ctx, "changed_since_read")
        raise EngineError(ErrorCode.RAW_FILE_CHANGED)
    size = opened[1]
    again = storage.identity(raw.key)
    if again is None or again[:2] != raw.identity[:2]:
        _not_deleted(ctx, "changed_since_read")
        raise EngineError(ErrorCode.RAW_FILE_CHANGED)
    if again[2] > 1:
        _not_deleted(ctx, "other_links")
        raise EngineError(ErrorCode.RAW_FILE_HAS_LINKS)
    storage.unlink_exact(raw.key)
    if storage.lexists(raw.key):
        _not_deleted(ctx, "still_present")
        raise EngineError(ErrorCode.RAW_DELETE_FAILED)
    deleted_at = datetime.now(UTC).isoformat(timespec="seconds")
    ctx.lineage.emit(
        step=STEP_NAME,
        operation=OP_DELETED,
        parameters={
            "sha256": raw.sha256,
            "size_bytes": size,
            "verified_absent": True,
            "when": when,
            "retention": ctx.raw_retention,
            "deleted_at": deleted_at,
        },
    )
    log_event(LogEvent.RAW_FILE_DELETED, level=logging.INFO, size_bytes=size)


def dispose_after_failure(ctx: RunContext) -> None:
    """Apply failed or was cancelled. With `delete` the input goes all the same.

    Never raises: the run's own failure is what the caller reports. A deletion that
    fails here is in lineage as `raw_file_not_deleted` and in the log by its code.
    """
    if ctx.phase is not Phase.APPLY or ctx.raw_retention != RawRetention.DELETE:
        return
    try:
        dispose(ctx, WHEN_FAILED)
    except EngineError as error:
        log_event(LogEvent.RAW_FILE_KEPT, level=logging.ERROR, code=error.code.value)
    except BaseException as error:  # never its text, only its class name
        log_event(
            LogEvent.RAW_FILE_KEPT,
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
