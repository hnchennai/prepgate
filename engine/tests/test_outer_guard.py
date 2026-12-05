# SPDX-License-Identifier: Apache-2.0
"""F1: nothing that goes wrong in the process prints an exception's text.

Each case runs in a child process, so the interpreter's own last-resort printing
(uncaught errors, threads, `__del__`, atexit, argparse) is part of what is checked.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from canary.sentinels import CANARY_FIXTURE, assert_no_sentinels
from helpers import REPO_CONFIG
from prepgate_engine import cli
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.pipeline import Pipeline

TESTS = Path(__file__).parent
# Slice 2a-i: the runs below read the canary tape for real, so they need the engine's
# real config folder and, for Inspect, an as-of date.
FIXTURE_CONFIG = REPO_CONFIG
CONSOLE_SCRIPT = Path(sys.executable).parent / "prepgate-engine"


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    (tmp_path / "in").mkdir()
    shutil.copy(CANARY_FIXTURE, tmp_path / "in" / "tape.csv")
    return tmp_path


def run_args(workdir: Path, phase: str = "inspect") -> list[str]:
    return [
        "run",
        *("--input", str(workdir / "in" / "tape.csv")),
        *("--out", str(workdir / "out")),
        *("--config", str(FIXTURE_CONFIG)),
        *("--phase", phase),
        *("--workspace", "ws-guard"),
        *(("--as-of", "2026-10-31") if phase == "inspect" else ()),
    ]


def rogue(case: str, workdir: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PYTHONPATH=str(TESTS))
    return subprocess.run(
        [sys.executable, str(TESTS / "rogue_cli.py"), case, *run_args(workdir)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def lineage_operations(workdir: Path) -> list[str]:
    text = (workdir / "out" / "lineage.jsonl").read_text()
    return [json.loads(line)["operation"] for line in text.splitlines()]


def assert_safe(done: subprocess.CompletedProcess[str], workdir: Path) -> None:
    assert "Traceback" not in done.stderr + done.stdout
    assert_no_sentinels([done.stdout, done.stderr, workdir / "out"])


@pytest.mark.parametrize(
    ("case", "exit_code", "exc_type"),
    [
        ("system_exit", 1, "SystemExit"),
        ("base_exception", 1, "Hostile"),
        ("interrupt_while_handling", 130, "KeyboardInterrupt"),
    ],
)
def test_base_exception_from_a_step_is_guarded(
    workdir: Path, case: str, exit_code: int, exc_type: str
) -> None:
    done = rogue(case, workdir)
    assert done.returncode == exit_code
    assert_safe(done, workdir)
    assert done.stdout == ""
    assert f"at step check ({exc_type})" in done.stderr.splitlines()[-1]
    assert lineage_operations(workdir)[-1] == "step_failed"
    assert not (workdir / "out" / "manifest.json").exists()


@pytest.mark.parametrize(
    ("case", "event"),
    [
        ("del", "unraisable_error"),
        ("atexit", "unraisable_error"),
        ("thread", "thread_error"),
        ("thread_not_joined", "thread_error"),
    ],
)
def test_failure_outside_the_step_call_is_guarded_and_fails_the_run(
    workdir: Path, case: str, event: str
) -> None:
    done = rogue(case, workdir)
    assert done.returncode == 1
    assert_safe(done, workdir)
    logged = [json.loads(line) for line in done.stderr.splitlines() if line.startswith("{")]
    noted = [entry for entry in logged if entry["event"] == event]
    assert [entry["exc_type"] for entry in noted] == ["ValueError"]
    assert "[BACKGROUND_FAILURE]" in done.stderr.splitlines()[-1]


def test_object_that_would_raise_in_del_at_shutdown_never_gets_to_print(workdir: Path) -> None:
    done = rogue("del_at_exit", workdir)
    assert_safe(done, workdir)
    assert done.returncode == 0, "nothing failed, the process ends before late finalisers run"


def test_uncaught_exception_outside_main_prints_its_class_only(workdir: Path) -> None:
    done = rogue("uncaught_at_top_level", workdir)
    assert done.returncode == 1
    assert "Traceback" not in done.stderr
    assert_no_sentinels([done.stdout, done.stderr])
    assert not (workdir / "out").exists()
    assert "[UNEXPECTED_ERROR] (ValueError)" in done.stderr


@pytest.mark.parametrize(
    "arguments",
    [
        ["run", "--phase", "ZZZPZ9999Z"],
        ["run", "--bogus-9000000001", "x"],
        ["ZZZPZ9999Z"],
        ["verify-lineage"],
        ["verify-lineage", "a.jsonl", "canary.sentinel@example.invalid"],
        [],
    ],
    ids=["bad_choice", "unknown_option", "unknown_command", "missing", "extra", "nothing"],
)
def test_usage_errors_never_echo_the_argument(arguments: list[str]) -> None:
    done = subprocess.run(
        [str(CONSOLE_SCRIPT), *arguments], capture_output=True, text=True, check=False
    )
    assert done.returncode == 2
    assert done.stdout == ""
    assert "[USAGE]" in done.stderr and "usage: prepgate-engine" in done.stderr
    assert_no_sentinels([done.stderr])
    for argument in arguments:
        if argument not in ("run", "verify-lineage", "--phase", "x", "a.jsonl"):
            assert argument not in done.stderr


def test_help_and_version_still_work() -> None:
    for flag in ("--help", "--version"):
        done = subprocess.run(
            [str(CONSOLE_SCRIPT), flag], capture_output=True, text=True, check=False
        )
        assert done.returncode == 0 and done.stdout and done.stderr == ""


# --- The same guard when main() is called in-process, as the tests and slice 2b do ---


class RaisesSystemExit:
    name = "check"
    phase = Phase.INSPECT

    def run(self, ctx: RunContext) -> RunContext:
        raise SystemExit("ZZZPZ9999Z")


def test_main_returns_a_code_and_never_raises(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(run_args(workdir), pipeline=Pipeline([RaisesSystemExit()])) == 1
    assert cli.main(["run", "--phase", "ZZZPZ9999Z"]) == 2
    captured = capfd.readouterr()
    assert_no_sentinels([captured.out, captured.err, workdir / "out"])


def test_main_puts_the_process_hooks_back(workdir: Path) -> None:
    import threading

    before = (sys.excepthook, threading.excepthook, sys.unraisablehook)
    cli.main(run_args(workdir))
    assert (sys.excepthook, threading.excepthook, sys.unraisablehook) == before


# --- Fix round 2 ---


def test_thread_that_never_ends_cannot_hang_the_process(workdir: Path) -> None:
    import time

    from prepgate_engine.guard import THREAD_JOIN_SECONDS

    assert 0 < THREAD_JOIN_SECONDS <= 5
    env = dict(os.environ, PYTHONPATH=str(TESTS))
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, str(TESTS / "rogue_cli.py"), "thread_never_ends", *run_args(workdir)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=THREAD_JOIN_SECONDS + 15,
    )
    assert time.monotonic() - started < THREAD_JOIN_SECONDS + 5
    assert done.returncode == 1
    assert "[THREADS_STILL_RUNNING]" in done.stderr.splitlines()[-1]
    assert_safe(done, workdir)


def run_with_broken_stdout(command: list[str]) -> subprocess.CompletedProcess[str]:
    """Run with stdout wired to a pipe nobody reads. Every flush of it fails."""
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        return subprocess.run(
            command, stdout=write_end, stderr=subprocess.PIPE, text=True, check=False
        )
    finally:
        os.close(write_end)


def test_result_lost_to_a_broken_pipe_is_not_a_success(workdir: Path) -> None:
    done = run_with_broken_stdout([str(CONSOLE_SCRIPT), *run_args(workdir)])
    assert done.returncode == 1
    assert "[OUTPUT_LOST]" in done.stderr.splitlines()[-1]
    assert "Traceback" not in done.stderr and "BrokenPipe" not in done.stderr.splitlines()[-1]


def test_result_lost_to_a_closed_stdout_is_not_a_success(workdir: Path) -> None:
    done = subprocess.run(
        ["sh", "-c", 'exec "$@" >&-', "sh", str(CONSOLE_SCRIPT), *run_args(workdir)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1
    assert "[OUTPUT_LOST]" in done.stderr.splitlines()[-1]
    assert "Traceback" not in done.stderr


def test_verify_lineage_verdict_lost_to_a_broken_pipe_is_not_a_success(workdir: Path) -> None:
    assert cli.main(run_args(workdir)) == 0
    lineage = str(workdir / "out" / "lineage.jsonl")
    done = run_with_broken_stdout([str(CONSOLE_SCRIPT), "verify-lineage", lineage])
    assert done.returncode == 1
    assert "[OUTPUT_LOST]" in done.stderr


UNFLUSHED_WRITE = "import sys; from prepgate_engine import guard; sys.stdout.write('x'); "


def test_final_flush_failure_alone_turns_a_success_into_exit_1() -> None:
    """Something wrote to stdout without flushing. Only the last flush can notice."""
    code = UNFLUSHED_WRITE + "guard.exit_process(0)"
    done = run_with_broken_stdout([sys.executable, "-c", code])
    assert done.returncode == 1
    assert "[OUTPUT_LOST]" in done.stderr


def test_final_flush_failure_keeps_an_earlier_exit_code() -> None:
    code = UNFLUSHED_WRITE + "guard.exit_process(130)"
    assert run_with_broken_stdout([sys.executable, "-c", code]).returncode == 130
