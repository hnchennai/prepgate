# SPDX-License-Identifier: Apache-2.0
"""Slice 2b-1: the engine side of upload, run status and the idle limit.

Contract: `docs/adr/0001` as "Added in slice 2b".
Spec scenario 8, D45 to D47, AC 13, AC 14. Synthetic data only.

1. The idle sweep inside `serve`: a done Inspect left idle, or a raw file with no job,
   loses its raw file at the limit, the deletion is recorded, `expired.json` is written
   and Apply is refused.
2. Child process ids in `job.json`, and what a restart does with a job left running.
3. `step` and `rows` in `job.json`, read from the child's log events.
4. `POST /runs/{run_id}/sheets`.
5. Carried items: a log line each minute while shutdown waits, a SIGTERM in the
   `finally` of `cancellable()` or `held()`, and `verify-lineage` on a bundle with a
   disposal after its manifest.
"""

import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from canary.sentinels import CANARY_FIXTURE, SENTINELS, assert_no_sentinels
from helpers import REPO_CONFIG, config_with
from prepgate_engine import cli, serve, sigterm
from prepgate_engine.config import load_config
from prepgate_engine.errors import MESSAGES, EngineError, ErrorCode
from prepgate_engine.lineage import read_events, verify_chain
from prepgate_engine.raw_file import load_idle_limit
from serve_helpers import (
    FAILING_CLI,
    FAKE_CHILD,
    JOB_KEYS,
    child_env,
    in_process,
    new_run,
    run_folder,
    server_process,
)
from test_inspect_cli import ole2, workbook

INPUTS = {"as_of_date": "2026-10-31", "dataset_name": "Canary tape", "synthetic": True}
FAKE = [sys.executable, str(FAKE_CHILD)]
LIMIT = timedelta(minutes=120)
EXPIRED_KEYS = {"schema", "expired_at", "idle_limit_minutes", "raw_deleted"}
DELETION_KEYS = {
    "schema",
    "job",
    "when",
    "deleted_at",
    "sha256",
    "size_bytes",
    "verified_absent",
    "reason",
}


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


class Clock:
    """The real time plus an offset a test moves. No test sleeps for two hours."""

    def __init__(self) -> None:
        self.offset = timedelta(0)

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.offset


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def wait_until(check, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("the condition did not hold in time")


def record(job: str, state: str, *, started: datetime, finished: datetime | None, **rest) -> dict:
    base = {
        "schema": 1,
        "job": job,
        "state": state,
        "error_code": None,
        "started_at": stamp(started),
        "finished_at": None if finished is None else stamp(finished),
        "step": None,
        "rows": None,
        "pid": None,
    }
    base.update(rest)
    return base


def write_job(home: Path, run_id: str, data: dict) -> None:
    (run_folder(home, run_id) / "job.json").write_text(json.dumps(data), encoding="utf-8")


def write_run_json(home: Path, run_id: str, created: datetime | str) -> None:
    created_at = created if isinstance(created, str) else stamp(created)
    meta = {
        "schema": 1,
        "run_id": run_id,
        "created_at": created_at,
        "dataset_name": "Canary tape",
        "source_system": "LMS",
        "owner": "Data office",
        "as_of": "2026-10-31",
    }
    (run_folder(home, run_id) / "run.json").write_text(json.dumps(meta), encoding="utf-8")


def raw_files(home: Path, run_id: str) -> list[Path]:
    return list((run_folder(home, run_id) / "raw").iterdir())


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def assert_conflict(reply, refusal: serve.Refusal) -> None:
    assert reply.status == 409, reply.body
    assert reply.json == {"error_code": "HTTP_CONFLICT", "message": refusal.message}


# --- 1. The idle limit is a config value, checked like every other ---


def test_the_idle_limit_is_read_from_the_retention_config() -> None:
    assert load_idle_limit(load_config(REPO_CONFIG)) == 120
    text = (REPO_CONFIG / "retention" / "raw_file.yaml").read_text(encoding="utf-8")
    assert "idle_limit_minutes: 120" in text


@pytest.mark.parametrize("value", ["0", "-5", "two_hours", "true", "1.5", "[120]", "100000"])
def test_an_idle_limit_off_its_shape_refuses_the_server_and_any_run(
    tmp_path: Path, home: Path, value: str, capfd: pytest.CaptureFixture[str]
) -> None:
    broken = config_with(
        tmp_path,
        {"retention/raw_file.yaml": [("idle_limit_minutes: 120", f"idle_limit_minutes: {value}")]},
    )
    with pytest.raises(EngineError) as refused:
        load_idle_limit(load_config(broken))
    assert refused.value.code is ErrorCode.CONFIG_VALUE_INVALID
    code = cli.main(["serve", "--home", str(home), "--config", str(broken), "--port", "0"])
    assert code == 1
    assert "[CONFIG_VALUE_INVALID]" in capfd.readouterr().err
    assert not (home / "runs").exists(), "nothing was made"


def test_a_missing_idle_limit_is_refused(tmp_path: Path) -> None:
    broken = config_with(
        tmp_path, {"retention/raw_file.yaml": [("  idle_limit_minutes: 120\n", "")]}
    )
    with pytest.raises(EngineError) as refused:
        load_idle_limit(load_config(broken))
    assert refused.value.code is ErrorCode.CONFIG_VALUE_INVALID


# --- 1. The sweep: a done Inspect left idle ---


def test_a_done_inspect_idle_past_the_limit_loses_its_raw_file_into_lineage(
    home: Path, key_env: None
) -> None:
    clock = Clock()
    with in_process(home, clock=clock) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        done = client.wait_for_job(run_id)
        assert done["state"] == "done"
        folder = run_folder(home, run_id)
        before = (folder / "job.json").read_bytes()

        # Reading the run does not reset the clock (D47), and 119 minutes is not the limit.
        clock.offset = LIMIT - timedelta(minutes=1)
        client.request("GET", f"/runs/{run_id}/job")
        runner.sweep()
        assert len(raw_files(home, run_id)) == 1 and not (folder / "expired.json").exists()

        clock.offset = LIMIT + timedelta(minutes=1)
        runner.sweep()
        assert raw_files(home, run_id) == [], "the raw file is gone"
        expired = read_json(folder / "expired.json")
        assert set(expired) == EXPIRED_KEYS
        assert expired["schema"] == 1 and expired["idle_limit_minutes"] == 120
        assert expired["raw_deleted"] is True
        assert expired["expired_at"].endswith("+00:00")
        assert datetime.fromisoformat(expired["expired_at"]) >= datetime.now(UTC) + LIMIT

        events = read_events(folder / "bundle" / "lineage.jsonl")
        assert verify_chain(folder / "bundle" / "lineage.jsonl").ok
        last = events[-1]
        assert (last["step"], last["operation"]) == ("raw_file", "raw_file_deleted")
        params = last["parameters"]
        assert params["when"] == "idle_limit" and params["verified_absent"] is True
        assert params["sha256"] == hashlib.sha256(CANARY_FIXTURE.read_bytes()).hexdigest()
        assert params["size_bytes"] == CANARY_FIXTURE.stat().st_size
        assert not (folder / "raw_deletion.json").exists(), "one record, in lineage"
        assert (folder / "job.json").read_bytes() == before, "the job record is not touched"

        # Apply is refused, and so is anything else that would need the raw file.
        assert_conflict(client.request("POST", f"/runs/{run_id}/apply"), serve.EXPIRED)
        assert_conflict(client.request("POST", f"/runs/{run_id}/inspect"), serve.INSPECT_DONE)
        assert (folder / "job.json").read_bytes() == before

        # A second sweep changes nothing.
        expired_bytes = (folder / "expired.json").read_bytes()
        count = len(events)
        clock.offset = LIMIT * 3
        runner.sweep()
        assert (folder / "expired.json").read_bytes() == expired_bytes
        assert len(read_events(folder / "bundle" / "lineage.jsonl")) == count
    assert_no_sentinels([*client.seen, folder / "expired.json", folder / "job.json"])


def test_a_done_inspect_without_a_bundle_lineage_records_the_deletion_beside_the_run(
    home: Path,
) -> None:
    """The sweep at server start. The record has no lineage to go into."""
    run_id = new_run(home, CANARY_FIXTURE)
    finished = datetime.now(UTC) - LIMIT - timedelta(minutes=5)
    write_job(home, run_id, record("inspect", "done", started=finished, finished=finished))
    with in_process(home) as (client, _):
        assert_conflict(client.request("POST", f"/runs/{run_id}/apply"), serve.EXPIRED)
    folder = run_folder(home, run_id)
    assert raw_files(home, run_id) == []
    deletion = read_json(folder / "raw_deletion.json")
    assert set(deletion) == DELETION_KEYS
    assert (deletion["job"], deletion["when"]) == ("inspect", "idle_limit")
    assert deletion["verified_absent"] is True and deletion["reason"] is None
    assert deletion["sha256"] == hashlib.sha256(CANARY_FIXTURE.read_bytes()).hexdigest()
    assert read_json(folder / "expired.json")["raw_deleted"] is True


def test_the_sweep_runs_every_interval_without_a_request(home: Path) -> None:
    clock = Clock()
    run_id = new_run(home, CANARY_FIXTURE)
    now = datetime.now(UTC)
    write_job(home, run_id, record("inspect", "done", started=now, finished=now))
    with in_process(home, clock=clock, sweep_seconds=0.2):
        time.sleep(0.5)
        assert len(raw_files(home, run_id)) == 1, "not idle yet"
        clock.offset = LIMIT + timedelta(seconds=1)
        wait_until(lambda: (run_folder(home, run_id) / "expired.json").exists(), 10.0)
    assert raw_files(home, run_id) == []


def test_the_default_sweep_interval_is_sixty_seconds() -> None:
    assert serve.SWEEP_SECONDS == 60.0


# --- 1. The sweep: a raw file with no job (T1) ---


def test_a_raw_file_with_no_job_is_swept_from_the_run_s_created_at(home: Path) -> None:
    clock = Clock()
    old, fresh = new_run(home, CANARY_FIXTURE), new_run(home, CANARY_FIXTURE)
    write_run_json(home, old, datetime.now(UTC) - LIMIT - timedelta(minutes=1))
    write_run_json(home, fresh, "2099-01-01T00:00:00.000Z")  # the web's own ISO form
    with in_process(home, clock=clock) as (client, runner):
        runner.sweep()
        assert raw_files(home, old) == []
        assert len(raw_files(home, fresh)) == 1
        folder = run_folder(home, old)
        deletion = read_json(folder / "raw_deletion.json")
        assert (deletion["job"], deletion["when"]) == (None, "idle_limit")
        assert deletion["verified_absent"] is True
        assert read_json(folder / "expired.json")["raw_deleted"] is True
        assert not (folder / "job.json").exists()
        assert_conflict(client.request("POST", f"/runs/{old}/inspect"), serve.EXPIRED)
        assert_conflict(client.request("POST", f"/runs/{old}/sheets"), serve.EXPIRED)


def test_a_raw_file_with_no_job_and_no_readable_run_json_uses_the_file_s_time(
    home: Path,
) -> None:
    clock = Clock()
    missing, unreadable, fresh = (new_run(home, CANARY_FIXTURE) for _ in range(3))
    (run_folder(home, unreadable) / "run.json").write_text("{not json", encoding="utf-8")
    old = (datetime.now(UTC) - LIMIT - timedelta(minutes=1)).timestamp()
    for run_id in (missing, unreadable):
        os.utime(raw_files(home, run_id)[0], (old, old))
    with in_process(home, clock=clock) as (_, runner):
        runner.sweep()
    assert raw_files(home, missing) == [] and raw_files(home, unreadable) == []
    assert len(raw_files(home, fresh)) == 1


# --- 1. What the sweep never touches ---


def test_the_sweep_never_touches_a_running_job(home: Path, fake) -> None:
    marks = fake("sleep")
    clock = Clock()
    with in_process(home, command=FAKE, clock=clock) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE)
        write_run_json(home, run_id, datetime.now(UTC) - LIMIT * 5)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        wait_until((marks / "ready").exists)
        clock.offset = LIMIT * 5
        runner.sweep()
        assert len(raw_files(home, run_id)) == 1
        assert not (run_folder(home, run_id) / "expired.json").exists()
        assert client.request("POST", f"/runs/{run_id}/cancel").status == 202
        client.wait_for_job(run_id)


@pytest.mark.parametrize(
    ("job", "state"),
    [("inspect", "failed"), ("inspect", "cancelled"), ("apply", "done"), ("apply", "failed")],
)
def test_the_sweep_never_expires_a_run_whose_last_job_is_not_a_done_inspect(
    home: Path, job: str, state: str
) -> None:
    """Such a run is over, not idle. A raw file still in it is one whose disposal failed:
    fix round 1, S4, retries that disposal on each sweep, as `after_job`."""
    run_id = new_run(home, CANARY_FIXTURE)
    long_ago = datetime.now(UTC) - LIMIT * 10
    write_job(home, run_id, record(job, state, started=long_ago, finished=long_ago))
    write_run_json(home, run_id, long_ago)
    with in_process(home) as (_, runner):
        runner.sweep()
    folder = run_folder(home, run_id)
    assert not (folder / "expired.json").exists()
    assert raw_files(home, run_id) == []
    deletion = read_json(folder / "raw_deletion.json")
    assert (deletion["job"], deletion["when"], deletion["verified_absent"]) == (
        job,
        "after_job",
        True,
    )


def test_apply_started_before_the_limit_stops_the_clock(home: Path, fake) -> None:
    """D47: only starting Apply stops the idle clock."""
    marks = fake("sleep")
    clock = Clock()
    run_id = new_run(home, CANARY_FIXTURE)
    now = datetime.now(UTC)
    write_job(home, run_id, record("inspect", "done", started=now, finished=now))
    with in_process(home, command=FAKE, clock=clock) as (client, runner):
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        wait_until((marks / "ready").exists)
        clock.offset = LIMIT * 2
        runner.sweep()
        assert len(raw_files(home, run_id)) == 1
        assert not (run_folder(home, run_id) / "expired.json").exists()
        client.request("POST", f"/runs/{run_id}/cancel")
        client.wait_for_job(run_id)


def test_a_raw_file_that_cannot_be_deleted_expires_the_run_with_raw_deleted_false(
    home: Path,
) -> None:
    run_id = new_run(home, CANARY_FIXTURE)
    raw = raw_files(home, run_id)[0]
    other = home.parent / "second-name.csv"
    os.link(raw, other)
    long_ago = datetime.now(UTC) - LIMIT * 2
    write_job(home, run_id, record("inspect", "done", started=long_ago, finished=long_ago))
    with in_process(home) as (client, _):
        assert_conflict(client.request("POST", f"/runs/{run_id}/apply"), serve.EXPIRED)
    folder = run_folder(home, run_id)
    assert raw.exists() and other.exists()
    assert read_json(folder / "expired.json")["raw_deleted"] is False
    deletion = read_json(folder / "raw_deletion.json")
    assert (deletion["verified_absent"], deletion["reason"]) == (False, "other_links")
    assert deletion["when"] == "idle_limit"


def test_the_sweep_logs_the_expiry_by_run_id_only(
    home: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    from prepgate_engine.logging_setup import setup_logging

    setup_logging()
    run_id = new_run(home, CANARY_FIXTURE)
    long_ago = datetime.now(UTC) - LIMIT * 2
    write_job(home, run_id, record("inspect", "done", started=long_ago, finished=long_ago))
    capfd.readouterr()
    with in_process(home):
        pass
    err = capfd.readouterr().err
    events = [json.loads(line) for line in err.splitlines()]
    expired = [e for e in events if e["event"] == "run_expired"]
    assert len(expired) == 1 and expired[0]["run_id"] == run_id
    assert expired[0]["raw_deleted"] is True and expired[0]["idle_limit_minutes"] == 120
    assert str(home) not in err
    assert_no_sentinels([err])


# --- 2. The child's process id ---


def test_job_json_holds_the_child_s_pid_while_running_and_null_after(home: Path, fake) -> None:
    marks = fake("sleep")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        started = client.request("POST", f"/runs/{run_id}/inspect").json
        assert set(started) == JOB_KEYS
        wait_until((marks / "ready").exists)
        wait_until(lambda: client.request("GET", f"/runs/{run_id}/job").json["pid"] is not None)
        running = client.request("GET", f"/runs/{run_id}/job").json
        pid = running["pid"]
        assert type(pid) is int and pid > 1
        assert os.getsid(pid) == pid, "the job's own session: it is the child"
        assert read_json(run_folder(home, run_id) / "job.json")["pid"] == pid
        client.request("POST", f"/runs/{run_id}/cancel")
        ended = client.wait_for_job(run_id)
    assert ended["state"] == "cancelled" and ended["pid"] is None
    assert read_json(run_folder(home, run_id) / "job.json")["pid"] is None


def stale_running(home: Path, run_id: str, pid: int | None, job: str = "inspect") -> None:
    started = datetime.now(UTC) - timedelta(minutes=3)
    write_job(home, run_id, record(job, "running", started=started, finished=None, pid=pid))


def dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def test_a_stale_job_whose_child_is_dead_is_failed_and_its_raw_file_disposed(home: Path) -> None:
    run_id = new_run(home, CANARY_FIXTURE)
    stale_running(home, run_id, dead_pid())
    with in_process(home) as (client, _):
        got = client.request("GET", f"/runs/{run_id}/job").json
    assert (got["state"], got["error_code"], got["pid"]) == ("failed", "INTERRUPTED", None)
    assert raw_files(home, run_id) == [], "rule 19: a failed job leaves no raw file"
    deletion = read_json(run_folder(home, run_id) / "raw_deletion.json")
    assert (deletion["job"], deletion["when"], deletion["verified_absent"]) == (
        "inspect",
        "after_job",
        True,
    )


def test_a_stale_job_from_a_server_before_2b_without_pid_keys_is_failed(home: Path) -> None:
    run_id = new_run(home, CANARY_FIXTURE)
    started = stamp(datetime.now(UTC))
    old = {"schema": 1, "job": "inspect", "state": "running", "error_code": None,
           "started_at": started, "finished_at": None}  # fmt: skip
    write_job(home, run_id, old)
    with in_process(home) as (client, _):
        got = client.request("GET", f"/runs/{run_id}/job").json
    assert set(got) == JOB_KEYS
    assert (got["state"], got["error_code"], got["pid"]) == ("failed", "INTERRUPTED", None)
    assert raw_files(home, run_id) == []


def test_a_record_written_before_2b_is_served_with_the_new_keys_as_null(home: Path) -> None:
    run_id = new_run(home)
    when = stamp(datetime.now(UTC))
    old = {"schema": 1, "job": "inspect", "state": "done", "error_code": None,
           "started_at": when, "finished_at": when}  # fmt: skip
    write_job(home, run_id, old)
    with in_process(home) as (client, _):
        got = client.request("GET", f"/runs/{run_id}/job")
    assert got.status == 200
    assert got.json == {**old, "step": None, "rows": None, "pid": None}


@contextlib.contextmanager
def orphan(home: Path, run_id: str, *, record_pid: bool = True):
    """A child left running by a server that died: it holds its job's lock, as the
    server's children do, in a session of its own. Not a child of the server under test."""
    lock = serve.job_lock_path(home, run_id)
    lock.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    process = subprocess.Popen(
        FAKE, pass_fds=(handle,), start_new_session=True, stderr=subprocess.DEVNULL
    )
    os.close(handle)
    stale_running(home, run_id, process.pid if record_pid else None)
    try:
        yield process
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


def test_a_stale_job_whose_child_lives_is_stopped_waited_for_then_disposed(
    home: Path, fake
) -> None:
    """Decision: SIGTERM the live child, which takes its own cancel path, wait for it to
    end, then fail the job and dispose of the raw file. The record says `running`, with
    the pid, until the child has ended."""
    marks = fake("slow_cancel")
    run_id = new_run(home, CANARY_FIXTURE)
    with orphan(home, run_id) as child:
        wait_until((marks / "ready").exists)
        with in_process(home) as (client, runner):
            during = client.request("GET", f"/runs/{run_id}/job").json
            assert during["state"] == "running", "the slow cancel keeps it running a while"
            assert during["pid"] == child.pid
            assert_conflict(client.request("POST", f"/runs/{run_id}/apply"), serve.JOB_RUNNING)
            assert_conflict(client.request("POST", f"/runs/{run_id}/sheets"), serve.JOB_RUNNING)
            runner.sweep()
            wait_until(lambda: client.request("GET", f"/runs/{run_id}/job").json["state"]
                       != "running")  # fmt: skip
            got = client.request("GET", f"/runs/{run_id}/job").json
        assert child.wait(timeout=10) == 130, "the child ended on its own cancel path"
    assert (marks / "disposed").exists(), "it was waited for, not killed"
    assert (got["state"], got["error_code"], got["pid"]) == ("failed", "INTERRUPTED", None)
    assert raw_files(home, run_id) == []
    assert read_json(run_folder(home, run_id) / "raw_deletion.json")["verified_absent"] is True


def test_a_live_child_with_no_recorded_pid_is_waited_for_and_never_signalled(
    home: Path, fake
) -> None:
    """The server died between starting the child and writing its pid. The lock says the
    child lives; with no pid there is nothing safe to signal, so the server waits."""
    marks = fake("brief")
    run_id = new_run(home, CANARY_FIXTURE)
    with orphan(home, run_id, record_pid=False) as child:
        with in_process(home) as (client, _):
            wait_until(lambda: client.request("GET", f"/runs/{run_id}/job").json["state"]
                       != "running")  # fmt: skip
            got = client.request("GET", f"/runs/{run_id}/job").json
        assert child.wait(timeout=10) == 0, "it ran to its own end"
    assert (marks / "ended").exists()
    assert (got["state"], got["error_code"]) == ("failed", "INTERRUPTED")
    assert raw_files(home, run_id) == []


def test_a_recorded_pid_now_used_by_another_process_is_never_signalled(home: Path) -> None:
    """Pid reuse: the job's lock is free, so the child is gone, whatever now has its pid."""
    stranger = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True
    )
    try:
        run_id = new_run(home, CANARY_FIXTURE)
        stale_running(home, run_id, stranger.pid)
        with in_process(home) as (client, _):
            got = client.request("GET", f"/runs/{run_id}/job").json
        assert (got["state"], got["error_code"]) == ("failed", "INTERRUPTED")
        time.sleep(0.3)
        assert stranger.poll() is None, "the other process was not signalled"
    finally:
        stranger.kill()
        stranger.wait()


def test_the_job_lock_is_gone_after_a_job_ends(home: Path, fake) -> None:
    fake("record")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        client.wait_for_job(run_id)
    assert not serve.job_lock_path(home, run_id).exists()
    assert not serve.job_lock_path(home, run_id).is_relative_to(run_folder(home, run_id))


# --- 3. step and rows ---


def test_job_json_follows_the_step_and_the_row_count(home: Path, fake) -> None:
    marks = fake("steps")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        started = client.request("POST", f"/runs/{run_id}/inspect").json
        assert (started["step"], started["rows"]) == (None, None)
        wait_until((marks / "ready").exists)
        wait_until(lambda: client.request("GET", f"/runs/{run_id}/job").json["step"]
                   == "detect_pii")  # fmt: skip
        running = client.request("GET", f"/runs/{run_id}/job").json
        assert running["rows"] == 7 and running["state"] == "running"
        client.request("POST", f"/runs/{run_id}/cancel")
        ended = client.wait_for_job(run_id)
    assert (ended["step"], ended["rows"], ended["pid"]) == (None, 7, None)


def test_a_step_the_engine_does_not_have_and_a_count_that_is_not_one_are_ignored(
    home: Path, fake
) -> None:
    marks = fake("odd_steps")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        wait_until((marks / "ready").exists)
        time.sleep(0.3)
        running = client.request("GET", f"/runs/{run_id}/job").json
        assert (running["step"], running["rows"]) == ("ingest", None)
        assert "zebediah" not in (run_folder(home, run_id) / "job.json").read_text()
        client.request("POST", f"/runs/{run_id}/cancel")
        client.wait_for_job(run_id)


def test_a_real_inspect_reports_its_row_count(home: Path, key_env: None) -> None:
    with in_process(home) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        done = client.wait_for_job(run_id)
    assert (done["state"], done["step"], done["rows"], done["pid"]) == ("done", None, 7, None)


@pytest.mark.parametrize(
    "change",
    [
        {"step": "zebediah_quixote"},
        {"step": 3},
        {"rows": -1},
        {"rows": True},
        {"rows": "7"},
        {"pid": 0},
        {"pid": 4321},  # a pid on a record that is not running
        {"pid": "4321"},
    ],
)
def test_a_job_json_with_new_keys_off_their_shape_is_not_served(home: Path, change: dict) -> None:
    run_id = new_run(home)
    when = datetime.now(UTC)
    write_job(home, run_id, {**record("inspect", "done", started=when, finished=when), **change})
    with in_process(home) as (client, _):
        reply = client.request("GET", f"/runs/{run_id}/job")
    assert reply.status == 500 and reply.json["error_code"] == "HTTP_INTERNAL_ERROR"


# --- 4. POST /runs/{run_id}/sheets ---


def upload(home: Path, name: str, data: bytes) -> str:
    source = home.parent / name
    source.write_bytes(data)
    return new_run(home, source)


def test_sheets_lists_a_workbook_s_worksheets_and_writes_sheets_json(home: Path) -> None:
    run_id = upload(home, "book.xlsx", workbook(("loans_oct", "notes")))
    with in_process(home) as (client, _):
        reply = client.request("POST", f"/runs/{run_id}/sheets")
    assert reply.status == 200, reply.body
    listed = [
        {"index": 1, "name": "loans_oct", "hidden": False},
        {"index": 2, "name": "notes", "hidden": False},
    ]
    assert reply.json == {"sheets": listed}
    folder = run_folder(home, run_id)
    assert read_json(folder / "sheets.json") == {"schema": 1, "sheets": listed}
    assert len(raw_files(home, run_id)) == 1, "the upload stays for Inspect"
    assert not (folder / "job.json").exists() and not (folder / "raw_deletion.json").exists()


def test_sheets_of_a_csv_is_an_empty_list(home: Path) -> None:
    run_id = new_run(home, CANARY_FIXTURE)
    with in_process(home) as (client, _):
        reply = client.request("POST", f"/runs/{run_id}/sheets")
    assert (reply.status, reply.json) == (200, {"sheets": []})
    assert read_json(run_folder(home, run_id) / "sheets.json") == {"schema": 1, "sheets": []}
    assert len(raw_files(home, run_id)) == 1


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("locked.xlsx", ole2(["Root Entry", "EncryptedPackage", "EncryptionInfo"]),
         "WORKBOOK_ENCRYPTED"),
        ("old.xls", ole2(["Root Entry", "Workbook"]), "UNSUPPORTED_FILE_TYPE"),
        ("empty.csv", b"", "FILE_EMPTY"),
    ],
)  # fmt: skip
def test_a_file_the_engine_refuses_is_422_and_leaves_nothing(
    home: Path, name: str, data: bytes, code: str
) -> None:
    run_id = upload(home, name, data)
    with in_process(home) as (client, _):
        reply = client.request("POST", f"/runs/{run_id}/sheets")
        assert reply.status == 422, reply.body
        assert reply.json == {"error_code": code, "message": MESSAGES[ErrorCode(code)]}
        folder = run_folder(home, run_id)
        assert raw_files(home, run_id) == []
        deletion = read_json(folder / "raw_deletion.json")
        assert set(deletion) == DELETION_KEYS
        assert (deletion["job"], deletion["when"]) == ("sheets", "after_job")
        assert deletion["verified_absent"] is True
        assert deletion["sha256"] == hashlib.sha256(data).hexdigest()
        job = read_json(folder / "job.json")
        assert set(job) == JOB_KEYS
        assert (job["job"], job["state"], job["error_code"]) == ("inspect", "failed", code)
        assert (job["step"], job["rows"], job["pid"]) == (None, None, None)
        assert job["finished_at"] is not None
        assert not (folder / "sheets.json").exists()
        # Nothing else can start.
        assert_conflict(client.request("POST", f"/runs/{run_id}/inspect"), serve.INSPECT_DONE)
        assert_conflict(client.request("POST", f"/runs/{run_id}/sheets"), serve.INSPECT_DONE)


def test_a_sheets_child_that_crashes_is_500_and_leaves_the_run(home: Path, fake) -> None:
    """Fix round 1, S6: only a file the engine refuses ends the run."""
    fake("crash")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        reply = client.request("POST", f"/runs/{run_id}/sheets")
        assert client.request("GET", "/health").status == 200
    assert reply.status == 500 and reply.json["error_code"] == "HTTP_INTERNAL_ERROR"
    assert len(raw_files(home, run_id)) == 1
    folder = run_folder(home, run_id)
    assert not (folder / "job.json").exists() and not (folder / "raw_deletion.json").exists()


def test_a_sheets_child_whose_output_is_not_the_cli_s_is_refused(home: Path, fake) -> None:
    """The fake prints the canary sentinels to stdout and exits 1. Nothing reaches the
    reply or a file."""
    fake("noisy_fail")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        reply = client.request("POST", f"/runs/{run_id}/sheets")
    assert reply.status == 500 and reply.json["error_code"] == "HTTP_INTERNAL_ERROR"
    folder = run_folder(home, run_id)
    assert not (folder / "job.json").exists(), "RAW_FILE_CHANGED is not a file refusal"
    assert_no_sentinels([reply.body, *folder.glob("*.json")])


def test_a_parameterised_refusal_gets_a_fixed_sentence_with_no_number() -> None:
    assert serve.sheets_sentence(ErrorCode.FILE_TOO_LARGE) == serve.REFUSED_FILE_SENTENCE
    assert "{" not in serve.REFUSED_FILE_SENTENCE and serve.REFUSED_FILE_SENTENCE.endswith(".")
    assert (
        serve.sheets_sentence(ErrorCode.WORKBOOK_ENCRYPTED)
        == MESSAGES[ErrorCode.WORKBOOK_ENCRYPTED]
    )


def test_sheets_is_refused_once_the_run_has_a_job(home: Path, fake) -> None:
    fake("record")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        client.wait_for_job(run_id)
        before = (run_folder(home, run_id) / "job.json").read_bytes()
        assert_conflict(client.request("POST", f"/runs/{run_id}/sheets"), serve.INSPECT_DONE)
        assert (run_folder(home, run_id) / "job.json").read_bytes() == before
        assert not (run_folder(home, run_id) / "sheets.json").exists()


def test_sheets_routes_methods_and_unknown_runs(home: Path) -> None:
    with in_process(home) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        reply = client.request("GET", f"/runs/{run_id}/sheets")
        assert reply.status == 405 and reply.json["error_code"] == "HTTP_METHOD_NOT_ALLOWED"
        unknown = client.request("POST", "/runs/0123456789abcdef0123456789abcdef/sheets")
        assert unknown.status == 404


def test_a_sheet_name_holding_a_sentinel_is_never_shown(home: Path) -> None:
    run_id = upload(home, "book.xlsx", workbook((SENTINELS["mobile"], "loans")))
    with in_process(home) as (client, _):
        reply = client.request("POST", f"/runs/{run_id}/sheets")
    assert reply.status == 200
    assert reply.json["sheets"][0] == {"index": 1, "name": "sheet_1", "hidden": False}
    assert_no_sentinels([reply.body, run_folder(home, run_id) / "sheets.json"])


def test_sheets_through_the_server_process_leaks_nothing(home: Path) -> None:
    """The canary: the sheets route, its files and the server's own log."""
    book = upload(home, "book.xlsx", workbook((SENTINELS["pan"], "loans")))
    locked = upload(home, "locked.xlsx", ole2(["Root Entry", "EncryptedPackage",
                                               "EncryptionInfo"]))  # fmt: skip
    canary = new_run(home, CANARY_FIXTURE)
    with server_process(home) as running:
        client = running.client
        for run_id in (book, locked, canary):
            client.request("POST", f"/runs/{run_id}/sheets")
        _, err, code = running.stop()
    assert code == 0
    files = [run_folder(home, r) / name for r in (book, locked, canary)
             for name in ("sheets.json", "job.json", "raw_deletion.json")
             if (run_folder(home, r) / name).exists()]  # fmt: skip
    assert len(files) >= 4
    assert_no_sentinels([*client.seen, *files, err])


# --- 5a. A log line each minute while shutdown waits for a signalled child ---


def test_shutdown_logs_a_line_each_interval_while_it_waits_for_a_signalled_child(
    home: Path, fake, capfd: pytest.CaptureFixture[str]
) -> None:
    from prepgate_engine.logging_setup import setup_logging

    marks = fake("slow_cancel")
    setup_logging()
    with in_process(home, command=FAKE) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        wait_until((marks / "ready").exists)
        capfd.readouterr()
        runner.shutdown(timeout=0.2, note_seconds=0.5)
    events = [json.loads(line) for line in capfd.readouterr().err.splitlines()]
    waiting = [e for e in events if e["event"] == "shutdown_waiting"]
    assert len(waiting) >= 2, events
    assert all(e["run_id"] == run_id and e["phase"] == "inspect" for e in waiting)
    assert [e["waited_seconds"] for e in waiting] == sorted(e["waited_seconds"] for e in waiting)


def test_shutdown_notes_each_minute_by_default() -> None:
    assert serve.NOTE_SECONDS == 60.0


# --- 5b. A SIGTERM in the finally of cancellable() or held() keeps the step's code ---


class _SignalOnRestore(sigterm._State):
    """Delivers SIGTERM's handler at the moment `field` is set back: inside the `finally`
    of `cancellable()` or `held()`, while the step's own error is on its way out."""

    def __init__(self, field: str, fire_when: object, *, armed: bool = True) -> None:
        self.__dict__["field"] = field
        self.__dict__["fire_when"] = fire_when
        self.__dict__["fired"] = False
        self.__dict__["armed"] = armed  # a test can arm it at the moment it wants

    def __setattr__(self, name: str, value: object) -> None:
        fires = name == self.field and value == self.fire_when
        if fires and self.armed and not self.fired:
            self.__dict__["fired"] = True
            if name == "holding":
                self.__dict__[name] = value
                sigterm._on_sigterm(signal.SIGTERM, None)
                return
            sigterm._on_sigterm(signal.SIGTERM, None)
        self.__dict__[name] = value


@pytest.mark.parametrize(("field", "fire_when"), [("cancellable", False), ("holding", 0)])
def test_a_sigterm_while_a_step_s_error_leaves_does_not_replace_its_code(
    monkeypatch: pytest.MonkeyPatch, field: str, fire_when: object
) -> None:
    state = _SignalOnRestore(field, fire_when)
    monkeypatch.setattr(sigterm, "_state", state)
    with (
        pytest.raises(EngineError) as raised,
        sigterm.watch(),
        sigterm.cancellable(),
        sigterm.held(),
    ):
        raise EngineError(ErrorCode.RAW_DELETE_FAILED)
    assert state.fired, "the signal came inside the finally"
    assert raised.value.code is ErrorCode.RAW_DELETE_FAILED
    assert state.pending is True, "the cancel is noted, not lost"


def test_a_deferred_sigterm_is_raised_at_the_next_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """A SIGTERM that came while an error left `held()` is not raised there, even when
    the step then handles that error itself. The next step boundary raises it."""
    monkeypatch.setattr(sigterm, "_state", _SignalOnRestore("holding", 0))
    with sigterm.watch(), sigterm.cancellable():
        try:
            with sigterm.held():
                raise ValueError
        except ValueError:
            pass
        assert sigterm._state.fired and sigterm._state.pending
        with pytest.raises(sigterm.Terminated):
            sigterm.checkpoint()


def test_the_pipeline_raises_a_deferred_cancel_before_the_next_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """An Inspect step handles an error that left its `held()` work, and the SIGTERM came
    as it left. The step finishes. The run stops as INTERRUPTED before the next step."""
    from apply_helpers import WORKSPACE, set_key, write_tape
    from prepgate_engine.context import Phase
    from prepgate_engine.steps import default_pipeline

    set_key(monkeypatch)
    source = write_tape(tmp_path / "in", CANARY_FIXTURE.read_text(encoding="utf-8"), "c.csv")
    ran: list[str] = []

    class SignalledWhileHandling:
        name, phase = "signalled_while_handling", Phase.INSPECT

        def run(self, ctx):
            sigterm._state.__dict__["armed"] = True
            try:
                with sigterm.held():
                    raise ValueError
            except ValueError:
                pass
            ran.append(self.name)
            return ctx

    class After:
        name, phase = "after_the_signal", Phase.INSPECT

        def run(self, ctx):
            ran.append(self.name)
            return ctx

    pipe = default_pipeline()
    pipe.insert_after("ingest", SignalledWhileHandling())
    pipe.insert_after("signalled_while_handling", After())
    monkeypatch.setattr(sigterm, "_state", _SignalOnRestore("holding", 0, armed=False))
    capfd.readouterr()
    code = cli.main(
        [
            "run",
            *("--input", str(source), "--out", str(tmp_path / "out")),
            *("--config", str(REPO_CONFIG), "--phase", "inspect", "--workspace", WORKSPACE),
            *("--as-of", "2026-10-31"),
        ],
        pipeline=pipe,
    )
    err = capfd.readouterr().err
    assert ran == ["signalled_while_handling"], "the step finished, the next did not start"
    assert code == 130 and "[INTERRUPTED]" in err.splitlines()[-1]


def test_a_cli_step_failure_with_a_sigterm_in_the_finally_keeps_its_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """End to end in the CLI: Apply's step fails, the SIGTERM comes as `cancellable()`
    hands the failure on. The run fails with the step's own code, not INTERRUPTED, and
    the raw file is still disposed of."""
    from apply_helpers import WORKSPACE, inspect, set_key, write_tape
    from prepgate_engine.context import Phase
    from prepgate_engine.steps import default_pipeline

    set_key(monkeypatch)
    source = write_tape(tmp_path / "in", CANARY_FIXTURE.read_text(encoding="utf-8"), "c.csv")
    out = tmp_path / "out"
    inspect(source, out)

    class Fails:
        name, phase = "fails_after_mask", Phase.APPLY

        def run(self, ctx):
            raise EngineError(ErrorCode.SHAPE_CHANGED)

    pipe = default_pipeline()
    pipe.insert_after("mask", Fails())
    monkeypatch.setattr(sigterm, "_state", _SignalOnRestore("cancellable", False))
    capfd.readouterr()
    code = cli.main(
        [
            "run",
            *("--input", str(source), "--out", str(out), "--config", str(REPO_CONFIG)),
            *("--phase", "apply", "--workspace", WORKSPACE, "--raw-retention", "delete"),
        ],
        pipeline=pipe,
    )
    err = capfd.readouterr().err
    assert code == 1, err[-300:]
    assert "[SHAPE_CHANGED]" in err.splitlines()[-1]
    assert not source.exists()


# --- 5c. verify-lineage and a disposal written after the manifest ---


def verify(path: Path, capfd: pytest.CaptureFixture[str]) -> tuple[int, str]:
    capfd.readouterr()
    code = cli.main(["verify-lineage", str(path)])
    return code, capfd.readouterr().out


def test_verify_lineage_accepts_an_idle_expired_bundle_and_reports_the_trailing_event(
    home: Path, key_env: None, capfd: pytest.CaptureFixture[str]
) -> None:
    clock = Clock()
    with in_process(home, clock=clock) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        assert client.wait_for_job(run_id)["state"] == "done"
        clock.offset = LIMIT * 2
        runner.sweep()
    path = run_folder(home, run_id) / "bundle" / "lineage.jsonl"
    events = read_events(path)
    manifest = read_json(path.parent / "manifest.json")
    assert len(events) == manifest["lineage_event_count"] + 1
    code, out = verify(path, capfd)
    assert code == 3, out  # fix round 1, B1: the chain holds, the tail is not anchored
    assert out.startswith(f"CHAIN OK {len(events)} events")
    assert f"MANIFEST OK {manifest['lineage_event_count']} events" in out
    assert "1 event after the manifest" in out
    assert "raw_file_deleted (idle_limit)" in out


def test_verify_lineage_accepts_a_failed_apply_bundle_and_reports_its_tail(
    home: Path, key_env: None, capfd: pytest.CaptureFixture[str]
) -> None:
    with in_process(home, command=[sys.executable, str(FAILING_CLI)]) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        assert client.wait_for_job(run_id)["state"] == "done"
        client.request("POST", f"/runs/{run_id}/apply")
        assert client.wait_for_job(run_id)["state"] == "failed"
    path = run_folder(home, run_id) / "bundle" / "lineage.jsonl"
    manifest = read_json(path.parent / "manifest.json")
    trailing = len(read_events(path)) - manifest["lineage_event_count"]
    assert trailing > 2
    code, out = verify(path, capfd)
    assert code == 3, out
    assert f"{trailing} events after the manifest" in out
    assert "a failed Apply" in out
    assert "raw_file_deleted (after_failure)" in out


def copy_bundle(path: Path, tmp_path: Path) -> Path:
    target = tmp_path / "copy"
    shutil.copytree(path.parent, target)
    return target / "lineage.jsonl"


def rewrite_tail(path: Path, keep: int, extra: list[dict]) -> None:
    """Keep the first `keep` lines and chain `extra` events after them, validly."""
    from prepgate_engine.lineage import LineageWriter

    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(lines[:keep]), encoding="utf-8")
    run_id = read_events(path)[0]["run_id"]
    writer = LineageWriter(path, run_id=run_id, config_hashes={})
    for event in extra:
        writer.emit(**event)


def test_verify_lineage_still_refuses_a_tail_that_is_not_a_disposal(
    home: Path, key_env: None, capfd: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    with in_process(home) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        assert client.wait_for_job(run_id)["state"] == "done"
    original = run_folder(home, run_id) / "bundle" / "lineage.jsonl"
    count = read_json(original.parent / "manifest.json")["lineage_event_count"]
    disposal = {"step": "raw_file", "operation": "raw_file_deleted",
                "parameters": {"when": "idle_limit"}}  # fmt: skip

    ending_elsewhere = copy_bundle(original, tmp_path / "a")
    rewrite_tail(ending_elsewhere, count, [disposal, {"step": "check", "operation": "x"}])
    code, out = verify(ending_elsewhere, capfd)
    assert code == 1 and out.startswith("BROKEN"), out

    completed = copy_bundle(original, tmp_path / "b")
    rewrite_tail(completed, count, [
        {"step": "runner", "operation": "phase_completed", "parameters": {"phase": "apply"}},
        disposal,
    ])  # fmt: skip
    code, out = verify(completed, capfd)
    assert code == 1 and out.startswith("BROKEN"), out

    cut_inside = copy_bundle(original, tmp_path / "c")
    rewrite_tail(cut_inside, count - 1, [disposal])
    code, out = verify(cut_inside, capfd)
    assert code == 1 and out.startswith("BROKEN"), out

    untouched = copy_bundle(original, tmp_path / "d")
    code, out = verify(untouched, capfd)
    assert code == 0 and "after the manifest" not in out, out


# --- Slice 6 (D75): the sample files beside `runs/` ---


def test_the_store_checks_the_sweep_and_a_run_s_deletion_leave_the_samples_alone(
    home: Path, key_env: None
) -> None:
    """`./prepgate` keeps two sample files in `<home>/samples`. They are nobody's upload: no
    start, sweep, expiry or run deletion moves, changes or removes them, however old they
    are. A half-made set beside them is not the engine's either."""
    samples = home / "samples"
    samples.mkdir()
    half = home / "samples.making.77"
    half.mkdir()
    (samples / "nbfc_retail_100k.csv").write_bytes(CANARY_FIXTURE.read_bytes())
    (samples / "nbfc_retail_100k.manifest.json").write_text("{}", encoding="utf-8")
    (half / "nbfc_retail_100k.csv").write_text("half", encoding="utf-8")
    old = (datetime.now(UTC) - timedelta(days=30)).timestamp()

    def seen() -> dict[str, tuple[bytes, float]]:
        return {
            str(path.relative_to(home)): (path.read_bytes(), path.stat().st_mtime)
            for folder in (samples, half)
            for path in sorted(folder.iterdir())
        }

    for folder in (samples, half):
        for path in folder.iterdir():
            os.utime(path, (old, old))
    before = seen()
    assert len(before) == 3

    clock = Clock()
    with in_process(home, clock=clock) as (client, runner):
        run_id = new_run(home, samples / "nbfc_retail_100k.csv", INPUTS)
        write_run_json(home, run_id, clock())
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        assert client.wait_for_job(run_id)["state"] == "done"
        clock.offset = timedelta(days=30)
        runner.sweep()
        assert raw_files(home, run_id) == []
        assert client.request("DELETE", f"/runs/{run_id}").status in (200, 202)
        wait_until(lambda: not run_folder(home, run_id).exists())
        runner.sweep()
    with in_process(home, clock=clock):
        pass
    assert seen() == before
