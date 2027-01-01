# SPDX-License-Identifier: Apache-2.0
"""Slice 5b, part C: `DELETE /runs/{run_id}` (D71, D73, AC 29). Synthetic data only.

1. The route: what it takes, what it answers, what it leaves on disk.
2. The record of D73, and the raw file's facts carried over.
3. Links are never followed.
4. Refusals: a job, a child of an earlier server, the sweep or the sheets route at work.
5. A file that cannot be deleted, and the retry.
6. A crash at each point, finished by the next start.
7. Races: each other route that found the run just before it went.
8. The canary: no name and no value in the record, a reply or the log.
"""

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from canary.sentinels import CANARY_FIXTURE, SENTINELS, assert_no_sentinels
from prepgate_engine import run_delete, serve
from prepgate_engine.lineage import LineageWriter
from serve_helpers import (
    FAKE_CHILD,
    child_env,
    in_process,
    new_run,
    run_folder,
    server_process,
)

FAKE = [sys.executable, str(FAKE_CHILD)]
CRASHING = (sys.executable, str(Path(__file__).parent / "serve_delete_crash.py"))
INPUTS = {"as_of_date": "2026-10-31", "dataset_name": "Canary tape", "synthetic": True}
RECORD_KEYS = {
    "schema",
    "run_id",
    "state",
    "requested_at",
    "finished_at",
    "verified_absent",
    "raw_file",
}
RAW_KEYS = {"sha256", "size_bytes", "deleted_at", "verified_absent"}
RAW_SHA = hashlib.sha256(CANARY_FIXTURE.read_bytes()).hexdigest()
RAW_SIZE = CANARY_FIXTURE.stat().st_size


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


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def wait_until(check, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.02)
    raise AssertionError("the condition did not hold in time")


def write_job(home: Path, run_id: str, job: str, state: str, **rest: object) -> None:
    ended = None if state == "running" else now()
    data = {
        **{"schema": 1, "job": job, "state": state, "error_code": None, "started_at": now()},
        **{"finished_at": ended, "step": None, "rows": None, "pid": None, **rest},
    }
    (run_folder(home, run_id) / "job.json").write_text(json.dumps(data), encoding="utf-8")


def a_run(home: Path, job: str | None = "inspect", state: str = "done", raw: bool = True) -> str:
    """A run with a raw file, a bundle of two files and the records the web app writes."""
    run_id = new_run(home, CANARY_FIXTURE if raw else None, INPUTS)
    folder = run_folder(home, run_id)
    meta = {"schema": 1, "run_id": run_id, "created_at": now(), "dataset_name": "Canary tape"}
    (folder / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    (folder / "bundle").mkdir()
    (folder / "bundle" / "columns.json").write_text("{}", encoding="utf-8")
    (folder / "bundle" / "dataset.parquet").write_bytes(b"synthetic")
    if job is not None:
        write_job(home, run_id, job, state)
    return run_id


def a_lineage(home: Path, run_id: str, *events: tuple[str, dict]) -> Path:
    path = run_folder(home, run_id) / "bundle" / "lineage.jsonl"
    writer = LineageWriter(path, run_id=run_id, config_hashes={})
    for operation, parameters in events:
        writer.emit(step="raw_file", operation=operation, parameters=parameters)
    return path


def deleted_event(sha: str = "a" * 64, size: int = 7, at: str = "2026-12-26T10:00:00+00:00"):
    return "raw_file_deleted", {
        **{"sha256": sha, "size_bytes": size, "verified_absent": True, "when": "end_of_apply"},
        **{"retention": "delete", "deleted_at": at},
    }


def record_of(home: Path, run_id: str) -> dict:
    return json.loads((home / "deleted-runs" / f"{run_id}.json").read_text(encoding="utf-8"))


def traces(home: Path, run_id: str) -> list[str]:
    """Every path under the home that names the run, but its D73 record."""
    found = [path.relative_to(home).as_posix() for path in home.rglob("*")]
    return sorted(p for p in found if run_id in p and p != f"deleted-runs/{run_id}.json")


def tree(folder: Path) -> dict[str, bytes | str]:
    out: dict[str, bytes | str] = {}
    for path in sorted(folder.rglob("*")):
        key = path.relative_to(folder).as_posix()
        out[key] = path.read_bytes() if path.is_file() and not path.is_symlink() else "-"
    return out


def assert_refused(reply, refusal: serve.Refusal) -> None:
    assert reply.status == refusal.status, reply.body
    assert reply.json == {"error_code": refusal.code, "message": refusal.message}


def assert_deleted(home: Path, run_id: str) -> dict:
    record = record_of(home, run_id)
    assert set(record) == RECORD_KEYS
    assert (record["schema"], record["run_id"]) == (1, run_id)
    assert (record["state"], record["verified_absent"]) == ("deleted", True)
    assert record["finished_at"] is not None
    assert traces(home, run_id) == []
    return record


# --- 1. The route ---


def test_a_run_is_deleted_whole_and_only_its_record_stays(home: Path) -> None:
    with in_process(home) as (client, _):
        run_id, other = a_run(home), a_run(home)
        kept = tree(run_folder(home, other))
        reply = client.request("DELETE", f"/runs/{run_id}")
        assert reply.status == 200, reply.body
        record = assert_deleted(home, run_id)
        assert reply.json == record
        assert set(record["raw_file"]) == RAW_KEYS
        assert (record["raw_file"]["sha256"], record["raw_file"]["size_bytes"]) == (
            RAW_SHA,
            RAW_SIZE,
        )
        assert record["raw_file"]["verified_absent"] is True
        assert record["raw_file"]["deleted_at"] is not None
        assert tree(run_folder(home, other)) == kept, "the other run is as it was"
        # Gone for every other route, and for a second delete.
        assert client.request("GET", f"/runs/{run_id}/job").status == 404
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 404
        assert client.request("DELETE", f"/runs/{run_id}").status == 404


def test_the_route_takes_delete_only_and_a_run_id_only(home: Path) -> None:
    with in_process(home) as (client, _):
        run_id = a_run(home)
        before = tree(run_folder(home, run_id))
        for method in ("GET", "POST", "PUT", "PATCH", "OPTIONS"):
            assert_refused(client.request(method, f"/runs/{run_id}"), serve.METHOD)
        assert_refused(client.request("DELETE", f"/runs/{'f' * 32}"), serve.RUN_NOT_FOUND)
        for path in (f"/runs/{run_id.upper()}", f"/runs/{run_id}/", "/runs/", f"/runs/{run_id}x"):
            assert_refused(client.request("DELETE", path), serve.NOT_FOUND)
        assert_refused(
            client.request("DELETE", f"/runs/{run_id}", origin="http://evil.example"),
            serve.FORBIDDEN,
        )
        assert_refused(
            client.request("DELETE", f"/runs/{run_id}", headers={"Sec-Fetch-Site": "cross-site"}),
            serve.FORBIDDEN,
        )
        assert tree(run_folder(home, run_id)) == before


STATES = {
    "no job": (None, ""),
    "inspect done": ("inspect", "done"),
    "inspect failed": ("inspect", "failed"),
    "inspect cancelled": ("inspect", "cancelled"),
    "apply done": ("apply", "done"),
    "apply failed": ("apply", "failed"),
}


@pytest.mark.parametrize("state", [*STATES, "expired", "unreadable job", "job is a link"])
@pytest.mark.parametrize("raw", [True, False])
def test_a_run_is_deleted_in_every_state_but_running(home: Path, state: str, raw: bool) -> None:
    with in_process(home) as (client, _):
        job, last = STATES.get(state, ("inspect", "done"))
        run_id = a_run(home, job, last, raw=raw)
        folder = run_folder(home, run_id)
        if state == "expired":
            expired = {"schema": 1, "expired_at": now(), "idle_limit_minutes": 120}
            (folder / "expired.json").write_text(json.dumps({**expired, "raw_deleted": True}))
        if state == "unreadable job":
            (folder / "job.json").write_text("{not json", encoding="utf-8")
        if state == "job is a link":
            (folder / "job.json").unlink()
            (folder / "job.json").symlink_to("run.json")
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
        assert (assert_deleted(home, run_id)["raw_file"] is None) is not raw


def test_a_leftover_job_lock_goes_with_the_run(home: Path) -> None:
    with in_process(home) as (client, _):
        run_id = a_run(home)
        serve.job_lock_path(home, run_id).touch()
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
        assert_deleted(home, run_id)


# --- 2. The raw file's facts, carried over ---


def carried(home: Path, run_id: str) -> object:
    with in_process(home) as (client, _):
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
    return assert_deleted(home, run_id)["raw_file"]


def test_the_facts_come_from_the_lineage_after_an_apply(home: Path) -> None:
    run_id = a_run(home, "apply", "done", raw=False)
    kept = ("raw_file_not_deleted", {"reason": "delete_failed", "retention": "delete"})
    path = a_lineage(home, run_id, kept, deleted_event())
    # The pack's events follow the deletion: it is not the last line.
    LineageWriter(path, run_id=run_id, config_hashes={}).emit(
        step="pack", operation="pack_written", parameters={"pages": 3}
    )
    assert carried(home, run_id) == {
        "sha256": "a" * 64,
        "size_bytes": 7,
        "deleted_at": "2026-12-26T10:00:00+00:00",
        "verified_absent": True,
    }


@pytest.mark.parametrize("break_it", ["not_json", "first_line_cut"])
def test_the_facts_come_from_raw_deletion_json_when_the_lineage_cannot_say(
    home: Path, break_it: str
) -> None:
    run_id = a_run(home, "inspect", "failed", raw=False)
    lineage = a_lineage(home, run_id, deleted_event("d" * 64), deleted_event("b" * 64))
    if break_it == "not_json":
        lineage.write_bytes(b"{broken\n")
    else:  # every line still reads as an event, but the chain does not hold
        lineage.write_bytes(b"".join(lineage.read_bytes().splitlines(keepends=True)[1:]))
    deletion = {
        **{"schema": 1, "job": "inspect", "when": "after_job", "deleted_at": now()},
        **{"sha256": "c" * 64, "size_bytes": 9, "verified_absent": True, "reason": None},
    }
    (run_folder(home, run_id) / "raw_deletion.json").write_text(json.dumps(deletion))
    facts = carried(home, run_id)
    assert isinstance(facts, dict)
    assert (facts["sha256"], facts["size_bytes"]) == ("c" * 64, 9)


def test_more_than_one_raw_file_carries_no_single_hash(home: Path) -> None:
    run_id = a_run(home)
    (run_folder(home, run_id) / "raw" / "second.csv").write_bytes(b"loan_id\n")
    facts = carried(home, run_id)
    assert isinstance(facts, dict) and set(facts) == RAW_KEYS
    assert (facts["sha256"], facts["size_bytes"], facts["verified_absent"]) == (None, None, True)


@pytest.mark.parametrize(
    "body", ["[]", "{}", '{"verified_absent": true, "sha256": "zz", "size_bytes": -1}', "{"]
)
def test_a_record_of_the_run_off_its_shape_carries_nothing(home: Path, body: str) -> None:
    run_id = a_run(home, "inspect", "failed", raw=False)
    (run_folder(home, run_id) / "raw_deletion.json").write_text(body, encoding="utf-8")
    assert carried(home, run_id) is None


def test_a_raw_file_with_a_second_name_is_not_said_deleted(home: Path, tmp_path: Path) -> None:
    """Deleting one name of a hard-linked file does not remove its contents. The run
    goes, the other name is not touched, and the record does not say the file is gone."""
    run_id = a_run(home)
    raw = next((run_folder(home, run_id) / "raw").iterdir())
    outside = tmp_path / "second-name.csv"
    os.link(raw, outside)
    assert carried(home, run_id) == {
        **{"sha256": None, "size_bytes": None, "deleted_at": None, "verified_absent": False},
    }
    assert outside.read_bytes() == CANARY_FIXTURE.read_bytes()


# --- 3. Links ---


def test_a_link_in_the_run_is_unlinked_and_its_target_untouched(home: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    (outside / "deep").mkdir(parents=True)
    (outside / "keep.txt").write_text("synthetic", encoding="utf-8")
    (outside / "deep" / "keep.txt").write_text("synthetic", encoding="utf-8")
    before = tree(outside)
    with in_process(home) as (client, _):
        run_id, other = a_run(home), a_run(home)
        folder = run_folder(home, run_id)
        (folder / "bundle" / "to-a-folder").symlink_to(outside, target_is_directory=True)
        (folder / "bundle" / "to-a-file").symlink_to(outside / "keep.txt")
        (folder / "raw" / "to-a-file").symlink_to(outside / "keep.txt")
        (folder / "dangling").symlink_to(outside / "none")
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
        assert_deleted(home, run_id)
        # raw/ itself a link to a folder outside.
        shutil.rmtree(run_folder(home, other) / "raw")
        (run_folder(home, other) / "raw").symlink_to(outside, target_is_directory=True)
        assert client.request("DELETE", f"/runs/{other}").status == 200
        assert assert_deleted(home, other)["raw_file"] is None
    assert tree(outside) == before


def test_a_link_in_place_of_a_run_is_no_run(home: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("synthetic", encoding="utf-8")
    with in_process(home) as (client, _):
        (home / "runs" / ("e" * 32)).symlink_to(outside, target_is_directory=True)
        assert_refused(client.request("DELETE", f"/runs/{'e' * 32}"), serve.RUN_NOT_FOUND)
    assert (outside / "keep.txt").is_file()


def test_the_removal_never_follows_a_link_on_this_system() -> None:
    assert shutil.rmtree.avoids_symlink_attacks


# --- 4. Refusals ---


def test_a_run_with_a_job_running_is_refused_and_untouched(home: Path, fake) -> None:
    marks = fake("sleep")
    with in_process(home, command=FAKE) as (client, _):
        run_id = a_run(home, None)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        wait_until((marks / "ready").exists)
        # The server's last write of job.json has its step in it, and its temporary file is
        # gone. Until then the folder still changes by itself.
        folder = run_folder(home, run_id)
        wait_until(
            lambda: (
                (job := json.loads((folder / "job.json").read_bytes()))["step"] is not None
                and job["pid"] is not None
                and not any(folder.glob(".*.tmp"))
            )
        )
        before = tree(folder)
        assert_refused(client.request("DELETE", f"/runs/{run_id}"), serve.DELETE_JOB_RUNNING)
        assert tree(run_folder(home, run_id)) == before
        assert not (home / "deleted-runs" / f"{run_id}.json").exists()
        # Cancelled, it can go.
        assert client.request("POST", f"/runs/{run_id}/cancel").status == 202
        assert client.wait_for_job(run_id)["state"] == "cancelled"
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
        assert_deleted(home, run_id)


@pytest.mark.parametrize("job", ["running", "unreadable"])
def test_a_live_child_of_an_earlier_server_refuses_the_delete(home: Path, job: str) -> None:
    """Its lock says it lives, whatever job.json says. An unreadable job.json is not
    recovered at the start, so the lock itself is what the delete goes by."""
    run_id = a_run(home)
    if job == "running":
        write_job(home, run_id, "inspect", "running")
    else:
        (run_folder(home, run_id) / "job.json").write_text("{", encoding="utf-8")
    lock = serve.job_lock_path(home, run_id)
    lock.parent.mkdir()
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import fcntl,sys,time;h=open(sys.argv[1],'w');fcntl.flock(h,fcntl.LOCK_EX);"
            "print('held',flush=True);time.sleep(120)",
            str(lock),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None and child.stdout.readline() == "held\n"
        with in_process(home) as (client, _):
            before = tree(run_folder(home, run_id))
            assert_refused(client.request("DELETE", f"/runs/{run_id}"), serve.DELETE_JOB_RUNNING)
            assert tree(run_folder(home, run_id)) == before
            child.kill()
            child.wait()
            wait_until(lambda: client.request("DELETE", f"/runs/{run_id}").status == 200)
            assert_deleted(home, run_id)
    finally:
        child.kill()
        child.wait()
        child.stdout.close()


@contextlib.contextmanager
def held_in(monkeypatch: pytest.MonkeyPatch, owner: object, name: str):
    """Hold every call of `owner.name` until released, and say when one is inside."""
    inside, release = threading.Event(), threading.Event()
    real = getattr(owner, name)

    def wait(*args, **options):
        inside.set()
        assert release.wait(60)
        return real(*args, **options)

    monkeypatch.setattr(owner, name, wait)
    try:
        yield inside, release
    finally:
        release.set()


def test_the_sheets_route_or_the_sweep_at_work_refuses_the_delete(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [timedelta(0)]
    with in_process(home, clock=lambda: datetime.now(UTC) + clock[0]) as (client, runner):
        for work, seat in (("sheets", "_list_sheets"), ("sweep", "_carry_out")):
            run_id = a_run(home, None if work == "sheets" else "inspect")
            with monkeypatch.context() as patch, held_in(patch, runner, seat) as (inside, release):
                clock[0] = timedelta(hours=3) if work == "sweep" else timedelta(0)
                call = (
                    runner.sweep
                    if work == "sweep"
                    else lambda run_id=run_id: client.request("POST", f"/runs/{run_id}/sheets")
                )
                thread = threading.Thread(target=call)
                thread.start()
                assert inside.wait(30)
                before = tree(run_folder(home, run_id))
                reply = client.request("DELETE", f"/runs/{run_id}")
                assert_refused(reply, serve.DELETE_BUSY)
                assert tree(run_folder(home, run_id)) == before
                release.set()
                thread.join(60)
            assert client.request("DELETE", f"/runs/{run_id}").status == 200
            assert_deleted(home, run_id)


# --- 5. A file that cannot be deleted ---


@contextlib.contextmanager
def locked_folder(folder: Path):
    """Nothing in `folder` can be unlinked. A real refusal by the system, not a fake."""
    folder.chmod(0o500)
    try:
        yield
    finally:
        for name in ("runs", "deleting"):
            for path in folder.parents[2].glob(f"{name}/*/{folder.name}"):
                path.chmod(0o700)


def test_a_file_that_cannot_be_deleted_is_said_and_tried_again(home: Path) -> None:
    with in_process(home) as (client, runner):
        run_id = a_run(home, "apply", "done", raw=False)
        a_lineage(home, run_id, deleted_event())
        with locked_folder(run_folder(home, run_id) / "bundle"):
            reply = client.request("DELETE", f"/runs/{run_id}")
            assert_refused(reply, serve.DELETE_UNFINISHED)
            record = record_of(home, run_id)
            assert set(record) == RECORD_KEYS
            assert (record["state"], record["verified_absent"]) == ("not_finished", False)
            assert record["finished_at"] is None
            assert record["raw_file"]["sha256"] == "a" * 64, "carried over before the lineage goes"
            # It is no run any more, for any route.
            assert not run_folder(home, run_id).exists()
            assert client.request("GET", f"/runs/{run_id}/job").status == 404
            # A retry that fails changes nothing it said.
            runner.finish_deletes()
            assert record_of(home, run_id)["state"] == "not_finished"
        runner.finish_deletes()
        assert assert_deleted(home, run_id)["raw_file"]["sha256"] == "a" * 64


def test_the_minute_sweep_and_a_second_press_both_try_again(home: Path) -> None:
    with in_process(home, sweep_seconds=0.1) as (client, _):
        run_id = a_run(home)
        with locked_folder(run_folder(home, run_id) / "bundle"):
            assert client.request("DELETE", f"/runs/{run_id}").status == 500
        wait_until(lambda: record_of(home, run_id)["state"] == "deleted")
        assert_deleted(home, run_id)
    with in_process(home) as (client, _):
        run_id = a_run(home)
        with locked_folder(run_folder(home, run_id) / "bundle"):
            assert client.request("DELETE", f"/runs/{run_id}").status == 500
        reply = client.request("DELETE", f"/runs/{run_id}")
        assert (reply.status, reply.json["state"]) == (200, "deleted")
        assert_deleted(home, run_id)


def test_a_restart_finishes_a_delete_that_could_not_finish(home: Path) -> None:
    with in_process(home) as (client, _):
        run_id = a_run(home)
        with locked_folder(run_folder(home, run_id) / "bundle"):
            assert client.request("DELETE", f"/runs/{run_id}").status == 500
    with in_process(home):
        assert assert_deleted(home, run_id)["raw_file"]["sha256"] == RAW_SHA


def test_a_run_whose_delete_has_begun_takes_nothing_else(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run folder could not be moved out: it is still under `runs/`, and the delete
    is on record. Nothing may start on it, and the sweep leaves it alone."""
    clock = [timedelta(0)]
    with in_process(home, clock=lambda: datetime.now(UTC) + clock[0]) as (client, runner):
        run_id = a_run(home, None)
        inspected = a_run(home)  # with its raw file gone, the sweep would mark it expired
        with monkeypatch.context() as patch:

            def refuse(*args: object) -> None:
                raise OSError

            patch.setattr(run_delete, "set_aside", refuse)
            for each in (run_id, inspected):
                assert_refused(client.request("DELETE", f"/runs/{each}"), serve.DELETE_UNFINISHED)
            assert run_folder(home, run_id).is_dir()
            for method, route in (
                *(("POST", "inspect"), ("POST", "apply"), ("POST", "sheets")),
                *(("PUT", "review"), ("GET", "review")),
            ):
                reply = client.request(method, f"/runs/{run_id}/{route}", body=b"{}")
                assert_refused(reply, serve.RUN_DELETING)
            clock[0] = timedelta(hours=3)
            runner.sweep()
            for each in (run_id, inspected):
                assert not (run_folder(home, each) / "expired.json").exists()
        runner.finish_deletes()
        assert_deleted(home, inspected)
        assert assert_deleted(home, run_id)["raw_file"]["sha256"] == RAW_SHA


# --- 6. A crash at each point (AC 29) ---

POINTS = [
    "write_record:before:1",  # nothing done yet: the run is whole
    "write_record:after:1",
    "_dispose_raw:before:1",
    "_dispose_raw:after:1",
    "write_record:before:2",
    "write_record:after:2",
    "set_aside:before:1",
    "set_aside:after:1",
    "unlink:before:1",
    "unlink:after:1",
    "unlink:after:3",
    "remove_tree:after:1",
    "write_record:before:3",
    "write_record:after:3",
]


@pytest.mark.parametrize("point", POINTS)
def test_a_crash_anywhere_is_finished_by_the_next_start(home: Path, point: str) -> None:
    run_id = a_run(home)
    a_lineage(home, run_id, ("raw_file_not_deleted", {"reason": "local_run", "retention": "keep"}))
    env = child_env({"DELETE_CRASH_AT": point})
    with server_process(home, env=env, launcher=CRASHING) as server:
        with contextlib.suppress(OSError):
            server.client.request("DELETE", f"/runs/{run_id}")
        assert server.process.wait(30) == 9, "it did die at this point"
    begun = (home / "deleted-runs" / f"{run_id}.json").exists()
    assert begun is (point != "write_record:before:1")
    # At no point is a run half deleted under `runs/`: its bundle is whole or not there.
    if run_folder(home, run_id).exists():
        names = {path.name for path in (run_folder(home, run_id) / "bundle").iterdir()}
        assert names == {"columns.json", "dataset.parquet", "lineage.jsonl"}
    with server_process(home) as server:
        if not begun:
            assert server.client.request("DELETE", f"/runs/{run_id}").status == 200
        _, log, code = server.stop()
    assert code == 0
    record = assert_deleted(home, run_id)
    raw = record["raw_file"]
    assert (raw["sha256"], raw["size_bytes"], raw["verified_absent"]) == (RAW_SHA, RAW_SIZE, True)
    assert list((home / "deleting").iterdir()) == []
    assert_no_sentinels([log])


def test_a_folder_set_aside_with_no_record_is_finished_too(home: Path) -> None:
    run_id = a_run(home)
    (home / "deleting").mkdir()
    run_folder(home, run_id).rename(home / "deleting" / run_id)
    with in_process(home):
        assert_deleted(home, run_id)


# --- 7. Races ---


@pytest.mark.parametrize("times", range(5))
def test_two_deletes_at_once_give_one_answer_and_one_refusal(home: Path, times: int) -> None:
    with in_process(home) as (client, _):
        run_id = a_run(home)
        gate = threading.Barrier(4)
        replies = []

        def press() -> None:
            gate.wait()
            replies.append(client.request("DELETE", f"/runs/{run_id}"))

        threads = [threading.Thread(target=press) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        statuses = sorted(reply.status for reply in replies)
        assert statuses[0] == 200 and set(statuses[1:]) <= {404, 409}, statuses
        assert_deleted(home, run_id)


@pytest.mark.parametrize("times", range(5))
@pytest.mark.parametrize("route", ["inspect", "sheets"])
def test_a_delete_and_a_start_at_once_give_one_winner(
    home: Path, fake, route: str, times: int
) -> None:
    fake("sleep" if route == "inspect" else "brief")
    with in_process(home, command=FAKE) as (client, _):
        run_id = a_run(home, None)
        gate = threading.Barrier(2)
        answers = {}

        def press(name: str, method: str, path: str) -> None:
            gate.wait()
            answers[name] = client.request(method, path)

        threads = [
            threading.Thread(target=press, args=("delete", "DELETE", f"/runs/{run_id}")),
            threading.Thread(target=press, args=("start", "POST", f"/runs/{run_id}/{route}")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        if answers["delete"].status == 200:
            assert answers["start"].status in {404, 409}
            assert_deleted(home, run_id)
        else:
            assert answers["delete"].status == 409
            assert run_folder(home, run_id).is_dir()
            assert not (home / "deleted-runs" / f"{run_id}.json").exists()


LATE = {
    "inspect": ("POST", "inspect", None),
    "apply": ("POST", "apply", "inspect"),
    "sheets": ("POST", "sheets", None),
    "save": ("PUT", "review", "inspect"),
    "read": ("GET", "review", "inspect"),
    "cancel": ("POST", "cancel", None),
}


@pytest.mark.parametrize("late", LATE)
def test_a_route_that_found_the_run_just_before_it_went_makes_nothing_again(
    home: Path, monkeypatch: pytest.MonkeyPatch, late: str
) -> None:
    """The route looked the folder up, then the delete ran whole. It must refuse, and
    must not make the folder again by writing into it."""
    method, route, job = LATE[late]
    with in_process(home) as (client, runner):
        run_id = a_run(home, job)
        real = runner._folder

        def found_then_deleted(name: str) -> Path:
            folder = real(name)
            monkeypatch.setattr(runner, "_folder", real)
            assert client.request("DELETE", f"/runs/{run_id}").status == 200
            return folder

        monkeypatch.setattr(runner, "_folder", found_then_deleted)
        reply = client.request(method, f"/runs/{run_id}/{route}", body=b"{}")
        expected = serve.NO_JOB_RUNNING if late == "cancel" else serve.RUN_NOT_FOUND
        assert_refused(reply, expected)
        assert_deleted(home, run_id)


def test_a_save_that_was_checking_the_draft_when_the_run_went_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with in_process(home) as (client, runner):
        run_id = a_run(home)

        def deleted_meanwhile(folder: Path) -> object:
            assert client.request("DELETE", f"/runs/{run_id}").status == 200
            raise serve._ReviewUnreadable

        monkeypatch.setattr(runner, "_recorded", deleted_meanwhile)
        for method in ("PUT", "GET"):
            reply = client.request(method, f"/runs/{run_id}/review", body=b"{}")
            assert_refused(reply, serve.RUN_NOT_FOUND)
        assert_deleted(home, run_id)


def test_the_sweep_that_found_the_run_just_before_it_went_makes_nothing_again(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    later = timedelta(hours=3)
    with in_process(home) as (client, runner):
        run_id = a_run(home)
        real = runner.run_folder

        def found_then_deleted(name: str) -> Path | None:
            folder = real(name)
            monkeypatch.setattr(runner, "run_folder", real)
            assert client.request("DELETE", f"/runs/{run_id}").status == 200
            return folder

        monkeypatch.setattr(runner, "run_folder", found_then_deleted)
        runner._sweep_run(run_id, datetime.now(UTC) + later, timedelta(minutes=1))
        assert_deleted(home, run_id)


def test_shutdown_waits_for_a_delete_and_a_delete_after_it_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with in_process(home) as (client, runner):
        run_id, other = a_run(home), a_run(home)
        with held_in(monkeypatch, run_delete, "remove_tree") as (inside, release):
            replies = []
            press = threading.Thread(
                target=lambda: replies.append(client.request("DELETE", f"/runs/{run_id}"))
            )
            press.start()
            assert inside.wait(30)
            stop = threading.Thread(target=runner.shutdown)
            stop.start()
            wait_until(lambda: runner._closed)
            assert_refused(client.request("DELETE", f"/runs/{other}"), serve.DELETE_STOPPING)
            stop.join(0.5)
            assert stop.is_alive(), "it waits for the delete to end"
            release.set()
            stop.join(60)
            press.join(60)
        assert not stop.is_alive() and replies[0].status == 200
        assert_deleted(home, run_id)
        assert run_folder(home, other).is_dir()


# --- 8. The canary ---


def test_no_name_and_no_value_reaches_the_record_a_reply_or_the_log(home: Path) -> None:
    named = home / f"{SENTINELS['pan']}.csv"
    named.write_bytes(CANARY_FIXTURE.read_bytes())
    run_id = new_run(home, named, {**INPUTS, "dataset_name": SENTINELS["name"]})
    named.unlink()
    with server_process(home) as server:
        assert server.client.request("POST", f"/runs/{run_id}/inspect").status == 202
        assert server.client.wait_for_job(run_id)["state"] == "done"
        reply = server.client.request("DELETE", f"/runs/{run_id}")
        assert reply.status == 200
        out, log, code = server.stop()
    assert code == 0
    record = (home / "deleted-runs" / f"{run_id}.json").read_text(encoding="utf-8")
    assert assert_deleted(home, run_id)["raw_file"]["sha256"] == RAW_SHA
    assert_no_sentinels([out, log, record, *server.client.seen, home])
    assert ".csv" not in log + record and str(home) not in log + record
    events = [json.loads(line) for line in log.splitlines() if line.startswith("{")]
    assert [e["run_id"] for e in events if e.get("event") == "run_deleted"] == [run_id]
