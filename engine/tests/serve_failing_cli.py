# SPDX-License-Identifier: Apache-2.0
"""The real CLI with one extra Apply step that fails after the mask step. Not a test file.

A server test runs this as its job command, so an Apply started through the HTTP API
fails mid-way, with the raw cells in memory, the way a crash in a real step would.
Inspect runs the default pipeline untouched. The failure's text holds every canary
sentinel, so a test can prove none of it reaches the server.
Usage: python serve_failing_cli.py <cli arguments...>
"""

import sys

from canary.sentinels import SENTINELS
from prepgate_engine import cli
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.steps import default_pipeline

TEXT = " | ".join(SENTINELS.values())


class FailsAfterMask:
    name = "fails_after_mask"
    phase = Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        raise ValueError(TEXT)


if __name__ == "__main__":
    pipeline = default_pipeline()
    pipeline.insert_after("mask", FailsAfterMask())
    cli.entry(sys.argv[1:], pipeline=pipeline)
