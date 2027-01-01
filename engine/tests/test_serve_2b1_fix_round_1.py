# SPDX-License-Identifier: Apache-2.0
"""Slice 2b-1 fix round 1. Each test here failed before
its fix, except S2's, which pin behaviour that had no test. Synthetic data only."""

import fcntl
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
import xlsxwriter

from canary.sentinels import CANARY_FIXTURE
from helpers import REPO_CONFIG
from prepgate_engine import cli, serve, sigterm
from prepgate_engine.lineage import LineageWriter, read_events, verify_chain
from serve_helpers import WEB_ORIGIN, Client, child_env, in_process, new_run, run_folder
from test_inspect_cli import workbook
from test_serve_2b1 import (
    FAKE,
    FAKE_CHILD,
    INPUTS,
    LIMIT,
    Clock,
    _SignalOnRestore,
    assert_conflict,
    copy_bundle,
    dead_pid,
    raw_files,
    read_json,
    record,
    stale_running,
    verify,
    wait_until,
    write_job,
    write_run_json,
)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


@pytest.fixture
def key_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in child_env().items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    marks = tmp_path / "marks"
    marks.mkdir()
    monkeypatch.setenv("FAKE_CHILD_DIR", str(marks))

    def choose(mode: str) -> Path:
        monkeypatch.setenv("FAKE_CHILD_MODE", mode)
        return marks

    return choose


def long_ago() -> datetime:
    return datetime.now(UTC) - LIMIT * 3


def age_raw(home: Path, run_id: str) -> None:
    """Make the upload's own write time old, as a file uploaded hours ago has."""
    when = long_ago().timestamp()
    for path in raw_files(home, run_id):
        os.utime(path, (when, when), follow_symlinks=False)


def done_inspect_long_ago(home: Path, run_id: str) -> None:
    write_job(home, run_id, record("inspect", "done", started=long_ago(), finished=long_ago()))


# --- B1. verify-lineage and what may follow the manifest ---


def inspected(home: Path) -> tuple[str, Path]:
    with in_process(home) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        assert client.wait_for_job(run_id)["state"] == "done"
    return run_id, run_folder(home, run_id) / "bundle" / "lineage.jsonl"


def append(path: Path, events: list[dict]) -> None:
    writer = LineageWriter(path, run_id=verify_chain(path).run_id, config_hashes={})
    for event in events:
        writer.emit(**event)


def disposal(when: str, operation: str = "raw_file_deleted") -> dict:
    """A disposal with the parameters the engine writes (fix round 2 checks them)."""
    if operation == "raw_file_deleted":
        parameters = {
            "sha256": "0" * 64,
            "size_bytes": 1,
            "verified_absent": True,
            "when": when,
            "retention": "delete",
            "deleted_at": "2026-12-12T00:00:00+00:00",
        }
    else:
        parameters = {"reason": "other_links", "retention": "delete", "when": when}
    return {"step": "raw_file", "operation": operation, "parameters": parameters}


APPLY_STARTED = {"step": "runner", "operation": "phase_started", "parameters": {"phase": "apply"}}
# The CLI's own record of a delete it refused carries no `when`.
CLI_NOT_DELETED = {
    "step": "raw_file",
    "operation": "raw_file_not_deleted",
    "parameters": {"reason": "other_links", "retention": "delete"},
}
STEP_FAILED = {
    "step": "mask",
    "operation": "step_failed",
    "parameters": {"code": "X", "exc_type": "Y"},
}
RAW_STEP_FAILED = {**STEP_FAILED, "step": "raw_file"}


def test_b1_the_security_review_s_forged_tail_is_broken(
    home: Path, key_env: None, capfd: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The probe from the review: a cleared column and a pack anchor after the manifest,
    ending in a disposal. Before the fix it read OK and vouched for the anchor."""
    _, original = inspected(home)
    path = copy_bundle(original, tmp_path)
    writer = LineageWriter(path, run_id=verify_chain(path).run_id, config_hashes={})
    writer.emit(
        step="detect_pii",
        operation="column_cleared",
        parameters={"reason": "forged"},
        column="aadhaar",
    )
    events = read_events(path)
    writer.emit(
        step="pack",
        operation="pack_written",
        parameters={"anchor_seq": len(events) - 1, "anchor_hash": events[-1]["hash"]},
    )
    writer.emit(**disposal("idle_limit"))
    code, out = verify(path, capfd)
    assert code == 1 and out.startswith("BROKEN"), out
    assert "Pack anchor" not in out


@pytest.mark.parametrize(
    "tail",
    [
        pytest.param([APPLY_STARTED, {"step": "pack", "operation": "pack_written"},
                      STEP_FAILED, disposal("after_failure")], id="pack_in_the_tail"),
        pytest.param([APPLY_STARTED, {"step": "profile", "operation": "x"},
                      disposal("after_failure")], id="an_inspect_step_in_apply"),
        pytest.param([disposal("end_of_apply")], id="the_cli_s_when_alone"),
        pytest.param([disposal("after_failure")], id="after_failure_with_no_apply"),
        # 5b fix round 5: only the server's `after_job` may follow a failed step at once.
        pytest.param([APPLY_STARTED, STEP_FAILED], id="a_failed_step_and_nothing_after"),
        pytest.param([STEP_FAILED, disposal("after_job")], id="a_failed_step_of_no_apply"),
        pytest.param([APPLY_STARTED, STEP_FAILED, disposal("idle_limit")],
                     id="idle_limit_after_a_failed_apply"),
        pytest.param([APPLY_STARTED, STEP_FAILED, disposal("run_deleted")],
                     id="run_deleted_after_a_failed_step"),
        pytest.param([APPLY_STARTED, STEP_FAILED, STEP_FAILED, disposal("after_job")],
                     id="two_failed_steps"),
        pytest.param([APPLY_STARTED, STEP_FAILED, disposal("after_job"), CLI_NOT_DELETED],
                     id="the_cli_after_the_server"),
        pytest.param([APPLY_STARTED, STEP_FAILED, disposal("after_job"),
                      {"step": "mask", "operation": "x"}], id="a_step_after_the_server"),
        pytest.param([APPLY_STARTED, STEP_FAILED, {"step": "mask", "operation": "x"},
                      disposal("after_job")], id="a_step_after_the_failed_one"),
        pytest.param([APPLY_STARTED, {**STEP_FAILED, "parameters": {"code": "X"}},
                      disposal("after_job")], id="a_failed_step_off_its_shape"),
        pytest.param([APPLY_STARTED, STEP_FAILED,
                      {**disposal("after_job"), "column": "aadhaar"}],
                     id="a_column_on_the_server_s"),
        pytest.param([APPLY_STARTED, APPLY_STARTED, disposal("after_failure")],
                     id="two_phase_starts"),
        pytest.param([disposal("after_job"), disposal("idle_limit", "raw_file_not_deleted")],
                     id="a_deletion_then_more"),
        pytest.param([{**disposal("idle_limit"), "column": "aadhaar"}], id="a_column_on_it"),
        # 5b fix round 4: Apply's own deletion recorded late follows its own failed step, once.
        pytest.param([APPLY_STARTED, STEP_FAILED, disposal("end_of_apply")],
                     id="end_of_apply_after_another_step_failed"),
        pytest.param([APPLY_STARTED, disposal("end_of_apply"), RAW_STEP_FAILED,
                      disposal("end_of_apply")], id="recorded_twice"),
        # 5b fix round 6: only the `raw_file` step's own failure may follow its disposal.
        pytest.param([APPLY_STARTED, CLI_NOT_DELETED, STEP_FAILED],
                     id="another_step_failed_after_the_disposal"),
        pytest.param([APPLY_STARTED, {"step": "raw_file", "operation": "x"}, RAW_STEP_FAILED],
                     id="a_raw_step_that_says_nothing_known"),
    ],
)  # fmt: skip
def test_b1_tails_the_engine_never_writes_are_broken(
    home: Path, key_env: None, capfd: pytest.CaptureFixture[str], tmp_path: Path, tail: list
) -> None:
    _, original = inspected(home)
    path = copy_bundle(original, tmp_path)
    append(path, tail)
    code, out = verify(path, capfd)
    assert code == 1 and out.startswith("BROKEN"), out


@pytest.mark.parametrize(
    "tail",
    [
        pytest.param([disposal("after_job")], id="the_server_after_a_job"),
        pytest.param([disposal("idle_limit", "raw_file_not_deleted"), disposal("idle_limit")],
                     id="a_retry_that_worked"),
        pytest.param([APPLY_STARTED, {"step": "review", "operation": "x"}, STEP_FAILED,
                      disposal("after_failure")], id="a_failed_apply"),
        pytest.param([APPLY_STARTED, STEP_FAILED,
                      CLI_NOT_DELETED, disposal("after_job")],
                     id="a_failed_apply_then_the_server"),
        # 5b fix round 4: the record of Apply's own deletion failed, and came after.
        pytest.param([APPLY_STARTED, RAW_STEP_FAILED, disposal("end_of_apply")],
                     id="its_own_deletion_recorded_late"),
        pytest.param([APPLY_STARTED, disposal("end_of_apply")],
                     id="its_own_deletion_recorded_by_the_server"),
        # 5b fix round 5: the CLI could write neither the note nor its own disposal, or was
        # killed before the unlink. The server's disposal then follows the failed step.
        pytest.param([APPLY_STARTED, STEP_FAILED, disposal("after_job")],
                     id="apply_no_own_disposal"),
        pytest.param([APPLY_STARTED, RAW_STEP_FAILED,
                      disposal("after_job", "raw_file_not_deleted"), disposal("after_job")],
                     id="raw_file_step_failed_then_a_retry"),
        # 5b fix round 6: the step said why it did not delete, and failed.
        pytest.param([APPLY_STARTED, CLI_NOT_DELETED, RAW_STEP_FAILED],
                     id="raw_file_step_refused"),
    ],
)  # fmt: skip
def test_b1_tails_the_engine_writes_exit_3_and_are_reported(
    home: Path, key_env: None, capfd: pytest.CaptureFixture[str], tmp_path: Path, tail: list
) -> None:
    _, original = inspected(home)
    count = read_json(original.parent / "manifest.json")["lineage_event_count"]
    path = copy_bundle(original, tmp_path)
    append(path, tail)
    code, out = verify(path, capfd)
    assert code == 3, out
    assert out.startswith(f"CHAIN OK {count + len(tail)} events")
    noun = "event" if len(tail) == 1 else "events"
    assert f"{len(tail)} {noun} after the manifest, not anchored by it" in out


def test_b1_a_pack_anchor_is_counted_in_the_manifest_s_part_and_one_full_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    from apply_helpers import run_both, set_key, write_tape

    set_key(monkeypatch)
    source = write_tape(tmp_path / "in", CANARY_FIXTURE.read_text(encoding="utf-8"), "c.csv")
    done = run_both(source, tmp_path, capfd)
    assert done.code == 0, done.err[-300:]
    path = done.out / "lineage.jsonl"
    append(path, [disposal("after_job")])
    code, out = verify(path, capfd)
    assert code == 3, out
    assert "Pack anchor" in out and ".." not in out, out


def test_b1_a_removed_disposal_is_broken_when_the_run_says_it_expired(
    home: Path, key_env: None, capfd: pytest.CaptureFixture[str]
) -> None:
    """The sweep records into an intact lineage, so `expired.json` with no
    `raw_deletion.json` beside the bundle means the log must hold that event."""
    clock = Clock()
    with in_process(home, clock=clock) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        assert client.wait_for_job(run_id)["state"] == "done"
        clock.offset = LIMIT * 2
        runner.sweep()
    path = run_folder(home, run_id) / "bundle" / "lineage.jsonl"
    count = read_json(path.parent / "manifest.json")["lineage_event_count"]
    lines = path.read_bytes().split(b"\n")
    path.write_bytes(b"".join(line + b"\n" for line in lines[:count]))
    code, out = verify(path, capfd)
    assert code == 1 and out.startswith("BROKEN"), out
    assert "expired.json" in out


# --- S1. The job lock goes before the job leaves the runner ---


def test_s1_the_job_lock_is_removed_before_the_run_takes_another_job(home: Path, fake) -> None:
    """An Apply started in the gap would take a fresh lock that the old job then removed."""
    fake("record")
    seen: list[bool] = []

    class Watched(dict):
        def pop(self, key, *default):
            seen.append(serve.job_lock_path(home, key).exists())
            return super().pop(key, *default)

    with in_process(home, command=FAKE) as (client, runner):
        runner._jobs = Watched()
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        client.wait_for_job(run_id)
    assert seen == [False]


# --- S2. The server's own children hold their locks ---


def test_s2_a_child_the_server_started_holds_its_job_lock(home: Path, fake) -> None:
    marks = fake("sleep")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        wait_until((marks / "ready").exists)
        handle = os.open(serve.job_lock_path(home, run_id), os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(handle)
        client.request("POST", f"/runs/{run_id}/cancel")
        assert client.wait_for_job(run_id)["state"] == "cancelled"


SERVER_WITH_FAKE_JOBS = """
import sys
from pathlib import Path
from prepgate_engine import serve
home, config, child, origin = sys.argv[1:5]
runner = serve.JobRunner(Path(home), Path(config), command=[sys.executable, child])
server = serve.make_server(runner, 0, origin)
runner.open()
print(server.port, flush=True)
server.serve_forever()
"""


def test_s2_a_server_killed_with_sigkill_leaves_a_child_the_next_one_stops(
    home: Path, fake
) -> None:
    marks = fake("slow_cancel")
    server = subprocess.Popen(
        [sys.executable, "-c", SERVER_WITH_FAKE_JOBS, str(home), str(REPO_CONFIG),
         str(FAKE_CHILD), WEB_ORIGIN],
        stdout=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        assert server.stdout is not None
        client = Client(int(server.stdout.readline()))
        run_id = new_run(home, CANARY_FIXTURE)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        wait_until((marks / "ready").exists)
        pid = client.request("GET", f"/runs/{run_id}/job").json["pid"]
        assert isinstance(pid, int)
        server.send_signal(signal.SIGKILL)
        server.wait(10)
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()
    assert not (marks / "disposed").exists(), "the child outlived its server"
    with in_process(home) as (client, _):
        wait_until(lambda: client.request("GET", f"/runs/{run_id}/job").json["state"]
                   != "running")  # fmt: skip
        got = client.request("GET", f"/runs/{run_id}/job").json
    assert (marks / "disposed").exists(), "it took its own cancel path"
    assert (got["state"], got["error_code"], got["pid"]) == ("failed", "INTERRUPTED", None)
    assert raw_files(home, run_id) == []


# --- S4. The sweep finds every raw file that should go ---


def test_s4_a_created_at_in_the_future_does_not_keep_an_old_upload(home: Path) -> None:
    run_id = new_run(home, CANARY_FIXTURE)
    write_run_json(home, run_id, "2099-01-01T00:00:00.000Z")
    age_raw(home, run_id)
    with in_process(home) as (_, runner):
        runner.sweep()
    assert raw_files(home, run_id) == []
    assert read_json(run_folder(home, run_id) / "expired.json")["raw_deleted"] is True


def test_s4_an_unreadable_job_json_is_swept_by_the_file_s_time(home: Path) -> None:
    run_id = new_run(home, CANARY_FIXTURE)
    (run_folder(home, run_id) / "job.json").write_text("{not json", encoding="utf-8")
    age_raw(home, run_id)
    with in_process(home) as (_, runner):
        runner.sweep()
    folder = run_folder(home, run_id)
    assert raw_files(home, run_id) == []
    assert read_json(folder / "expired.json")["raw_deleted"] is True
    deletion = read_json(folder / "raw_deletion.json")
    assert (deletion["job"], deletion["when"]) == (None, "idle_limit")


def test_s4_every_regular_file_in_raw_goes_and_a_link_is_not_followed(
    home: Path, tmp_path: Path
) -> None:
    run_id = new_run(home, CANARY_FIXTURE)
    raw = run_folder(home, run_id) / "raw"
    (raw / "second.csv").write_bytes(CANARY_FIXTURE.read_bytes())
    target = tmp_path / "outside.csv"
    target.write_bytes(b"kept")
    (raw / "link.csv").symlink_to(target)
    done_inspect_long_ago(home, run_id)
    with in_process(home) as (_, runner):
        runner.sweep()
    assert sorted(path.name for path in raw.iterdir()) == ["link.csv"]
    assert target.read_bytes() == b"kept"
    # Fix round 2, N3: the link is left and recorded once. Every regular file is gone.
    assert read_json(run_folder(home, run_id) / "expired.json")["raw_deleted"] is True


def test_s4_a_failed_deletion_is_retried_until_the_file_is_gone(home: Path) -> None:
    """The first sweep finds a second name on the file and keeps it. The next sweep, the
    name gone, deletes it and marks the run's record."""
    run_id = new_run(home, CANARY_FIXTURE)
    raw = raw_files(home, run_id)[0]
    other = home.parent / "second-name.csv"
    os.link(raw, other)
    done_inspect_long_ago(home, run_id)
    folder = run_folder(home, run_id)
    with in_process(home) as (_, runner):
        first = read_json(folder / "expired.json")
        assert first["raw_deleted"] is False and raw.exists()
        other.unlink()
        time.sleep(1.1)
        runner.sweep()
        then = read_json(folder / "expired.json")
    assert not raw.exists()
    assert then["raw_deleted"] is True
    assert then["expired_at"] == first["expired_at"], "it expired once, when it did"
    assert read_json(folder / "raw_deletion.json")["verified_absent"] is True


# --- S5. A crash cannot leave the run looking applyable ---


def test_s5_a_done_inspect_whose_raw_file_is_gone_is_expired(home: Path, fake) -> None:
    fake("record")
    run_id = new_run(home)
    write_job(home, run_id, record("inspect", "done", started=datetime.now(UTC),
                                   finished=datetime.now(UTC)))  # fmt: skip
    with in_process(home, command=FAKE) as (client, _):
        assert_conflict(client.request("POST", f"/runs/{run_id}/apply"), serve.EXPIRED)
    assert read_json(run_folder(home, run_id) / "expired.json")["raw_deleted"] is True


def test_s5_the_run_is_marked_expired_before_its_file_is_touched(
    home: Path, fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake("record")
    run_id = new_run(home, CANARY_FIXTURE)
    done_inspect_long_ago(home, run_id)

    def crash(raw: Path, names: list[str]):
        raise RuntimeError

    monkeypatch.setattr(serve, "_delete_raw", crash)
    with in_process(home, command=FAKE) as (client, _):
        assert_conflict(client.request("POST", f"/runs/{run_id}/apply"), serve.EXPIRED)
    # Fix round 2, R2: null says the deletion began and nothing is known yet.
    assert read_json(run_folder(home, run_id) / "expired.json")["raw_deleted"] is None


# --- S6. Only a file the engine refuses ends the run ---


def assert_untouched(home: Path, run_id: str, reply) -> None:
    assert reply.status == 500 and reply.json["error_code"] == "HTTP_INTERNAL_ERROR"
    folder = run_folder(home, run_id)
    assert not (folder / "job.json").exists() and not (folder / "raw_deletion.json").exists()


def test_s6_a_sheets_child_that_takes_too_long_leaves_the_run(
    home: Path, fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake("sleep")
    monkeypatch.setattr(serve, "SHEETS_SECONDS", 0.5)
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        reply = client.request("POST", f"/runs/{run_id}/sheets")
    assert_untouched(home, run_id, reply)
    assert len(raw_files(home, run_id)) == 1


def test_s6_a_run_with_no_raw_file_is_500_and_left(home: Path) -> None:
    with in_process(home) as (client, _):
        run_id = new_run(home)
        reply = client.request("POST", f"/runs/{run_id}/sheets")
    assert_untouched(home, run_id, reply)


# --- S7. One bad run folder does not stop the server ---


def test_s7_a_run_that_cannot_be_recovered_is_skipped_and_the_rest_are(home: Path) -> None:
    bad, good = new_run(home, CANARY_FIXTURE), new_run(home, CANARY_FIXTURE)
    for run_id in (bad, good):
        stale_running(home, run_id, dead_pid())
    folder = run_folder(home, bad)
    folder.chmod(0o500)  # its records cannot be written
    try:
        with in_process(home) as (client, _):
            got = client.request("GET", f"/runs/{good}/job").json
    finally:
        folder.chmod(0o700)
    assert (got["state"], got["error_code"]) == ("failed", "INTERRUPTED")


# --- S8 and N1. Shutdown never cuts a deletion from its record; the sweep keeps going ---


def test_s8_shutdown_waits_for_a_sheets_request_to_finish(home: Path, fake) -> None:
    marks = fake("brief")
    with in_process(home, command=FAKE) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE)
        asking = threading.Thread(
            target=client.request, args=("POST", f"/runs/{run_id}/sheets"), daemon=True
        )
        asking.start()
        wait_until(lambda: run_id in runner._busy)
        runner.shutdown(timeout=0.1, note_seconds=0.3)
        assert run_id not in runner._busy, "shutdown returned while the route worked"
        assert (marks / "ended").exists()
        asking.join(10)


def test_s8_the_sweep_runs_on_its_own_thread_and_start_waits_for_the_first(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A signal reaches the main thread only. A sweep there could be cut between a
    deletion and its record."""
    run_id = new_run(home, CANARY_FIXTURE)
    done_inspect_long_ago(home, run_id)
    threads: list[bool] = []
    original = serve.JobRunner._sweep_run

    def watched(self, *args):
        threads.append(threading.current_thread() is threading.main_thread())
        return original(self, *args)

    monkeypatch.setattr(serve.JobRunner, "_sweep_run", watched)
    with in_process(home):
        assert (run_folder(home, run_id) / "expired.json").exists(), "the first sweep is done"
    assert threads and not any(threads)


def test_s8_a_sweep_stops_between_runs_once_the_server_stops(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = [new_run(home, CANARY_FIXTURE) for _ in range(2)]
    for run_id in runs:
        done_inspect_long_ago(home, run_id)
    original = serve.JobRunner._sweep_run

    def then_stop(self, *args):
        original(self, *args)
        self._stop.set()

    monkeypatch.setattr(serve.JobRunner, "_sweep_run", then_stop)
    with in_process(home):
        pass
    expired = [(run_folder(home, r) / "expired.json").exists() for r in runs]
    assert sorted(expired) == [False, True]


def test_n1_a_sweep_that_fails_does_not_end_the_sweeps(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"count": 0}
    original = serve.JobRunner._run_names

    def flaky(self):
        calls["count"] += 1
        if calls["count"] == 2:  # the first sweep's listing
            raise RuntimeError
        return original(self)

    monkeypatch.setattr(serve.JobRunner, "_run_names", flaky)
    run_id = new_run(home, CANARY_FIXTURE)
    done_inspect_long_ago(home, run_id)
    with in_process(home, sweep_seconds=0.2):
        wait_until(lambda: (run_folder(home, run_id) / "expired.json").exists(), 10.0)


# --- N2. Sheet names with line breaks or bidi controls are not shown ---


@pytest.mark.parametrize("odd", ["\u2028", "\u2029", "\u0085", "\u202e", "\u2066"])
def test_n2_a_sheet_name_with_a_separator_or_bidi_control_is_listed_by_number(
    home: Path, odd: str, capfd: pytest.CaptureFixture[str]
) -> None:
    data = workbook((f"loans{odd}oct", "notes"))
    run_id = new_run(home)
    (run_folder(home, run_id) / "raw" / "book.xlsx").write_bytes(data)
    with in_process(home) as (client, _):
        reply = client.request("POST", f"/runs/{run_id}/sheets")
    assert reply.status == 200, reply.body
    assert reply.json["sheets"][0]["name"] == "sheet_1"
    capfd.readouterr()
    path = run_folder(home, run_id) / "raw" / "book.xlsx"
    assert cli.main(["sheets", "--input", str(path), "--config", str(REPO_CONFIG)]) == 0
    printed = json.loads(capfd.readouterr().out)["sheets"][0]
    assert (printed["name"], printed["name_shown"]) == ("sheet_1", False)


# --- N4. The sweep hashes outside the runner's lock ---


def test_n4_other_runs_start_while_the_sweep_hashes_a_file(
    home: Path, fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake("record")
    clock = Clock()
    gate, inside = threading.Event(), threading.Event()
    original = serve._delete_raw

    def slow(raw: Path, names: list[str]):
        inside.set()
        gate.wait(10)
        return original(raw, names)

    monkeypatch.setattr(serve, "_delete_raw", slow)
    with in_process(home, command=FAKE, clock=clock, sweep_seconds=3600) as (client, runner):
        idle, other = new_run(home, CANARY_FIXTURE), new_run(home, CANARY_FIXTURE)
        done_inspect_long_ago(home, idle)
        sweeping = threading.Thread(target=runner.sweep, daemon=True)
        sweeping.start()
        assert inside.wait(10)
        replies: list[int] = []
        starting = threading.Thread(
            target=lambda: replies.append(client.request("POST", f"/runs/{other}/inspect").status),
            daemon=True,
        )
        starting.start()
        starting.join(3)
        blocked = starting.is_alive()
        gate.set()
        sweeping.join(10)
        starting.join(10)
        client.wait_for_job(other)
    assert not blocked and replies == [202]


# --- N5. A clean `held()` is a safe point again ---


def test_n5_a_held_block_that_ends_cleanly_raises_a_noted_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sigterm, "_state", _SignalOnRestore("holding", 0))
    with sigterm.watch(), sigterm.cancellable():
        try:
            with sigterm.held():
                raise ValueError
        except ValueError:
            pass
        assert sigterm._state.pending
        with pytest.raises(sigterm.Terminated), sigterm.held():
            pass


# --- D1. Hidden worksheets are listed with a mark ---


def test_d1_a_hidden_sheet_is_listed_and_marked(home: Path) -> None:
    buffer = io.BytesIO()
    book = xlsxwriter.Workbook(buffer, {"in_memory": True})
    book.add_worksheet("loans").write_string(0, 0, "loan_id")
    hidden = book.add_worksheet("notes")
    hidden.write_string(0, 0, "loan_id")
    hidden.hide()
    book.close()
    run_id = new_run(home)
    (run_folder(home, run_id) / "raw" / "book.xlsx").write_bytes(buffer.getvalue())
    with in_process(home) as (client, _):
        reply = client.request("POST", f"/runs/{run_id}/sheets")
    listed = [
        {"index": 1, "name": "loans", "hidden": False},
        {"index": 2, "name": "notes", "hidden": True},
    ]
    assert reply.json == {"sheets": listed}
    assert read_json(run_folder(home, run_id) / "sheets.json") == {"schema": 1, "sheets": listed}
