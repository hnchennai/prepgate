# SPDX-License-Identifier: Apache-2.0
"""Slice 5b, fix round 4: Apply's own deletion of the raw file is
never without its record (D74, AC 13). Synthetic data only.

1. A run from the command line: no server and no sweep. The facts stay in `--out`.
2. A served Apply: the server's disposal, a later sweep or the next start records it once.
3. The lineage writer after a write that failed, and what `verify-lineage` says of a
   deletion recorded late.
"""

import contextlib
import errno
import hashlib
import json
import os
import resource
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from apply_helpers import inspect, set_key
from canary.sentinels import CANARY_FIXTURE, assert_no_sentinels
from prepgate_engine import cli, serve
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.lineage import LineageWriter, read_events, verify_chain
from prepgate_engine.steps import default_pipeline
from prepgate_engine.storage import LocalFolderStorage
from serve_helpers import TESTS, child_env, in_process, new_run, run_folder
from test_raw_retention import Boom, Cancel, apply_args, raw_events, run_apply, upload
from test_serve_delete import (
    INPUTS,
    RAW_SHA,
    RAW_SIZE,
    a_run,
    assert_deleted,
    tree,
    wait_until,
)
from test_serve_delete_fix_round_1 import (
    LONG_AGO,
    a_pending,
    deletions,
    disk,
    mac_only,
    write_event,
)
from test_serve_delete_fix_round_2 import fill, job_of, raw_names

NOTE = "raw_deletion_pending.json"
FULL_DISK = [sys.executable, str(TESTS / "serve_full_disk_cli.py")]
# How the deletion comes to be: Apply's own step, after a failed step, after a cancel.
WAYS = {"end": None, "failure": Boom, "cancel": Cancel}
WHEN = {"end": "end_of_apply", "failure": "after_failure", "cancel": "after_failure"}


def note_facts(path: Path) -> dict:
    """The one file a note names, after a check of the note's whole shape."""
    note = json.loads(path.read_bytes())
    assert set(note) == {"schema", "job", "when", "begun_at", "folder", "files"}
    assert (note["schema"], note["job"]) == (1, "apply")
    (one,) = note["files"]
    return {**one, "when": note["when"]}


# --- 1. The command line ---


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    set_key(monkeypatch)


def the_pipeline(way: str):
    pipeline = default_pipeline()
    if WAYS[way] is not None:
        pipeline.insert_after("mask", WAYS[way]())
    return pipeline


def full(*_: object, **__: object) -> None:
    raise OSError(errno.ENOSPC, "")


def fail_the_record(monkeypatch: pytest.MonkeyPatch, times: str) -> None:
    emit, hit = LineageWriter.emit, []

    def cut(self, **event):
        if (event["operation"] == "raw_file_deleted" and not hit) or (hit and times == "always"):
            hit.append(True)
            full()
        return emit(self, **event)

    monkeypatch.setattr(LineageWriter, "emit", cut)


@pytest.mark.parametrize("way", WAYS)
def test_a_record_that_fails_once_is_written_by_the_same_run(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None, way: str
) -> None:
    fail_the_record(monkeypatch, "once")
    code, source, out, err = run_apply(
        tmp_path, capfd, "--raw-retention", "delete", pipeline=the_pipeline(way)
    )
    assert code == (130 if way == "cancel" else 1) and not source.exists()
    if way != "end":
        # The disposal after a failure is the last thing a run does: no second try there.
        assert raw_events(out) == []
        assert note_facts(out / NOTE) == {
            **{"sha256": RAW_SHA, "size_bytes": RAW_SIZE, "when": "after_failure"}
        }
        return
    (event,) = raw_events(out)
    assert event["operation"] == "raw_file_deleted"
    facts = event["parameters"]
    assert (facts["sha256"], facts["size_bytes"], facts["verified_absent"], facts["when"]) == (
        *(RAW_SHA, RAW_SIZE, True, "end_of_apply"),
    )
    assert not (out / NOTE).exists()
    assert "raw_file_kept" not in err
    capfd.readouterr()
    assert cli.main(["verify-lineage", str(out / "lineage.jsonl")]) == 3
    assert "raw_file_deleted (end_of_apply)" in capfd.readouterr().out


@pytest.mark.parametrize("way", WAYS)
def test_a_record_that_never_works_leaves_the_facts_in_the_output_folder(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None, way: str
) -> None:
    fail_the_record(monkeypatch, "always")
    code, source, out, err = run_apply(
        tmp_path, capfd, "--raw-retention", "delete", pipeline=the_pipeline(way)
    )
    assert code == (130 if way == "cancel" else 1) and not source.exists()
    assert raw_events(out) == [], "nothing false: not `not_found`, not `not deleted`"
    assert note_facts(out / NOTE) == {
        **{"sha256": RAW_SHA, "size_bytes": RAW_SIZE, "when": WHEN[way]}
    }
    # Nothing outside `--out`, no name or value in the note, and no log line says it stayed.
    assert sorted(path.name for path in tmp_path.iterdir()) == ["in", "out"]
    assert list((tmp_path / "in").iterdir()) == []
    assert (
        source.name not in (out / NOTE).read_text()
        and str(tmp_path) not in (out / NOTE).read_text()
    )
    assert_no_sentinels([out / NOTE, err])
    assert "raw_file_kept" not in err and "lineage_write_failed" in err


def test_the_facts_are_on_disk_before_the_file_goes(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None
) -> None:
    out, seen, synced = tmp_path / "out", [], []
    unlink, fsync = LocalFolderStorage.unlink_exact, os.fsync

    def watched(self, name):
        inodes = [(out / NOTE).stat().st_ino, out.stat().st_ino]
        assert synced[-2:] == inodes, "the last two syncs: the note, then its name"
        seen.append(note_facts(out / NOTE))
        unlink(self, name)

    def noted(handle):
        synced.append(os.fstat(handle).st_ino)
        fsync(handle)

    monkeypatch.setattr(LocalFolderStorage, "unlink_exact", watched)
    monkeypatch.setattr(os, "fsync", noted)
    code, source, _, _ = run_apply(tmp_path, capfd, "--raw-retention", "delete")
    assert code == 0 and not source.exists()
    assert seen == [{"sha256": RAW_SHA, "size_bytes": RAW_SIZE, "when": "end_of_apply"}]
    # A finished bundle holds no note, and its manifest names none.
    assert [path.name for path in out.iterdir() if "pending" in path.name] == []
    assert NOTE not in json.loads((out / "manifest.json").read_bytes())["files"]
    assert [e["operation"] for e in raw_events(out)] == ["raw_file_deleted"]


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("lineage", ["works", "fails too"])
def test_a_note_that_cannot_be_written_keeps_the_file(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None, way: str, lineage: str
) -> None:
    write, emit, hit = LocalFolderStorage.write_bytes, LineageWriter.emit, []

    def cut(self, name, data, **options):
        if name == NOTE:
            hit.append(True)
            full()
        write(self, name, data, **options)

    def cut_emit(self, **event):
        if hit and lineage == "fails too":
            full()
        return emit(self, **event)

    monkeypatch.setattr(LocalFolderStorage, "write_bytes", cut)
    monkeypatch.setattr(LineageWriter, "emit", cut_emit)
    code, source, out, err = run_apply(
        tmp_path, capfd, "--raw-retention", "delete", pipeline=the_pipeline(way)
    )
    assert source.read_bytes() == CANARY_FIXTURE.read_bytes(), "not touched"
    assert code == (130 if way == "cancel" else 1)
    assert ("[RAW_DELETE_FAILED]" in err) is (way == "end")
    assert "raw_file_kept" in err or way == "end"
    told = [(e["operation"], e["parameters"]["reason"]) for e in raw_events(out)]
    assert told == ([("raw_file_not_deleted", "delete_failed")] if lineage == "works" else [])
    assert not (out / NOTE).exists()


@pytest.mark.parametrize("after", ["unlink_exact", "emit"])
def test_a_ctrl_c_right_after_the_unlink_or_the_record_records_it_once(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None, after: str
) -> None:
    owner = LocalFolderStorage if after == "unlink_exact" else LineageWriter
    real, hit = getattr(owner, after), []

    def cut(self, *args, **event):
        done = real(self, *args, **event)
        if not hit and (after == "unlink_exact" or event["operation"] == "raw_file_deleted"):
            hit.append(True)
            raise KeyboardInterrupt
        return done

    monkeypatch.setattr(owner, after, cut)
    code, source, out, _ = run_apply(tmp_path, capfd, "--raw-retention", "delete")
    assert code == 130 or after == "emit"
    assert not source.exists()
    (event,) = raw_events(out)
    assert (event["operation"], event["parameters"]["when"]) == (
        *("raw_file_deleted", "end_of_apply"),
    )


def test_a_new_file_at_the_name_does_not_hide_the_deletion(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None
) -> None:
    """The record failed, and something then writes a file of that name. The upload was
    seen gone, so that is recorded, and the new file is not touched."""
    emit, hit = LineageWriter.emit, []

    def cut(self, **event):
        if event["operation"] == "raw_file_deleted" and not hit:
            hit.append(True)
            (tmp_path / "in" / "canary.csv").write_text("another file\n", encoding="utf-8")
            full()
        return emit(self, **event)

    monkeypatch.setattr(LineageWriter, "emit", cut)
    code, source, out, _ = run_apply(tmp_path, capfd, "--raw-retention", "delete")
    assert code == 1 and source.read_text(encoding="utf-8") == "another file\n"
    (event,) = raw_events(out)
    assert (event["operation"], event["parameters"]["sha256"]) == ("raw_file_deleted", RAW_SHA)


def test_a_file_put_in_its_place_after_the_note_leaves_no_note(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None
) -> None:
    """The engine did not delete the upload, so nothing may say one waits for its record."""
    write = LocalFolderStorage.write_bytes

    def swap(self, name, data, **options):
        write(self, name, data, **options)
        if name == NOTE:
            other = tmp_path / "in" / "other.csv"
            other.write_text("another file\n", encoding="utf-8")
            os.replace(other, tmp_path / "in" / "canary.csv")

    monkeypatch.setattr(LocalFolderStorage, "write_bytes", swap)
    code, source, out, err = run_apply(tmp_path, capfd, "--raw-retention", "delete")
    assert code == 1 and "[RAW_FILE_CHANGED]" in err
    assert source.read_text(encoding="utf-8") == "another file\n"
    assert {e["parameters"].get("reason") for e in raw_events(out)} == {"changed_since_read"}
    assert not (out / NOTE).exists()


class Fills:
    """After `score`, every free byte of the disk the output folder is on is taken."""

    name, phase = "fills", Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        fill(ctx.lineage.path.parent.parent)
        return ctx


@mac_only
def test_a_real_full_disk_keeps_the_input(tmp_path: Path, capfd, key: None) -> None:
    source = upload(tmp_path)
    with disk(tmp_path, tmp_path / "small"):
        out = tmp_path / "small" / "out"
        inspect(source, out)
        pipeline = default_pipeline()
        pipeline.insert_after("score", Fills())
        capfd.readouterr()
        code = cli.main(apply_args(source, out, "--raw-retention", "delete"), pipeline=pipeline)
        assert code == 1, capfd.readouterr().err
        assert source.read_bytes() == CANARY_FIXTURE.read_bytes()
        assert b"raw_file_deleted" not in (out / "lineage.jsonl").read_bytes()


# --- 2. A served Apply ---


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name, value in child_env().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("DISK_MARK", str(tmp_path / "waiting"))
    folder = tmp_path / "home"
    (folder / "runs").mkdir(parents=True)
    return folder


@pytest.fixture
def server_disk(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """While the list holds True, the server itself can write no record and no event."""
    is_full = [False]
    write, emit = serve._write_json, LineageWriter.emit

    def cut_write(*args, **options):
        if is_full[0]:
            full()
        return write(*args, **options)

    def cut_emit(self, **event):
        if is_full[0]:
            full()
        return emit(self, **event)

    monkeypatch.setattr(serve, "_write_json", cut_write)
    monkeypatch.setattr(LineageWriter, "emit", cut_emit)
    return is_full


def served_apply(
    client, runner, home: Path, monkeypatch, way: str, cut: str, disk_full: list[bool]
) -> str:
    """A real Inspect, then a real Apply whose deletion is cut. With `disk_full` the
    server can write nothing either from the moment the Apply runs."""
    monkeypatch.setenv("DISK_WHEN", way)
    monkeypatch.setenv("DISK_CUT", cut)
    fills_up, disk_full[0] = disk_full[0], False
    run_id = new_run(home, CANARY_FIXTURE, INPUTS)
    assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
    assert client.wait_for_job(run_id)["state"] == "done"
    assert client.request("POST", f"/runs/{run_id}/apply").status == 202
    disk_full[0] = fills_up
    if way == "cancel":
        wait_until(Path(os.environ["DISK_MARK"]).exists)
        assert client.request("POST", f"/runs/{run_id}/cancel").status == 202
    wait_until(lambda: not runner.running())
    return run_id


def notes(home: Path, run_id: str) -> list[str]:
    folder = run_folder(home, run_id)
    return [p.relative_to(folder).as_posix() for p in folder.rglob("*") if "pending" in p.name]


def assert_recorded_once(home: Path, run_id: str, runner, when: str) -> None:
    folder = run_folder(home, run_id)
    assert deletions(home, run_id) == [(RAW_SHA, when)]
    assert (raw_names(home, run_id), notes(home, run_id)) == ([], [])
    kept = [e for e in read_events(folder / "bundle" / "lineage.jsonl") if "not_del" in str(e)]
    assert kept == [], "never said to be kept or not found"
    before = tree(folder)
    runner.sweep()
    assert tree(folder) == before, "once"


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize(
    ("cut", "later"),
    [
        *(("once", "at once"), ("always", "at once"), ("always", "sweep"), ("always", "restart")),
        *(("killed", "at once"), ("killed", "sweep"), ("killed", "restart")),
    ],
)
def test_a_served_deletion_with_no_record_is_recorded_once(
    home: Path, monkeypatch: pytest.MonkeyPatch, server_disk, way: str, cut: str, later: str
) -> None:
    server_disk[0] = later != "at once"
    with in_process(home, command=FULL_DISK) as (client, runner):
        run_id = served_apply(client, runner, home, monkeypatch, way, cut, server_disk)
        assert raw_names(home, run_id) == []
        if later != "at once":
            runner.sweep()
            assert deletions(home, run_id) == [] and len(notes(home, run_id)) == 1
            assert job_of(home, run_id)["state"] == "running", "no space for the last record"
        if later == "sweep":
            server_disk[0] = False
            runner.sweep()
            runner.sweep()
        if later != "restart":
            assert_recorded_once(home, run_id, runner, WHEN[way])
            job = job_of(home, run_id)
            assert job["state"] == ("cancelled" if (way, cut != "killed") == ("cancel", True)
                                    else "failed")  # fmt: skip
            if cut == "killed" and later == "at once":
                assert job["error_code"] == "UNEXPECTED_ERROR", "seen gone, so not unconfirmed"
    if later == "restart":
        server_disk[0] = False
        with in_process(home) as (_, runner):
            assert_recorded_once(home, run_id, runner, WHEN[way])
            assert job_of(home, run_id)["error_code"] == "INTERRUPTED"


@pytest.mark.parametrize("way", WAYS)
def test_a_served_note_that_cannot_be_written_keeps_the_file_for_the_sweep(
    home: Path, monkeypatch: pytest.MonkeyPatch, server_disk, way: str
) -> None:
    server_disk[0] = True
    with in_process(home, command=FULL_DISK) as (client, runner):
        run_id = served_apply(client, runner, home, monkeypatch, way, "note", server_disk)
        runner.sweep()
        assert raw_names(home, run_id) == [CANARY_FIXTURE.name], "kept while nothing can be said"
        assert (deletions(home, run_id), notes(home, run_id)) == ([], [])
        server_disk[0] = False
        runner.sweep()  # job.json, which could not say how the job ended
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]
        assert (raw_names(home, run_id), notes(home, run_id)) == ([], [])
        if way == "end":
            assert job_of(home, run_id)["error_code"] == "RAW_DELETE_FAILED"


def test_a_child_killed_after_its_record_is_not_recorded_again(
    home: Path, monkeypatch: pytest.MonkeyPatch, server_disk
) -> None:
    with in_process(home, command=FULL_DISK) as (client, runner):
        run_id = served_apply(
            client, runner, home, monkeypatch, "end", "killed_recorded", server_disk
        )
        assert_recorded_once(home, run_id, runner, "end_of_apply")


def test_a_child_killed_inside_the_write_of_its_note_leaves_nothing_of_it(
    home: Path, monkeypatch: pytest.MonkeyPatch, server_disk
) -> None:
    with in_process(home, command=FULL_DISK) as (client, runner):
        run_id = served_apply(
            client, runner, home, monkeypatch, "end", "killed_in_note", server_disk
        )
        assert_recorded_once(home, run_id, runner, "after_job")


def test_a_lineage_cut_in_half_puts_the_record_beside_it(
    home: Path, monkeypatch: pytest.MonkeyPatch, server_disk
) -> None:
    with in_process(home, command=FULL_DISK) as (client, runner):
        run_id = served_apply(client, runner, home, monkeypatch, "end", "partial", server_disk)
        folder = run_folder(home, run_id)
        report = verify_chain(folder / "bundle" / "lineage.jsonl")
        assert report.reason == "partial_line", "nothing was glued to the cut line"
        beside = json.loads((folder / "raw_deletion.json").read_bytes())
        assert (beside["job"], beside["when"]) == ("apply", "end_of_apply")
        assert (beside["sha256"], beside["size_bytes"]) == (RAW_SHA, RAW_SIZE)
        assert beside["verified_absent"] is True and notes(home, run_id) == []
        before = tree(folder)
        runner.sweep()
        assert tree(folder) == before
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
    assert assert_deleted(home, run_id)["raw_file"]["sha256"] == RAW_SHA


def applys_note(home: Path, run_id: str, sha: str = RAW_SHA, when: str = "end_of_apply") -> Path:
    path = run_folder(home, run_id) / "bundle" / NOTE
    note = {
        **{"schema": 1, "job": "apply", "when": when, "begun_at": LONG_AGO},
        "folder": (run_folder(home, run_id) / "raw").stat().st_ino,
        "files": [{"sha256": sha, "size_bytes": RAW_SIZE}],
    }
    path.write_text(json.dumps(note), encoding="utf-8")
    return path


def test_a_run_delete_keeps_the_facts_of_applys_note(home: Path) -> None:
    with in_process(home) as (client, _):
        run_id = a_run(home, "apply", "failed", raw=False)
        write_event(home, run_id)
        applys_note(home, run_id)
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
    raw = assert_deleted(home, run_id)["raw_file"]
    assert (raw["sha256"], raw["size_bytes"], raw["verified_absent"]) == (RAW_SHA, RAW_SIZE, True)


def test_a_run_delete_waits_while_applys_note_is_stuck(home: Path) -> None:
    """The run's records say nothing yet, and the note holds a hash (fix round 6, C4)."""
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed", raw=False)
        bundle = applys_note(home, run_id).parent
        bundle.chmod(0o500)
        try:
            with pytest.raises(serve._NotRecordable):
                runner._raw_file_goes(run_folder(home, run_id), run_id)
        finally:
            bundle.chmod(0o700)


def test_a_note_whose_file_is_still_there_is_the_servers_own_deletion(home: Path) -> None:
    """Apply was killed before its unlink. It deleted nothing, so the word is `after_job`."""
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed")
        write_event(home, run_id)
        applys_note(home, run_id)
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]
        assert (raw_names(home, run_id), notes(home, run_id)) == ([], [])


@pytest.mark.parametrize("raw", [True, False])
def test_a_note_that_cannot_be_taken_out_of_the_bundle_waits(home: Path, raw: bool) -> None:
    other = hashlib.sha256(b"another").hexdigest()
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed", raw=raw)
        write_event(home, run_id)
        path = applys_note(home, run_id, sha=other)
        path.parent.chmod(0o500)
        try:
            runner.sweep()
            assert len(raw_names(home, run_id)) == int(raw), "what it names is not settled"
            assert deletions(home, run_id) == []
        finally:
            path.parent.chmod(0o700)
        runner.sweep()
        runner.sweep()
        assert deletions(home, run_id) == [
            (other, "end_of_apply"),
            *([(RAW_SHA, "after_job")] if raw else []),
        ]
        assert notes(home, run_id) == []


@pytest.mark.parametrize("servers", ["whole", "off its shape"])
def test_the_servers_own_note_is_settled_before_applys(home: Path, servers: str) -> None:
    other = hashlib.sha256(b"another").hexdigest()
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed", raw=False)
        write_event(home, run_id)
        applys_note(home, run_id)
        path = a_pending(home, run_id, (other, 7))
        if servers == "off its shape":
            path.write_text("{", encoding="utf-8")
        for _ in range(3):
            runner.sweep()
        expected = [(RAW_SHA, "end_of_apply")]
        if servers == "whole":
            expected.insert(0, (other, "after_job"))
        assert deletions(home, run_id) == expected
        # What is no note is kept beside its name, never written over (fix round 6, C1).
        kept = [path.read_text() for path in run_folder(home, run_id).glob("*.aside")]
        assert kept == (["{"] if servers == "off its shape" else [])
        assert len(notes(home, run_id)) == len(kept)


def test_a_note_behind_a_linked_bundle_is_not_ours(home: Path, tmp_path: Path) -> None:
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed", raw=False)
        applys_note(home, run_id)
        bundle, outside = run_folder(home, run_id) / "bundle", tmp_path / "outside"
        bundle.rename(outside)
        bundle.symlink_to(outside, target_is_directory=True)
        before = tree(outside)
        runner.sweep()
        assert tree(outside) == before and deletions(home, run_id) == []


# --- 3. The writer, and verify-lineage ---


@contextlib.contextmanager
def room_for(path: Path, more: int) -> Iterator[None]:
    """A real write past `more` bytes stops half-way, as on a disk that fills up."""
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (path.stat().st_size + more, limits[1]))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)


@pytest.mark.parametrize("cut", ["half a line", "whole line, not synced", "nothing written"])
def test_a_writer_never_adds_to_a_line_it_did_not_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    path = tmp_path / "lineage.jsonl"
    writer = LineageWriter(path, run_id="r", config_hashes={})
    writer.emit(step="s", operation="first")
    if cut == "whole line, not synced":
        with monkeypatch.context() as patch, pytest.raises(OSError):
            patch.setattr(os, "fsync", full)
            writer.emit(step="s", operation="second")
    else:
        with room_for(path, 50 if cut == "half a line" else 0), pytest.raises(OSError):
            writer.emit(step="s", operation="second")
    before = path.read_bytes()
    if cut == "nothing written":
        writer.emit(step="s", operation="second")
        assert verify_chain(path).ok and verify_chain(path).events == 2
        return
    with pytest.raises(EngineError) as refused:
        writer.emit(step="s", operation="second")
    assert refused.value.code is ErrorCode.LINEAGE_PARTIAL_LINE
    assert path.read_bytes() == before
