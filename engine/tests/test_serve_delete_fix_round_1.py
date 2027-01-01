# SPDX-License-Identifier: Apache-2.0
"""Slice 5b, fix round 1, the engine's items. Synthetic data only.

1. The store's folders: real, and on one disk (item 1, 10). Disk images are made and
   detached here, on macOS only.
2. A raw file's deletion is never without its record (item 2).
3. The delete record's own write (items 6, 9, ADR 52).
4. What is and is not deleted (items 11, 12).
5. What is read from a record (items 13, 14, 17), and what is said (item 18).
6. Two mutants the spec review saw survive (item 19).
"""

import contextlib
import errno
import json
import os
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from canary.sentinels import assert_no_sentinels
from helpers import REPO_CONFIG
from prepgate_engine import run_delete, serve
from prepgate_engine.lineage import read_events, verify_chain
from prepgate_engine.storage import LocalFolderStorage
from serve_helpers import child_env, in_process, new_run, run_folder, server_process
from test_inspect_cli import ole2
from test_serve_delete import (
    CRASHING,
    RAW_SHA,
    RAW_SIZE,
    a_lineage,
    a_run,
    assert_deleted,
    assert_refused,
    deleted_event,
    now,
    record_of,
    tree,
    wait_until,
    write_job,
)

LONG_AGO = "2026-12-01T10:00:00+00:00"
ID = "a" * 32
NOT_CONFIRMED = {
    **{"sha256": None, "size_bytes": None, "deleted_at": None, "verified_absent": False},
}


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "home"
    (folder / "runs").mkdir(parents=True)
    return folder


def a_record(home: Path, name: str, **changes: object) -> Path:
    """A delete record on disk, `not_finished` unless changed."""
    record = {**run_delete.new_record(name, LONG_AGO), **changes}
    path = home / "deleted-runs" / f"{name}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def deletions(home: Path, run_id: str) -> list[tuple[str, str]]:
    """Every deletion the run's own records hold: hash and `when`."""
    folder = run_folder(home, run_id)
    found = []
    lineage = folder / "bundle" / "lineage.jsonl"
    if lineage.is_file():
        assert verify_chain(lineage).ok
        for event in read_events(lineage):
            if event["operation"] == "raw_file_deleted":
                found.append((event["parameters"]["sha256"], event["parameters"]["when"]))
    beside = folder / "raw_deletion.json"
    if beside.is_file():
        record = json.loads(beside.read_bytes())
        if record["verified_absent"]:
            found.append((record["sha256"], record["when"]))
    return found


# --- 1. The store's folders ---


@pytest.mark.parametrize("to", ["outside", "runs"])
def test_a_start_with_deleting_a_link_deletes_nothing_behind_it(
    home: Path, tmp_path: Path, to: str
) -> None:
    live = [a_run(home) for _ in range(3)]
    outside = tmp_path / "outside"
    (outside / ID).mkdir(parents=True)
    (outside / ID / "keep.txt").write_text("synthetic", encoding="utf-8")
    before = tree(outside), tree(home / "runs")
    (home / "deleting").symlink_to(outside if to == "outside" else home / "runs")
    with in_process(home) as (client, runner):
        runner.finish_deletes()
        assert (tree(outside), tree(home / "runs")) == before
        # The runs stay usable; only a delete is refused, with nothing touched.
        assert client.request("GET", f"/runs/{live[0]}/job").status == 200
        reply = client.request("DELETE", f"/runs/{live[0]}")
        assert_refused(reply, serve.DELETE_UNAVAILABLE)
        assert (tree(outside), tree(home / "runs")) == before
        assert not (home / "deleted-runs" / f"{live[0]}.json").exists()


def test_deleted_runs_a_link_refuses_the_delete_and_writes_nothing(
    home: Path, tmp_path: Path
) -> None:
    run_id = a_run(home)
    outside = tmp_path / "outside"
    outside.mkdir()
    (home / "deleted-runs").symlink_to(outside)
    before = tree(home / "runs")
    with in_process(home) as (client, _):
        assert_refused(client.request("DELETE", f"/runs/{run_id}"), serve.DELETE_UNAVAILABLE)
    assert list(outside.iterdir()) == [] and tree(home / "runs") == before


@pytest.mark.parametrize("name", ["deleting", "runs"])
def test_a_folder_missing_at_the_start_is_no_proof_that_a_run_is_gone(
    home: Path, name: str
) -> None:
    run_id = a_run(home)
    a_record(home, run_id)
    (home / "deleting").mkdir()
    if name == "deleting":
        (home / "runs" / run_id).rename(home / "deleting" / run_id)
    (home / name).rename(home / "away")
    with in_process(home) as (client, runner):
        runner.finish_deletes()
        assert record_of(home, run_id)["state"] == "not_finished"
        assert_refused(client.request("DELETE", f"/runs/{run_id}"), serve.DELETE_UNFINISHED)
        (home / "away").rename(home / name)
        runner.finish_deletes()
        assert_deleted(home, run_id)


@pytest.mark.parametrize("name", ["runs", "deleting", "deleted-runs"])
def test_a_folder_that_went_while_the_server_runs_claims_nothing(home: Path, name: str) -> None:
    """The set-aside folder is locked, so the delete is unfinished. Then a store folder is
    moved away: a second press and the sweep must not say the run is gone."""
    with in_process(home) as (client, runner):
        run_id = a_run(home)
        bundle = home / "runs" / run_id / "bundle"
        bundle.chmod(0o500)
        try:
            assert client.request("DELETE", f"/runs/{run_id}").status == 500
            (home / name).rename(home / f"{name}-away")
            assert_refused(client.request("DELETE", f"/runs/{run_id}"), serve.DELETE_UNFINISHED)
            runner.finish_deletes()
            (home / f"{name}-away").rename(home / name)
            assert record_of(home, run_id)["state"] == "not_finished"
        finally:
            (home / "deleting" / run_id / "bundle").chmod(0o700)
        runner.finish_deletes()
        assert_deleted(home, run_id)


def test_a_store_folder_put_right_is_used_again_without_a_restart(
    home: Path, tmp_path: Path
) -> None:
    waiting = a_run(home)
    a_record(home, waiting)
    (home / "deleting").symlink_to(tmp_path)
    with in_process(home) as (client, runner):
        # Never a usable run with a waiting delete, even while no delete can go on.
        reply = client.request("POST", f"/runs/{waiting}/inspect")
        assert_refused(reply, serve.RUN_DELETING)
        assert run_folder(home, waiting).is_dir()
        (home / "deleting").unlink()
        (home / "deleting").mkdir()
        runner.finish_deletes()
        assert_deleted(home, waiting)


def test_a_place_that_cannot_be_looked_at_is_not_gone(home: Path) -> None:
    (home / "deleting").mkdir()
    (home / "deleted-runs").mkdir()
    assert run_delete.is_gone(home, ID)
    (home / "runs").chmod(0)
    try:
        assert not run_delete.is_gone(home, ID)
    finally:
        (home / "runs").chmod(0o700)


@pytest.mark.parametrize("name", ["runs", "deleting", "deleted-runs"])
@pytest.mark.parametrize("how", ["missing", "linked"])
def test_a_store_folder_that_is_not_there_or_not_real_proves_nothing_gone(
    home: Path, tmp_path: Path, name: str, how: str
) -> None:
    run_delete.make_store(home)
    assert run_delete.is_gone(home, ID)
    (home / name).rmdir()
    if how == "linked":
        (tmp_path / "empty").mkdir()
        (home / name).symlink_to(tmp_path / "empty")
    assert not run_delete.is_gone(home, ID)


mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="makes a disk image with hdiutil")


@contextlib.contextmanager
def disk(tmp_path: Path, at: Path, fs: str = "HFS+"):
    """A small disk of our own, mounted at `at`. Yields a call that ejects it."""
    image = tmp_path / "disk.dmg"

    def run(*args: str) -> str:
        command = ["hdiutil", *args]
        return subprocess.run(
            command, check=True, capture_output=True, text=True, timeout=60
        ).stdout

    run("create", "-size", "4m", "-fs", fs, "-volname", "SYNTHETIC", str(image))
    at.mkdir(parents=True, exist_ok=True)
    attached = run("attach", str(image), "-nobrowse", "-owners", "on", "-mountpoint", str(at))
    device = attached.split()[0]  # by device: the mount moves with a renamed folder
    mounted = [True]

    def eject() -> None:
        if mounted[0]:
            mounted[0] = False
            run("detach", device, "-force")

    try:
        yield eject
    finally:
        eject()


@mac_only
def test_runs_on_another_disk_refuses_the_delete_before_the_raw_file_goes(
    home: Path, tmp_path: Path
) -> None:
    with disk(tmp_path, home / "runs") as eject:
        run_id = a_run(home)
        before = tree(run_folder(home, run_id))
        with in_process(home) as (client, runner):
            assert_refused(client.request("DELETE", f"/runs/{run_id}"), serve.DELETE_UNAVAILABLE)
            assert tree(run_folder(home, run_id)) == before, "the raw file too"
            assert not (home / "deleted-runs" / f"{run_id}.json").exists()
            eject()
            assert client.request("DELETE", f"/runs/{run_id}").status == 404
            runner.finish_deletes()
        assert not (home / "deleted-runs" / f"{run_id}.json").exists(), "nothing is claimed"


@mac_only
@pytest.mark.parametrize("at", ["bundle/mounted", "raw", "."])
def test_another_disk_inside_a_run_refuses_the_delete_before_the_raw_file_goes(
    home: Path, tmp_path: Path, at: str
) -> None:
    run_id = a_run(home)
    folder = run_folder(home, run_id)
    before = tree(folder)
    with disk(tmp_path, folder / at) as eject:
        (folder / at / "keep.txt").write_text("synthetic", encoding="utf-8")
        with in_process(home) as (client, _):
            assert_refused(client.request("DELETE", f"/runs/{run_id}"), serve.DELETE_UNAVAILABLE)
            assert (folder / at / "keep.txt").read_text(encoding="utf-8") == "synthetic"
            eject()
            after = tree(folder)
            after.pop("bundle/mounted", None)
            assert after == before, "the raw file too"
            assert client.request("DELETE", f"/runs/{run_id}").status == 200


# --- 2. A raw file's deletion is never without its record ---

IN_DISPOSAL = [
    "pending_replace:before:1",
    "pending_replace:after:1",
    "unlink_exact:before:1",
    "unlink_exact:after:1",
    "_record_deletion:before:1",
    "_record_deletion:after:1",
]


def crash_and_start_again(home: Path, point: str, *requests: tuple[str, str]) -> str:
    """One server that dies at `point`, at its start or at the last request, then one
    that does not. The second one's log."""
    command = [*CRASHING, "serve", "--home", str(home), "--config", str(REPO_CONFIG), "--port", "0"]
    env = child_env({"DELETE_CRASH_AT": point})
    if requests:
        with server_process(home, env=env, launcher=CRASHING) as server:
            with contextlib.suppress(OSError):
                for method, path in requests:
                    server.client.request(method, path)
            assert server.process.wait(8) == 9, "it did die at this point"
    else:
        done = subprocess.run(command, env=env, capture_output=True, timeout=60, check=False)
        assert done.returncode == 9, "it did die at this point"
    with server_process(home) as server:
        _, log, code = server.stop()
    assert code == 0
    assert_no_sentinels([log])
    return log


@pytest.mark.parametrize("point", IN_DISPOSAL)
@pytest.mark.parametrize("lineage", [True, False])
def test_a_crash_inside_a_run_deletes_disposal_keeps_the_raw_files_facts(
    home: Path, point: str, lineage: bool
) -> None:
    run_id = a_run(home)
    if lineage:
        write_event(home, run_id)
    crash_and_start_again(home, point, ("DELETE", f"/runs/{run_id}"))
    raw = assert_deleted(home, run_id)["raw_file"]
    assert raw is not None, "the record lost the raw file"
    assert (raw["sha256"], raw["size_bytes"], raw["verified_absent"]) == (RAW_SHA, RAW_SIZE, True)


def write_event(home: Path, run_id: str) -> None:
    a_lineage(home, run_id, ("raw_file_not_deleted", {"reason": "local_run", "retention": "keep"}))


@pytest.mark.parametrize("point", IN_DISPOSAL)
@pytest.mark.parametrize("lineage", [True, False])
def test_a_crash_inside_the_idle_sweep_is_recorded_once(
    home: Path, point: str, lineage: bool
) -> None:
    run_id = a_run(home)
    if lineage:
        write_event(home, run_id)
    write_job(home, run_id, "inspect", "done", started_at=LONG_AGO, finished_at=LONG_AGO)
    began = now()
    crash_and_start_again(home, point)
    folder = run_folder(home, run_id)
    assert list((folder / "raw").iterdir()) == []
    assert deletions(home, run_id) == [(RAW_SHA, "idle_limit")]
    assert json.loads((folder / "expired.json").read_bytes())["raw_deleted"] is True
    assert not (folder / "raw_deletion_pending.json").exists()
    if not lineage:
        beside = json.loads((folder / "raw_deletion.json").read_bytes())
        assert began <= beside["deleted_at"] <= now()


@pytest.mark.parametrize("point", IN_DISPOSAL)
@pytest.mark.parametrize("job", ["running", "refused"])
def test_a_crash_inside_an_after_job_disposal_is_recorded_once(
    home: Path, point: str, job: str
) -> None:
    """`running`: a job a stopped server left. `refused`: the sheets route's own disposal,
    which has no job.json yet, so nothing else would ever look at the run again."""
    if job == "running":
        run_id = a_run(home)
        write_job(home, run_id, "inspect", "running")
        crash_and_start_again(home, point)
        sha = RAW_SHA
    else:
        broken = home.parent / "old.xls"
        broken.write_bytes(ole2(["Root Entry", "Workbook"]))
        sha = LocalFolderStorage(home.parent).sha256("old.xls")
        run_id = new_run(home, broken, {"as_of_date": "2026-10-31"})
        crash_and_start_again(home, point, ("POST", f"/runs/{run_id}/sheets"))
    raw = run_folder(home, run_id) / "raw"
    if job == "refused" and list(raw.iterdir()):
        return  # it died before the unlink: the upload waits, as before the request
    assert list(raw.iterdir()) == []
    assert deletions(home, run_id) == [(sha, "after_job")]
    assert not (run_folder(home, run_id) / "raw_deletion_pending.json").exists()


def test_a_run_folder_that_takes_no_record_keeps_its_raw_file(home: Path) -> None:
    """No crash: the run folder cannot be written. The raw file must not go unrecorded."""
    with in_process(home) as (client, runner):
        run_id = a_run(home)
        folder = run_folder(home, run_id)
        folder.chmod(0o500)
        try:
            assert client.request("DELETE", f"/runs/{run_id}").status == 500
            runner.finish_deletes()
            assert len(list((folder / "raw").iterdir())) == 1
        finally:
            folder.chmod(0o700)
        runner.finish_deletes()
        assert assert_deleted(home, run_id)["raw_file"]["sha256"] == RAW_SHA


def a_pending(home: Path, run_id: str, *files: tuple[str, int], when: str = "after_job") -> Path:
    raw = run_folder(home, run_id) / "raw"
    note = {
        **{"schema": 1, "job": None, "when": when, "begun_at": LONG_AGO},
        "folder": raw.stat().st_ino,
        "files": [{"sha256": sha, "size_bytes": size} for sha, size in files],
    }
    path = run_folder(home, run_id) / "raw_deletion_pending.json"
    path.write_text(json.dumps(note), encoding="utf-8")
    return path


def test_a_note_with_its_file_still_there_is_carried_out_and_claims_nothing_before(
    home: Path,
) -> None:
    run_id = a_run(home, None)
    path = a_pending(home, run_id, (RAW_SHA, RAW_SIZE))
    raw = run_folder(home, run_id) / "raw"
    raw.chmod(0)
    try:
        with in_process(home):
            pass
        assert deletions(home, run_id) == [], "a folder that cannot be read says nothing"
        assert path.exists()
    finally:
        raw.chmod(0o700)
    with in_process(home) as (_, runner):
        runner.sweep()
    assert deletions(home, run_id) == [(RAW_SHA, "after_job")]
    assert list(raw.iterdir()) == [] and not path.exists()


@pytest.mark.parametrize("how", ["missing", "a link"])
def test_no_raw_folder_is_no_proof_that_a_noted_file_went(
    home: Path, tmp_path: Path, how: str
) -> None:
    run_id = a_run(home)
    path = a_pending(home, run_id, (RAW_SHA, RAW_SIZE), when="idle_limit")
    raw = run_folder(home, run_id) / "raw"
    raw.rename(tmp_path / "moved")
    if how == "a link":
        raw.symlink_to(tmp_path / "moved")
    with in_process(home) as (client, _):
        assert deletions(home, run_id) == [] and path.exists()
        # The note holds a hash that is not on record: the delete waits (fix round 6, C4).
        assert_refused(client.request("DELETE", f"/runs/{run_id}"), serve.DELETE_UNFINISHED)
    assert deletions(home, run_id) == [] and path.exists()
    assert len(list((tmp_path / "moved").iterdir())) == 1


def test_one_noted_file_gone_and_one_left_are_both_recorded(home: Path) -> None:
    """A crash between the first and the second of two files."""
    run_id = a_run(home)
    write_event(home, run_id)
    a_pending(home, run_id, ("b" * 64, 7), (RAW_SHA, RAW_SIZE), when="idle_limit")
    with in_process(home):
        pass
    assert sorted(deletions(home, run_id)) == [(RAW_SHA, "idle_limit"), ("b" * 64, "idle_limit")]


@pytest.mark.parametrize(
    "change", [{"when": "Asha Raman"}, {"files": [{"sha256": "Asha", "size_bytes": 1}]}, {"x": 1}]
)
def test_a_note_off_its_shape_is_never_recorded_and_confirms_nothing(
    home: Path, change: dict
) -> None:
    run_id = a_run(home, raw=False)
    path = a_pending(home, run_id, (RAW_SHA, RAW_SIZE), when="idle_limit")
    path.write_text(json.dumps({**json.loads(path.read_bytes()), **change}), encoding="utf-8")
    with in_process(home) as (client, _):
        assert not any(sha == RAW_SHA for sha, _ in deletions(home, run_id))
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
    assert assert_deleted(home, run_id)["raw_file"] == NOT_CONFIRMED


# --- 3. The delete record's own write ---


def test_a_crash_inside_a_record_write_leaves_no_temporary_file(home: Path) -> None:
    run_id = a_run(home)
    for number in (1, 2, 3):
        crash_and_start_again(
            home, f"record_replace:before:{number}", ("DELETE", f"/runs/{run_id}")
        )
        assert not [p.name for p in (home / "deleted-runs").iterdir() if p.name.startswith(".")]
        run_id = run_id if run_folder(home, run_id).exists() else a_run(home)


def test_only_a_temporary_record_is_cleared_at_the_start(home: Path, tmp_path: Path) -> None:
    folder = home / "deleted-runs"
    folder.mkdir()
    ours = folder / f".{ID}.json.{'b' * 16}.tmp"
    ours.write_text("{", encoding="utf-8")
    kept = [
        folder / f".{ID}.json.{'b' * 15}.tmp",
        folder / f"{ID}.json.{'b' * 16}.tmp",
        folder / ".DS_Store",
        folder / f"{'c' * 32}.json",
    ]
    for path in kept:
        path.write_text("{", encoding="utf-8")
    link = folder / f".{'d' * 32}.json.{'b' * 16}.tmp"
    link.symlink_to(tmp_path / "none")
    with in_process(home):
        pass
    assert not ours.exists()
    assert all(path.exists() for path in kept) and link.is_symlink()


def test_a_first_write_that_fails_after_its_rename_is_not_a_waiting_delete(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rename took place, then the folder's sync failed. The record is there, so the
    delete goes on: a run is never usable with a delete waiting for the next start."""
    from prepgate_engine import storage

    real, failed = storage.sync_folder, []

    def fails_once(folder: Path) -> None:
        if folder.name == "deleted-runs" and not failed:
            failed.append(folder)
            raise OSError(errno.EIO, "synthetic")
        real(folder)

    with in_process(home) as (client, _):
        run_id = a_run(home)
        monkeypatch.setattr(storage, "sync_folder", fails_once)
        reply = client.request("DELETE", f"/runs/{run_id}")
        assert failed
        usable = client.request("GET", f"/runs/{run_id}/job").status == 200
        waiting = (home / "deleted-runs" / f"{run_id}.json").exists()
        assert not (usable and waiting), "a usable run whose delete waits for a restart"
        assert reply.status == 200
        assert_deleted(home, run_id)


def test_a_full_disk_refuses_the_delete_and_touches_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 52. The first record cannot be written."""

    def full(*args: object) -> None:
        raise OSError(errno.ENOSPC, "synthetic")

    with in_process(home) as (client, _):
        run_id = a_run(home)
        before = tree(run_folder(home, run_id))
        with monkeypatch.context() as patch:
            patch.setattr(os, "fsync", full)
            assert client.request("DELETE", f"/runs/{run_id}").status == 500
        assert tree(run_folder(home, run_id)) == before
        assert list((home / "deleted-runs").iterdir()) == []
        assert client.request("GET", f"/runs/{run_id}/job").status == 200
    with in_process(home):
        assert run_folder(home, run_id).is_dir(), "nor does the next start delete it"


# --- 4. What is and is not deleted ---


@pytest.mark.parametrize("record", [None, "deleted", "another run", "off shape"])
def test_a_live_run_is_never_deleted_without_a_record_that_names_it(
    home: Path, record: str | None
) -> None:
    run_id = a_run(home)
    before = tree(run_folder(home, run_id))
    (home / "deleting" / run_id).mkdir(parents=True)
    (home / "deleting" / run_id / "left.json").write_text("{}", encoding="utf-8")
    if record == "deleted":
        a_record(home, run_id, state="deleted", finished_at=LONG_AGO, verified_absent=True)
    if record == "another run":
        a_record(home, run_id, run_id="b" * 32)
    if record == "off shape":
        a_record(home, run_id, requested_at="yesterday")
    with in_process(home) as (client, runner):
        runner.finish_deletes()
        assert tree(run_folder(home, run_id)) == before
        assert client.request("GET", f"/runs/{run_id}/job").status == 200, "and it is usable"
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
        assert_deleted(home, run_id)


@pytest.mark.parametrize("seat", ["_dispose_raw", "set_aside", "remove_tree"])
def test_a_run_swapped_for_a_link_in_the_middle_is_unlinked_and_finished(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str
) -> None:
    outside = tmp_path / "outside"
    (outside / "raw").mkdir(parents=True)
    (outside / "raw" / "keep.csv").write_text("synthetic", encoding="utf-8")
    before = tree(outside)
    with in_process(home) as (client, runner):
        run_id = a_run(home)
        owner = runner if seat == "_dispose_raw" else run_delete
        real = getattr(owner, seat)
        swapped = []

        def swap_then(*args, **options):
            place = home / ("deleting" if seat == "remove_tree" else "runs") / run_id
            if not swapped and seat != "_dispose_raw":
                place.rename(tmp_path / "moved")
                place.symlink_to(outside, target_is_directory=True)
                swapped.append(place)
            result = real(*args, **options)
            if not swapped:
                place.rename(tmp_path / "moved")
                place.symlink_to(outside, target_is_directory=True)
                swapped.append(place)
            return result

        monkeypatch.setattr(owner, seat, swap_then)
        client.request("DELETE", f"/runs/{run_id}")
        runner.finish_deletes()
        assert tree(outside) == before
        assert_deleted(home, run_id)


@pytest.mark.parametrize("parent", ["runs", "deleting"])
@pytest.mark.parametrize("what", ["link", "dangling", "file"])
def test_a_waiting_delete_whose_folder_is_a_link_or_a_file_at_the_start_is_finished(
    home: Path, tmp_path: Path, parent: str, what: str
) -> None:
    run_delete.make_store(home)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.csv").write_text("synthetic", encoding="utf-8")
    before = tree(outside)
    a_record(home, ID)
    place = home / parent / ID
    if what == "file":
        place.write_text("synthetic", encoding="utf-8")
    else:
        place.symlink_to(outside if what == "link" else tmp_path / "nowhere")
    with in_process(home):
        record = assert_deleted(home, ID)
    assert tree(outside) == before
    assert record["raw_file"] == NOT_CONFIRMED, "the run's own folder was not seen"


def test_a_live_run_is_not_counted_and_not_touched_when_it_is_named_without_a_record(
    home: Path,
) -> None:
    """The two guards of item 11, each without the other."""
    run_id = a_run(home)
    (home / "deleting" / run_id).mkdir(parents=True)
    assert run_id not in run_delete.unfinished(home)
    before = tree(run_folder(home, run_id))
    with in_process(home) as (_, runner):
        runner._deleting.add(run_id)
        runner.finish_deletes()
        assert tree(run_folder(home, run_id)) == before


# --- 5. What is read from a record, and what is said ---


@pytest.mark.parametrize(
    "changes",
    [
        {"requested_at": "Asha Raman, 14 Lake Road"},
        {"requested_at": None},
        {"raw_file": {"sha256": "Asha Raman", "size_bytes": 1, "deleted_at": LONG_AGO}},
        {"raw_file": {**NOT_CONFIRMED, "name": "Asha Raman"}},
        {"raw_file": "Asha Raman"},
        {"raw_file": {**NOT_CONFIRMED, "verified_absent": "yes"}},
        {"state": "deleted"},
        {"verified_absent": True},
    ],
)
def test_nothing_off_its_shape_is_carried_from_a_record(home: Path, changes: dict) -> None:
    run_id = a_run(home, raw=False)
    (home / "deleting").mkdir()
    run_folder(home, run_id).rename(home / "deleting" / run_id)
    path = a_record(home, run_id, **changes)
    with in_process(home):
        record = assert_deleted(home, run_id)
    assert "Asha" not in path.read_text(encoding="utf-8")
    assert record["raw_file"] is None
    assert serve._is_timestamp(record["requested_at"])


def test_the_facts_never_come_from_a_linked_bundle(home: Path, tmp_path: Path) -> None:
    run_id, other = a_run(home, raw=False), a_run(home, raw=False)
    a_lineage(home, other, deleted_event())
    bundle = run_folder(home, run_id) / "bundle"
    bundle.rename(tmp_path / "moved")
    bundle.symlink_to(run_folder(home, other) / "bundle", target_is_directory=True)
    with in_process(home) as (client, _):
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
    assert assert_deleted(home, run_id)["raw_file"] is None


@pytest.mark.parametrize("own", [True, False])
def test_the_facts_come_from_the_lineage_its_bundles_manifest_was_written_over(
    home: Path, own: bool
) -> None:
    """Events after the manifest are the raw file's. Another run's log is not believed."""
    run_id, other = a_run(home, raw=False), a_run(home, raw=False)
    for one in (run_id, other):
        a_lineage(home, one, deleted_event())
        bundle = run_folder(home, one) / "bundle"
        events = read_events(bundle / "lineage.jsonl")
        anchor = {"lineage_event_count": 1, "lineage_head_hash": events[0]["hash"]}
        (bundle / "manifest.json").write_text(json.dumps(anchor), encoding="utf-8")
    if not own:
        source = run_folder(home, other) / "bundle" / "lineage.jsonl"
        (run_folder(home, run_id) / "bundle" / "lineage.jsonl").write_bytes(source.read_bytes())
    with in_process(home) as (client, _):
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
    assert (assert_deleted(home, run_id)["raw_file"] is not None) is own


@pytest.mark.parametrize(
    "name", ["job.json", "run.json", "expired.json", "raw_deletion.json", "the delete record"]
)
def test_a_named_pipe_in_place_of_a_record_never_holds_the_start(home: Path, name: str) -> None:
    run_id = a_run(home, None if name == "run.json" else "inspect")
    path = run_folder(home, run_id) / name
    if name == "the delete record":
        path = home / "deleted-runs" / f"{run_id}.json"
        path.parent.mkdir()
    path.unlink(missing_ok=True)
    os.mkfifo(path)
    opened = threading.Event()

    def start() -> None:
        with in_process(home, clock=lambda: datetime.now(UTC) + timedelta(days=2)) as (_, runner):
            runner.sweep()
            opened.set()

    thread = threading.Thread(target=start, daemon=True)
    thread.start()
    try:
        assert opened.wait(15), "the start hangs on the pipe"
    finally:
        with contextlib.suppress(OSError):  # let a hanging reader go
            os.close(os.open(path, os.O_RDWR | os.O_NONBLOCK))
        while thread.is_alive() and not opened.is_set():
            with contextlib.suppress(OSError):
                handle = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
                os.close(handle)
            thread.join(0.05)
        thread.join(30)


@pytest.mark.parametrize("where", ["lineage", "beside"])
def test_an_already_absent_file_gives_one_answer(home: Path, where: str) -> None:
    run_id = a_run(home, raw=False)
    if where == "lineage":
        write = {"reason": "already_absent", "retention": "delete", "when": "idle_limit"}
        a_lineage(home, run_id, ("raw_file_not_deleted", write))
    else:
        record = {
            **{"schema": 1, "job": "inspect", "when": "idle_limit", "deleted_at": None},
            **{"sha256": None, "size_bytes": None, "verified_absent": True},
            "reason": "already_absent",
        }
        (run_folder(home, run_id) / "raw_deletion.json").write_text(json.dumps(record))
    with in_process(home) as (client, _):
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
    assert assert_deleted(home, run_id)["raw_file"] is None


def test_a_last_record_that_cannot_be_written_does_not_say_files_are_left(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = run_delete.write_record

    def last_fails(folder: Path, record: dict[str, object]) -> None:
        if record["state"] == "deleted":
            raise OSError
        real(folder, record)

    with in_process(home) as (client, runner):
        run_id = a_run(home)
        with monkeypatch.context() as patch:
            patch.setattr(run_delete, "write_record", last_fails)
            reply = client.request("DELETE", f"/runs/{run_id}")
        assert not run_folder(home, run_id).exists() and not (home / "deleting" / run_id).exists()
        assert reply.status == 500
        assert "not all" not in reply.json["message"].lower()
        assert reply.json["message"] == (
            "The delete of this run is not finished. The engine tries again each minute."
        )
        runner.finish_deletes()
        assert_deleted(home, run_id)


# --- 6. Two mutants that survived ---


def test_a_file_that_stayed_is_not_hidden_by_one_that_went(home: Path, tmp_path: Path) -> None:
    run_id = a_run(home)
    write_event(home, run_id)
    second = run_folder(home, run_id) / "raw" / "second.csv"
    second.write_bytes(b"loan_id\n")
    os.link(second, tmp_path / "second-name.csv")
    with in_process(home) as (client, _):
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
    assert assert_deleted(home, run_id)["raw_file"] == NOT_CONFIRMED


def test_a_retry_that_fails_again_is_recorded_once(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = a_run(home)
    write_event(home, run_id)
    raw = next((run_folder(home, run_id) / "raw").iterdir())
    os.link(raw, tmp_path / "second-name.csv")

    def refuse(*args: object) -> None:
        raise OSError

    with in_process(home) as (client, runner):
        with monkeypatch.context() as patch:
            patch.setattr(run_delete, "set_aside", refuse)
            assert client.request("DELETE", f"/runs/{run_id}").status == 500
            runner.finish_deletes()
            runner.finish_deletes()
            events = read_events(run_folder(home, run_id) / "bundle" / "lineage.jsonl")
            whens = [event["parameters"].get("when") for event in events]
            assert whens.count("run_deleted") == 1
        runner.finish_deletes()
        assert_deleted(home, run_id)
        wait_until(lambda: not runner._deleting)
