# SPDX-License-Identifier: Apache-2.0
"""The real CLI whose raw file deletion is cut at one place. Not a test file.

The server runs this as its job command, with the CLI arguments after it (slice 5b, fix
round 4). Only Apply is changed. DISK_WHEN says which deletion it is:

- end: Apply's own `raw_file` step.
- failure: a step after `mask` fails, so it is the disposal after the failure.
- cancel: a step after `mask` touches DISK_MARK and waits for the test's cancel.

DISK_CUT says what happens to it:

- once: the deletion's lineage event fails with ENOSPC, the first time only.
- always: that event fails, and so does every event after it.
- partial: a real write of that event stops half-way, as on a disk that fills up.
- note: the note cannot be written, and no lineage event after that.
- killed: SIGKILL right after the unlink.
- killed_before: SIGKILL right before the unlink (fix round 5).
- killed_in_note: SIGKILL inside the write of the note, before its rename.
- killed_recorded: SIGKILL right after the deletion's lineage event.

Synthetic data only.
"""

import errno
import os
import resource
import signal
import sys
import time
from pathlib import Path

from prepgate_engine import cli
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.lineage import LineageWriter
from prepgate_engine.steps import default_pipeline
from prepgate_engine.storage import LocalFolderStorage

NOTE = "raw_deletion_pending.json"


def die() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


def full(*_: object, **__: object) -> None:
    raise OSError(errno.ENOSPC, "")


def install(cut: str, writer: type = LineageWriter, storage: type = LocalFolderStorage) -> None:
    emit, unlink, write = writer.emit, storage.unlink_exact, storage.write_bytes
    hit: list[bool] = []

    def cut_emit(self, **event):
        mine = event["operation"] == "raw_file_deleted"
        if mine and cut == "partial" and not hit:
            hit.append(True)
            limits = resource.getrlimit(resource.RLIMIT_FSIZE)
            size = self.path.stat().st_size + 100
            resource.setrlimit(resource.RLIMIT_FSIZE, (size, limits[1]))
            try:
                return emit(self, **event)
            finally:
                resource.setrlimit(resource.RLIMIT_FSIZE, limits)
        if (mine and cut in ("once", "always") and not hit) or (hit and cut in ("always", "note")):
            hit.append(True)
            full()
        done = emit(self, **event)
        if mine and cut == "killed_recorded":
            die()
        return done

    def cut_unlink(self, key):
        if cut == "killed_before":
            die()
        unlink(self, key)
        if cut == "killed":
            die()

    def cut_write(self, key, data, **options):
        if key == NOTE and cut == "note":
            hit.append(True)
            full()
        if key == NOTE and cut == "killed_in_note":
            os.replace = lambda *_: die()
        return write(self, key, data, **options)

    writer.emit, storage.unlink_exact, storage.write_bytes = cut_emit, cut_unlink, cut_write


class Fails:
    name, phase = "fails_after_mask", Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        raise RuntimeError("a step failed")


class Waits:
    name, phase = "waits_after_mask", Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        Path(os.environ["DISK_MARK"]).touch()
        time.sleep(60)
        return ctx


if __name__ == "__main__":
    pipeline = default_pipeline()
    if sys.argv[sys.argv.index("--phase") + 1] == "apply":
        install(os.environ["DISK_CUT"])
        when = os.environ["DISK_WHEN"]
        if when != "end":
            pipeline.insert_after("mask", Fails() if when == "failure" else Waits())
    cli.entry(sys.argv[1:], pipeline=pipeline)
