# SPDX-License-Identifier: Apache-2.0
"""The real CLI with one slow place, so a server test can cancel right there. Not a test file.

The server runs this as its job command, with the CLI arguments after it. CANCEL_POINT
names the place and CANCEL_MARK a file that is touched when the child gets there. The
child then waits three seconds, long enough for the test to send its cancel.

- raw_step: Apply's `raw_file` step, while it hashes the raw file before the delete.
- after_failure: a step after `mask` fails, then the disposal after the failure hashes.
- manifest: Apply's manifest, after every step has finished.
- inspect_step: a step of Inspect, after ingest.

Synthetic data only. Fix round 1 of slice 0b-1.
"""

import os
import sys
import time
from pathlib import Path

from prepgate_engine import cli
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.steps import default_pipeline
from prepgate_engine.storage import LocalFolderStorage

POINT = os.environ["CANCEL_POINT"]
MARK = Path(os.environ["CANCEL_MARK"])
APPLY = sys.argv[sys.argv.index("--phase") + 1] == "apply"


def reach() -> None:
    MARK.touch()
    time.sleep(3.0)


class Fails:
    name, phase = "fails_after_mask", Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        raise RuntimeError("a step failed")


class Waits:
    name, phase = "waits_in_inspect", Phase.INSPECT

    def run(self, ctx: RunContext) -> RunContext:
        reach()
        return ctx


def slow_hash(original):
    def hashed(self, key, identity):
        reach()
        return original(self, key, identity)

    return hashed


def slow_manifest(original):
    def written(*args, **kwargs):
        reach()
        return original(*args, **kwargs)

    return written


pipeline = default_pipeline()
if POINT == "inspect_step":
    pipeline.insert_after("ingest", Waits())
elif APPLY and POINT in ("raw_step", "after_failure"):
    LocalFolderStorage.sha256_open = slow_hash(LocalFolderStorage.sha256_open)
    if POINT == "after_failure":
        pipeline.insert_after("mask", Fails())
elif APPLY and POINT == "manifest":
    cli.write_manifest = slow_manifest(cli.write_manifest)
cli.entry(sys.argv[1:], pipeline=pipeline)
