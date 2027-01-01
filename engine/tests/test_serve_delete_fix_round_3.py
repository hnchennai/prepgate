# SPDX-License-Identifier: Apache-2.0
"""Slice 5b, fix round 3, the engine's items. Synthetic data only.

1. A stop signal is never lost, and never waits for a connection that went away (item 1).
2. A job this server saw end keeps its result when only the last job.json failed (item 2).
3. A run deleted between the sweep's look and its lock (item 5).
"""

import contextlib
import errno
import http.client
import json
import signal
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from helpers import REPO_CONFIG
from prepgate_engine import serve
from serve_helpers import WEB_ORIGIN, Client, child_env, in_process, new_run, run_folder
from test_serve_delete import CANARY_FIXTURE, RAW_SHA, a_run, tree, wait_until
from test_serve_delete_fix_round_1 import deletions
from test_serve_delete_fix_round_2 import FAKE, SIGNALS, home, job_of, marks, raw_names

__all__ = ["home", "marks"]  # fixtures

# --- 1. The stop signal ---

LOST = """
import os, signal, sys, weakref
from pathlib import Path
from prepgate_engine import serve
home, config, origin = sys.argv[1:4]
sys.unraisablehook = lambda lost: None
handle = serve.LocalServer.process_request
class Thing:
    pass
def stop(_):
    os.kill(os.getpid(), signal.SIGTERM)
    for _ in range(1000):
        pass
def process_request(self, request, client_address):
    thing = Thing()
    watched = weakref.ref(thing, stop)
    del thing
    handle(self, request, client_address)
serve.LocalServer.process_request = process_request
code = serve.serve(home, Path(config), 0, origin, lambda port: print(port, flush=True))
print("stopped", code, flush=True)
"""


def test_a_stop_whose_exception_python_drops_still_stops_the_server(home: Path) -> None:
    """Python drops what a cleanup callback raises. The signal lands inside one here, on
    each request, so each stop is lost when it is only an exception."""
    server = subprocess.Popen(
        [sys.executable, "-c", LOST, str(home), str(REPO_CONFIG), WEB_ORIGIN],
        stdout=subprocess.PIPE,
        text=True,
        env=child_env(),
    )
    try:
        assert server.stdout is not None
        client = Client(int(server.stdout.readline()))
        # The stop lands in this request, and a server that stops does not wait for an
        # answer that is on its way. So the answer may be cut. The stop must not be lost.
        with contextlib.suppress(http.client.HTTPException, ConnectionError):
            assert client.request("GET", "/health").status == 200
        out, _ = server.communicate(timeout=15)
        assert out == "stopped 0\n"
    finally:
        server.kill()
        server.communicate(timeout=30)


def test_a_connection_that_went_away_does_not_hold_the_server(home: Path) -> None:
    """The system said a connection waits, and it is gone. Waiting for the next one would
    keep the server from seeing that it was asked to stop."""
    server = serve.make_server(serve.JobRunner(home, REPO_CONFIG), 0, WEB_ORIGIN)
    try:
        thread = threading.Thread(target=server._handle_request_noblock, daemon=True)
        thread.start()
        thread.join(10)
        assert not thread.is_alive()
    finally:
        server.server_close()


def test_a_stop_asked_once_does_not_stop_the_next_server_of_the_process() -> None:
    before = signal.getsignal(signal.SIGTERM)
    with serve._stop_signals():
        signal.raise_signal(signal.SIGTERM)
        with pytest.raises(KeyboardInterrupt):
            serve._stop_if_asked()
    assert signal.getsignal(signal.SIGTERM) is before
    try:
        serve._stop_if_asked()
    except KeyboardInterrupt:
        pytest.fail("the mark of the last server stayed")


def test_one_ctrl_c_while_the_starts_thread_starts_cuts_no_deletion(home: Path) -> None:
    """Ctrl-C is still an exception, raised wherever the main thread is."""
    twice = "    time.sleep(0.3)\n    os.kill(os.getpid(), signal.SIGTERM)\n"
    assert twice in SIGNALS
    once = SIGNALS.replace(twice, "").replace("signal.SIGTERM", "signal.SIGINT")
    run_id = a_run(home, "inspect", "failed")
    done = subprocess.run(
        [sys.executable, "-c", once, str(home), str(REPO_CONFIG), "starting"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert "stopped" in done.stdout, done.returncode
    assert (raw_names(home, run_id), deletions(home, run_id)) == ([], [(RAW_SHA, "after_job")])


# --- 2. Only the last write failed ---


@pytest.fixture
def last_write(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """While the list holds True, a job.json that says a job ended cannot be written."""
    full = [True]
    original = serve._write_record

    def write(folder: Path, record: dict[str, object]) -> None:
        if full[0] and record["state"] != "running":
            raise OSError(errno.ENOSPC, "")
        original(folder, record)

    monkeypatch.setattr(serve, "_write_record", write)
    return full


@pytest.mark.parametrize("kind", ["inspect", "apply"])
def test_a_job_that_finished_well_is_done_once_its_record_can_be_written(
    home: Path, marks: Path, monkeypatch: pytest.MonkeyPatch, last_write: list[bool], kind: str
) -> None:
    monkeypatch.setenv("FAKE_CHILD_MODE", "record")
    monkeypatch.setattr(serve.JobRunner, "_ready_to_apply", lambda *_: None)
    monkeypatch.setattr(serve.JobRunner, "_judge_review", lambda *_: None)
    with in_process(home, command=FAKE) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE) if kind == "inspect" else a_run(home)
        assert client.request("POST", f"/runs/{run_id}/{kind}").status == 202
        wait_until(lambda: not runner.running())
        ended = datetime.now(UTC)
        runner.sweep()
        assert job_of(home, run_id)["state"] == "running", "still no space"
        last_write[0] = False
        runner.sweep()
        job = job_of(home, run_id)
        assert (job["job"], job["state"], job["error_code"]) == (kind, "done", None)
        assert datetime.fromisoformat(job["finished_at"]) <= ended, "when it ended, not now"
        assert (len(raw_names(home, run_id)), deletions(home, run_id)) == (
            (1, []) if kind == "inspect" else (0, [(RAW_SHA, "after_job")])
        )
        before = tree(run_folder(home, run_id))
        runner.sweep()
        assert tree(run_folder(home, run_id)) == before, "once"


def test_a_restart_did_not_see_the_job_end_and_says_interrupted(
    home: Path, marks: Path, monkeypatch: pytest.MonkeyPatch, last_write: list[bool]
) -> None:
    monkeypatch.setenv("FAKE_CHILD_MODE", "record")
    run_id = new_run(home, CANARY_FIXTURE)
    with in_process(home, command=FAKE) as (client, runner):
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        wait_until(lambda: not runner.running())
    last_write[0] = False
    with in_process(home, command=FAKE):
        assert job_of(home, run_id)["error_code"] == "INTERRUPTED"


def test_a_finished_record_never_replaces_one_that_says_a_job_ended(
    home: Path, marks: Path, monkeypatch: pytest.MonkeyPatch, last_write: list[bool]
) -> None:
    monkeypatch.setenv("FAKE_CHILD_MODE", "record")
    with in_process(home, command=FAKE) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        wait_until(lambda: not runner.running())
        last_write[0] = False
        path = run_folder(home, run_id) / "job.json"
        other = {**job_of(home, run_id), "state": "failed", "error_code": "UNEXPECTED_ERROR"}
        path.write_text(json.dumps(other), encoding="utf-8")
        runner.sweep()
        assert job_of(home, run_id) == other


# --- 3. Deleted since the sweep looked it up ---


@pytest.mark.parametrize("left", ["nothing", "a link"])
def test_a_run_that_went_before_the_sweep_had_the_lock_is_left_alone(
    home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture, left: str
) -> None:
    late = datetime.now(UTC) + timedelta(days=2)
    with in_process(home) as (_, runner):
        run_id = a_run(home, "inspect", "running")
        before = tree(run_folder(home, run_id))
        held = runner._lock

        class Going:
            """The delete ends while the sweep waits for the lock."""

            def __enter__(self) -> None:
                runner._lock = held
                held.acquire()
                run_folder(home, run_id).rename(tmp_path / "gone")
                if left == "a link":
                    run_folder(home, run_id).symlink_to(tmp_path / "gone")

            def __exit__(self, *_: object) -> None:
                held.release()

        runner._lock = Going()  # type: ignore[assignment]
        caplog.clear()
        runner._sweep_run(run_id, late, timedelta(0))
        assert tree(tmp_path / "gone") == before
        assert [record.getMessage() for record in caplog.records] == []
