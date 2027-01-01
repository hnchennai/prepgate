# SPDX-License-Identifier: Apache-2.0
"""Slice 5b, fix round 2, the engine's items. Synthetic data only.

1. A job that ended while the disk was full, and jobs the sweep must never touch (item 1).
2. The facts a run delete keeps when the lineage is not believed (item 2).
3. The store's folders with no read permission (item 5).
4. Guards no test held before (item 6), notes and cut writes (items 11, 12).
5. A second stop signal at the start (item 14).
"""

import contextlib
import errno
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from helpers import REPO_CONFIG
from prepgate_engine import run_delete, serve
from prepgate_engine.lineage import read_events
from serve_helpers import FAKE_CHILD, in_process, new_run, run_folder
from test_serve_delete import (
    CANARY_FIXTURE,
    RAW_SHA,
    RAW_SIZE,
    a_run,
    assert_deleted,
    assert_refused,
    tree,
    wait_until,
)
from test_serve_delete_fix_round_1 import (
    NOT_CONFIRMED,
    a_pending,
    a_record,
    deletions,
    disk,
    mac_only,
    write_event,
)

FAKE = [sys.executable, str(FAKE_CHILD)]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "home"
    (folder / "runs").mkdir(parents=True)
    return folder


@pytest.fixture
def marks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "marks"
    folder.mkdir()
    monkeypatch.setenv("FAKE_CHILD_DIR", str(folder))
    monkeypatch.setenv("FAKE_CHILD_MODE", "sleep")
    return folder


def job_of(home: Path, run_id: str) -> dict:
    return json.loads((run_folder(home, run_id) / "job.json").read_bytes())


def raw_names(home: Path, run_id: str) -> list[str]:
    return sorted(path.name for path in (run_folder(home, run_id) / "raw").iterdir())


# --- 1. A running record with no live job ---


def fill(folder: Path) -> Path:
    """Take every byte that is free on the disk `folder` is on."""
    path = folder / "fill"
    with path.open("wb", buffering=0) as out:
        for size in (65536, 4096, 512, 1):
            with contextlib.suppress(OSError):
                while True:
                    out.write(b"0" * size)
    return path


@mac_only
def test_a_job_that_ended_on_a_full_disk_is_ended_by_a_sweep_once_there_is_space(
    home: Path, tmp_path: Path, marks: Path
) -> None:
    """A real full disk. Neither the note nor the last job.json can be written."""
    moved = [timedelta(0)]
    with disk(tmp_path, home) as _:
        (home / "runs").mkdir()
        run_id = new_run(home, CANARY_FIXTURE)
        with in_process(home, command=FAKE, clock=lambda: datetime.now(UTC) + moved[0]) as (
            client,
            runner,
        ):
            assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
            wait_until(lambda: (marks / "ready").exists() and job_of(home, run_id)["step"])
            filled = fill(home)
            assert client.request("POST", f"/runs/{run_id}/cancel").status == 202
            wait_until(lambda: not runner.running())
            assert job_of(home, run_id)["state"] == "running", "the disk was full"
            runner.sweep()
            assert len(raw_names(home, run_id)) == 1, "kept while nothing can be recorded"
            assert job_of(home, run_id)["state"] == "running"
            filled.unlink()
            moved[0] = timedelta(hours=30)
            runner.sweep()
            assert raw_names(home, run_id) == []
            assert deletions(home, run_id) == [(RAW_SHA, "after_job")]
            job = job_of(home, run_id)
            # This server saw it end, so the record says how (fix round 3).
            assert (job["state"], job["error_code"], job["pid"]) == (
                "cancelled",
                "INTERRUPTED",
                None,
            )
            before = tree(run_folder(home, run_id))
            runner.sweep()
            assert tree(run_folder(home, run_id)) == before, "once"


def test_a_running_record_with_no_live_job_ends_with_the_next_sweep(home: Path) -> None:
    with in_process(home) as (client, runner):
        run_id = a_run(home, "inspect", "running")
        write_event(home, run_id)
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]
        assert job_of(home, run_id)["error_code"] == "INTERRUPTED"
        assert_refused(client.request("POST", f"/runs/{run_id}/cancel"), serve.NO_JOB_RUNNING)


def test_a_running_record_whose_raw_folder_cannot_be_read_ends_too(home: Path) -> None:
    with in_process(home) as (_, runner):
        run_id = a_run(home, "inspect", "running")
        raw = run_folder(home, run_id) / "raw"
        raw.chmod(0)
        try:
            runner.sweep()
            assert job_of(home, run_id)["state"] == "failed"
            assert deletions(home, run_id) == []
        finally:
            raw.chmod(0o700)
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]


def test_a_sweep_that_cannot_end_a_left_job_records_a_file_that_stays_once(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The raw file has a second name, so it stays, and job.json cannot be written."""
    with in_process(home) as (_, runner):
        run_id = a_run(home, "inspect", "running")
        write_event(home, run_id)
        os.link(run_folder(home, run_id) / "raw" / CANARY_FIXTURE.name, tmp_path / "second.csv")

        def full(*_: object) -> None:
            raise OSError(errno.ENOSPC, "full")

        with monkeypatch.context() as patch:
            patch.setattr(serve, "_write_record", full)
            for _ in range(3):
                runner.sweep()
        assert job_of(home, run_id)["state"] == "running"
        runner.sweep()
        assert job_of(home, run_id)["state"] == "failed"
        events = read_events(run_folder(home, run_id) / "bundle" / "lineage.jsonl")
        whens = [event["parameters"].get("when") for event in events]
        assert whens.count("after_job") == 1


@pytest.mark.parametrize("known", ["expired", "a note", "nothing"])
def test_a_child_that_lives_is_never_swept(home: Path, known: str) -> None:
    """A child of an earlier server that this one does not know: its lock says it lives."""
    with in_process(home, clock=lambda: datetime.now(UTC) + timedelta(days=2)) as (_, runner):
        run_id = a_run(home, "inspect", "running")
        folder = run_folder(home, run_id)
        if known == "expired":
            (folder / "expired.json").write_text("{}", encoding="utf-8")
        if known == "a note":
            a_pending(home, run_id, (RAW_SHA, RAW_SIZE))
        before = tree(folder)
        handle = serve._open_lock(serve.job_lock_path(home, run_id))
        try:
            assert serve._try_lock(handle)
            runner.sweep()
            assert tree(folder) == before
        finally:
            os.close(handle)
        runner.sweep()
        assert job_of(home, run_id)["state"] == "failed"
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]


def test_a_child_that_lives_is_never_swept_when_its_record_cannot_be_read(home: Path) -> None:
    """The start cannot know this child, and the limit has long passed."""
    with in_process(home, clock=lambda: datetime.now(UTC) + timedelta(days=2)) as (_, runner):
        run_id = a_run(home, None)
        folder = run_folder(home, run_id)
        (folder / "job.json").write_text("{", encoding="utf-8")
        handle = serve._open_lock(serve.job_lock_path(home, run_id))
        try:
            assert serve._try_lock(handle)
            before = tree(folder)
            runner.sweep()
            assert tree(folder) == before
        finally:
            os.close(handle)


def test_a_job_just_starting_is_never_swept(
    home: Path, marks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sweep comes when job.json says `running` and the server has not listed the job."""
    real = serve._write_record
    sweeps: list[threading.Thread] = []

    with in_process(home, command=FAKE) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE)

        def write_then_sweep(folder: Path, record: dict[str, object]) -> None:
            real(folder, record)
            if not sweeps:
                sweeps.append(threading.Thread(target=runner.sweep))
                sweeps[0].start()
                sweeps[0].join(0.4)

        monkeypatch.setattr(serve, "_write_record", write_then_sweep)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        sweeps[0].join(30)
        wait_until((marks / "ready").exists)
        runner.sweep()
        assert job_of(home, run_id)["state"] == "running"
        assert len(raw_names(home, run_id)) == 1
        assert not (run_folder(home, run_id) / "raw_deletion.json").exists()


def test_sweeps_beside_starting_and_ending_jobs_touch_none(
    home: Path, marks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CHILD_MODE", "record")
    stop = threading.Event()
    swept = [0]

    with in_process(home, command=FAKE) as (client, runner):

        def sweep() -> None:
            while not stop.is_set():
                runner.sweep()
                swept[0] += 1

        threads = [threading.Thread(target=sweep) for _ in range(3)]
        for thread in threads:
            thread.start()
        try:
            for _ in range(25):
                runs = [new_run(home, CANARY_FIXTURE) for _ in range(2)]
                for run_id in runs:
                    # 409 only while the sweep has the run in its hands: never a lost job.
                    wait_until(
                        lambda run_id=run_id: (
                            client.request("POST", f"/runs/{run_id}/inspect").status == 202
                        )
                    )
                for run_id in runs:
                    assert client.wait_for_job(run_id)["state"] == "done"
                    assert len(raw_names(home, run_id)) == 1
        finally:
            stop.set()
            for thread in threads:
                thread.join(30)
    assert swept[0] > 50


# --- 2. The facts when the lineage is not believed ---


@pytest.mark.parametrize("manifest", ["{", '{"lineage_event_count": 1, "lineage_head_hash": "x"}'])
@pytest.mark.parametrize("crash", [False, True])
def test_a_manifest_that_does_not_fit_never_loses_the_deletion_just_made(
    home: Path, monkeypatch: pytest.MonkeyPatch, manifest: str, crash: bool
) -> None:
    with in_process(home) as (client, runner):
        run_id = a_run(home)
        write_event(home, run_id)
        (run_folder(home, run_id) / "bundle" / "manifest.json").write_text(manifest)
        if crash:  # the raw file is gone and recorded, and nothing after that happens
            with monkeypatch.context() as patch:
                patch.setattr(run_delete, "raw_facts", lambda _: 1 / 0)
                assert client.request("DELETE", f"/runs/{run_id}").status == 500
            runner.finish_deletes()
        else:
            assert client.request("DELETE", f"/runs/{run_id}").status == 200
        raw = assert_deleted(home, run_id)["raw_file"]
    assert raw is not None, "it just deleted a raw file"
    assert (raw["sha256"], raw["size_bytes"], raw["verified_absent"]) == (RAW_SHA, RAW_SIZE, True)


# --- 3. The store's folders ---


@pytest.mark.parametrize("name", ["deleting", "deleted-runs"])
def test_a_store_folder_that_cannot_be_read_stops_deletes_and_not_the_server(
    home: Path, name: str
) -> None:
    run_delete.make_store(home)
    waiting, run_id = a_run(home), a_run(home)
    a_record(home, waiting)
    before = tree(home / "runs")
    (home / name).chmod(0)
    try:
        with in_process(home) as (client, runner):
            assert client.request("GET", f"/runs/{run_id}/job").status == 200
            reply = client.request("DELETE", f"/runs/{run_id}")
            assert_refused(reply, serve.DELETE_UNAVAILABLE)
            runner.finish_deletes()
            assert tree(home / "runs") == before
            (home / name).chmod(0o700)
            runner.finish_deletes()
            assert_deleted(home, waiting)
            assert client.request("DELETE", f"/runs/{run_id}").status == 200
    finally:
        (home / name).chmod(0o700)


def test_records_that_cannot_be_read_never_let_a_missing_folder_be_made_again(home: Path) -> None:
    """A delete may wait behind them, and its run may be in the folder that is away."""
    run_id = a_run(home)
    a_record(home, run_id)
    (home / "runs").rename(home / "away")
    (home / "deleted-runs").chmod(0)
    try:
        run_delete.make_store(home)
        assert not (home / "runs").exists() and not (home / "deleting").exists()
    finally:
        (home / "deleted-runs").chmod(0o700)


# --- 4. Guards, notes and cut writes ---


def test_a_note_left_under_another_when_goes_to_the_record_it_was_written_for(home: Path) -> None:
    with in_process(home) as (client, runner):
        run_id = a_run(home)
        write_event(home, run_id)
        path = a_pending(home, run_id, ("b" * 64, 7), when="idle_limit")
        runner._dispose_raw(run_folder(home, run_id), run_id, "inspect", "after_job")
        assert sorted(deletions(home, run_id)) == [(RAW_SHA, "after_job"), ("b" * 64, "idle_limit")]
        assert not path.exists()
        a_pending(home, run_id, ("c" * 64, 9), when="after_job")
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
    raw = assert_deleted(home, run_id)["raw_file"]
    assert (raw["sha256"], raw["verified_absent"]) == (None, True), "three files went"


def test_a_noted_file_that_went_is_not_lost_beside_one_that_cannot_be_read(home: Path) -> None:
    run_id = a_run(home, "inspect", "failed")
    write_event(home, run_id)
    path = a_pending(home, run_id, ("b" * 64, 7), (RAW_SHA, RAW_SIZE))
    raw = run_folder(home, run_id) / "raw" / CANARY_FIXTURE.name
    raw.chmod(0)
    try:
        with in_process(home) as (_, runner):
            runner.sweep()
            assert deletions(home, run_id) == [] and path.exists(), "nothing is known yet"
            raw.chmod(0o600)
            runner.sweep()
    finally:
        with contextlib.suppress(FileNotFoundError):
            raw.chmod(0o600)
    assert sorted(deletions(home, run_id)) == [(RAW_SHA, "after_job"), ("b" * 64, "after_job")]
    assert not path.exists()


def test_a_waiting_delete_with_another_disk_in_the_run_touches_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = a_run(home)
    a_record(home, run_id)
    before = tree(run_folder(home, run_id))
    with monkeypatch.context() as patch:
        patch.setattr(run_delete, "on_one_disk", lambda _: False)
        with in_process(home) as (_, runner):
            runner.finish_deletes()
            assert tree(run_folder(home, run_id)) == before
    with in_process(home):
        assert_deleted(home, run_id)


def test_a_leftover_folder_with_another_disk_in_it_stays(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = a_run(home)
    left = home / "deleting" / run_id
    left.mkdir(parents=True)
    (left / "keep.txt").write_text("synthetic", encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(run_delete, "on_one_disk", lambda _: False)
        with in_process(home):
            assert (left / "keep.txt").exists()
    with in_process(home):
        assert not left.exists() and run_folder(home, run_id).is_dir()


@pytest.fixture
def linked_run(home: Path, tmp_path: Path) -> Iterator[tuple[str, Path]]:
    """A whole run outside the home, and a link to it where a run folder goes."""
    run_id = a_run(home)
    outside = tmp_path / "outside"
    run_folder(home, run_id).rename(outside)
    run_folder(home, run_id).symlink_to(outside, target_is_directory=True)
    yield run_id, outside


def test_a_run_folder_that_is_a_link_is_no_run(home: Path, linked_run: tuple[str, Path]) -> None:
    run_id, outside = linked_run
    before = tree(outside)
    late = datetime.now(UTC) + timedelta(days=2)
    with in_process(home, clock=lambda: late) as (client, runner):
        runner.sweep()
        assert client.request("GET", f"/runs/{run_id}/job").status == 404
        assert client.request("DELETE", f"/runs/{run_id}").status == 404
        runner._sweep_run(run_id, late, timedelta(0))
    assert tree(outside) == before and run_folder(home, run_id).is_symlink()


def test_the_start_ends_no_job_through_a_linked_run_folder(home: Path, tmp_path: Path) -> None:
    run_id = a_run(home, "inspect", "running")
    outside = tmp_path / "outside"
    run_folder(home, run_id).rename(outside)
    (outside / f".raw_deletion_pending.json.{'0a' * 8}.tmp").write_text("{")
    run_folder(home, run_id).symlink_to(outside, target_is_directory=True)
    before = tree(outside)
    with in_process(home):
        assert tree(outside) == before


def test_no_part_of_a_disposal_or_a_delete_goes_through_a_linked_run_folder(
    home: Path, linked_run: tuple[str, Path]
) -> None:
    run_id, outside = linked_run
    before = tree(outside)
    assert run_delete.where(home, run_id) is None
    assert serve._raw_entries(run_folder(home, run_id)) == ([], [])
    with in_process(home) as (_, runner):
        assert runner._raw_file_goes(run_folder(home, run_id), run_id) == NOT_CONFIRMED
    assert tree(outside) == before


def test_a_cut_note_is_cleared_at_the_start_by_its_exact_name(home: Path, tmp_path: Path) -> None:
    folder = run_folder(home, a_run(home))
    cut = folder / f".raw_deletion_pending.json.{'0a' * 8}.tmp"
    cut.write_text("{", encoding="utf-8")
    outside = tmp_path / "keep.txt"
    outside.write_text("synthetic", encoding="utf-8")
    kept = [
        folder / ".raw_deletion_pending.json.tmp",
        folder / f".raw_deletion_pending.json.{'3D' * 8}.tmp",
        folder / f"raw_deletion_pending.json.{'0a' * 8}.tmp",
        folder / f".run.json.{'0a' * 8}.tmp",
    ]
    for path in kept:
        path.write_text("{", encoding="utf-8")
    link = folder / f".raw_deletion_pending.json.{'1b' * 8}.tmp"
    link.symlink_to(outside)
    folder_named = folder / f".raw_deletion_pending.json.{'2c' * 8}.tmp"
    folder_named.mkdir()
    with in_process(home):
        assert not cut.exists()
        assert all(path.exists() for path in kept)
        assert link.is_symlink() and folder_named.is_dir() and outside.exists()


# --- 5. A second stop signal at the start ---

SIGNALS = """
import os, signal, sys, threading, time
from pathlib import Path
from prepgate_engine import serve
home, config, busy = sys.argv[1:4]
original = serve._delete_raw
ignore = serve._ignore_stop_signals
start = threading.Thread.start
def slow(raw, names):
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(0.3)
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(1.5)
    return original(raw, names)
def ignore_late():
    time.sleep(0.8)
    ignore()
def start_late(thread):
    start(thread)
    time.sleep(0.8)
serve._delete_raw = slow
if busy == "ignoring":
    serve._ignore_stop_signals = ignore_late
else:
    threading.Thread.start = start_late
runner = serve.JobRunner(Path(home), Path(config))
with serve._stop_signals():
    try:
        runner.open()
    except KeyboardInterrupt:
        print("stopped", flush=True)
"""


@pytest.mark.parametrize("busy", ["ignoring", "starting"])
def test_stop_signals_at_the_start_of_a_busy_machine_cut_no_deletion(home: Path, busy: str) -> None:
    """The main thread is slow where a signal used to end the process: before the signals
    were ignored, and before the start's thread was waited for."""
    run_id = a_run(home, "inspect", "failed")
    done = subprocess.run(
        [sys.executable, "-c", SIGNALS, str(home), str(REPO_CONFIG), busy],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert "stopped" in done.stdout, done.returncode
    assert raw_names(home, run_id) == []
    assert deletions(home, run_id) == [(RAW_SHA, "after_job")]


@pytest.mark.parametrize("state", ["failed", "running"])
def test_a_stop_before_the_starts_thread_runs_begins_no_deletion(home: Path, state: str) -> None:
    run_id = a_run(home, "inspect", state)
    runner = serve.JobRunner(home, REPO_CONFIG)
    runner._stop.set()
    runner._background()
    assert runner._started.is_set() and len(raw_names(home, run_id)) == 1
