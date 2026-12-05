# SPDX-License-Identifier: Apache-2.0
"""Test driver for the outer guard. Not a test file.

Runs the real process entry point with the real ingest step and then one rogue step,
the way the console script does. So the sentinel cells are in memory when it fails.
Usage: python rogue_cli.py <case> <cli arguments...>
Every rogue raises with all the canary sentinels in its message.
"""

import atexit
import sys
import threading
import time

from canary.sentinels import SENTINELS
from prepgate_engine import cli
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.ingest.step import IngestStep
from prepgate_engine.pipeline import Pipeline

TEXT = " | ".join(SENTINELS.values())
KEPT_ALIVE: list[object] = []


class Hostile(BaseException):
    pass


class RaisesInDel:
    def __del__(self) -> None:
        raise ValueError(TEXT)


def boom() -> None:
    raise ValueError(TEXT)


def slow_boom() -> None:
    time.sleep(0.2)
    raise ValueError(TEXT)


class Rogue:
    name = "check"
    phase = Phase.INSPECT

    def __init__(self, case: str) -> None:
        self.case = case

    def run(self, ctx: RunContext) -> RunContext:
        case = self.case
        if case == "system_exit":
            raise SystemExit(TEXT)
        if case == "base_exception":
            raise Hostile(TEXT)
        if case == "interrupt_while_handling":
            try:
                raise ValueError(TEXT)
            except ValueError:
                raise KeyboardInterrupt  # noqa: B904
        if case == "del":
            RaisesInDel()
        if case == "del_at_exit":
            KEPT_ALIVE.append(RaisesInDel())
        if case == "atexit":
            atexit.register(boom)
        if case == "thread":
            thread = threading.Thread(target=boom)
            thread.start()
            thread.join()
        if case == "thread_not_joined":
            threading.Thread(target=slow_boom).start()
        if case == "thread_never_ends":
            threading.Thread(target=threading.Event().wait).start()
        return ctx


if __name__ == "__main__":
    chosen = sys.argv[1]
    if chosen == "uncaught_at_top_level":
        from prepgate_engine import guard

        guard.install()
        raise ValueError(TEXT)
    cli.entry(sys.argv[2:], pipeline=Pipeline([IngestStep(), Rogue(chosen)]))
