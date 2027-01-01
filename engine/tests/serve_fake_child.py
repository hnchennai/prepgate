# SPDX-License-Identifier: Apache-2.0
"""A stand-in for the CLI that a server test runs as its job. Not a test file.

The server appends the CLI arguments (`run --input ... --phase ...`). This script ignores
them, except in `record`. What it does is chosen by FAKE_CHILD_MODE. It writes its marks
into the folder named by FAKE_CHILD_DIR.

Modes:
- record: save the arguments to argv.json, say a step started, exit 0.
- sleep: mark `ready`, say a step started, then wait to be stopped. SIGTERM ends it the
  way it ends the CLI: the failure line for INTERRUPTED, exit 130.
- slow_ready: wait one second first, then as `sleep`. A SIGTERM sent before the step
  started kills it before `ready` is marked.
- slow_cancel: as `sleep`, but SIGTERM takes two seconds, as the CLI's disposal of the
  raw file can, and marks `disposed` before it exits.
- never_ready: never says a step started. Waits to be stopped.
- crash_after_unlink: say a step started, delete the file given as --input, then kill
  itself with SIGKILL before it can record that.
- noisy_fail: print every canary sentinel to stdout and stderr, then the CLI's failure
  line for RAW_FILE_CHANGED with the sentinels after it, and exit 1.
- bad_code: a failure line with a code the engine does not have, exit 1.
- crash: kill itself with SIGKILL, the way a native crash ends a process.
- steps (slice 2b-1): say ingest started, that it loaded 7 rows, and that detect_pii
  started, mark `ready`, then wait to be stopped as `sleep` does.
- odd_steps (slice 2b-1): say ingest started, then a step name the engine does not have
  and row counts that are not counts, mark `ready`, then wait as `sleep` does.
- brief (slice 2b-1): say a step started, wait 1.5 seconds, mark `ended`, exit 0.

With FAKE_CHILD_LINGER set, stderr lingers inside its first `step_started` write
(`serve_lingering_stderr`), so a cancel held until then lands inside that write.
"""

import json
import os
import signal
import sys
import time
from pathlib import Path

from canary.sentinels import SENTINELS

STEP_STARTED = json.dumps({"event": "step_started", "level": "INFO", "step": "ingest"})


def say_step_started() -> None:
    sys.stderr.write(STEP_STARTED + "\n")
    sys.stderr.flush()


def say(event: dict) -> None:
    sys.stderr.write(json.dumps(event) + "\n")
    sys.stderr.flush()


INTERRUPTED_LINE = b"\nprepgate-engine: failed [INTERRUPTED]: The run was interrupted.\n"


def interrupted(slow: bool, marks: Path):
    def handle(signum: int, frame: object) -> None:
        if slow:
            time.sleep(2.0)
            (marks / "disposed").touch()
        # Straight to fd 2, never through sys.stderr. The signal can land while the
        # main code is inside a write to sys.stderr, its buffered writer's lock held:
        # writing there again raises "reentrant call" and the child exits 1, so the
        # server saw a failure where there was a cancel. The newline ends any line the
        # interrupted write left unfinished.
        os.write(2, INTERRUPTED_LINE)
        os._exit(130)

    return handle


def main() -> int:
    mode = os.environ["FAKE_CHILD_MODE"]
    marks = Path(os.environ["FAKE_CHILD_DIR"])
    if os.environ.get("FAKE_CHILD_LINGER"):
        import serve_lingering_stderr

        serve_lingering_stderr.install()
    if mode == "record":
        (marks / "argv.json").write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
        say_step_started()
        return 0
    if mode in ("sleep", "slow_ready", "slow_cancel"):
        if mode == "slow_ready":
            time.sleep(1.0)
        signal.signal(signal.SIGTERM, interrupted(mode == "slow_cancel", marks))
        (marks / "ready").touch()
        say_step_started()
        time.sleep(60)
        return 0
    if mode in ("steps", "odd_steps"):
        signal.signal(signal.SIGTERM, interrupted(False, marks))
        say_step_started()
        if mode == "steps":
            say({"event": "file_loaded", "level": "INFO", "rows": 7, "columns": 3})
            say({"event": "step_started", "level": "INFO", "step": "detect_pii"})
        else:
            say({"event": "step_started", "level": "INFO", "step": "zebediah_quixote"})
            for rows in (-1, True, "7", 7.5):
                say({"event": "file_loaded", "level": "INFO", "rows": rows})
        (marks / "ready").touch()
        time.sleep(60)
        return 0
    if mode == "brief":
        say_step_started()
        time.sleep(1.5)
        (marks / "ended").touch()
        return 0
    if mode == "noisy_fail":
        text = " | ".join(SENTINELS.values())
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
        say_step_started()
        sys.stderr.write(json.dumps({"event": "step_failed", "detail": text}) + "\n")
        sys.stderr.write(f"prepgate-engine: failed [RAW_FILE_CHANGED]: {text}\n")
        sys.stderr.flush()
        return 1
    if mode == "bad_code":
        sys.stderr.write("prepgate-engine: failed [NOT_AN_ENGINE_CODE]: nothing\n")
        return 1
    if mode == "crash":
        os.kill(os.getpid(), signal.SIGKILL)
    if mode == "never_ready":
        time.sleep(60)
        return 0
    if mode == "crash_after_unlink":
        say_step_started()
        Path(sys.argv[sys.argv.index("--input") + 1]).unlink()
        os.kill(os.getpid(), signal.SIGKILL)
    return 2


if __name__ == "__main__":
    sys.exit(main())
