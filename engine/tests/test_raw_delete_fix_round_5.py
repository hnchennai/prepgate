# SPDX-License-Identifier: Apache-2.0
"""Slice 5b, fix round 5, the engine's items. Synthetic data only.

- B1. A raw file is said to be gone only when its name is not found in the folder it was
  in, and that folder can be read. The refusals here are the system's own: a folder with
  no permission, a folder that went and left an empty one, a disk that was ejected.
- B2. A run delete whose raw file's deletion cannot be recorded waits.
- S1 to S4 and N1. (`verify-lineage`'s own table is in `test_serve_2b1_fix_round_1.py`.)
"""

import errno
import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from apply_helpers import inspect
from canary.sentinels import CANARY_FIXTURE
from prepgate_engine import cli, serve
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.lineage import LineageWriter, read_events, verify_chain
from prepgate_engine.steps import default_pipeline
from prepgate_engine.storage import LocalFolderStorage
from serve_helpers import in_process, run_folder
from test_raw_delete_recorded import (
    FULL_DISK,
    NOTE,
    applys_note,
    home,
    key,
    note_facts,
    notes,
    served_apply,
    server_disk,
    the_pipeline,
)
from test_raw_retention import apply_args, raw_events, upload
from test_serve_delete import (
    RAW_SHA,
    RAW_SIZE,
    a_run,
    assert_deleted,
    assert_refused,
    record_of,
    tree,
    wait_until,
)
from test_serve_delete_fix_round_1 import (
    NOT_CONFIRMED,
    a_pending,
    deletions,
    disk,
    mac_only,
    write_event,
)
from test_serve_delete_fix_round_2 import raw_names

__all__ = ["home", "key", "server_disk"]  # fixtures

RAW = CANARY_FIXTURE.read_bytes()


# --- B1. Gone is what was seen gone ---


def lose(folder: Path, how: str) -> Callable[[], None]:
    """Make `folder` one that says nothing of what it held. Returns the way back."""
    if how == "no permission":
        folder.chmod(0)
        return lambda: folder.chmod(0o700)
    # What a disk leaves when it goes: an empty folder at the same path.
    away = folder.with_name(folder.name + "-away")
    folder.rename(away)
    folder.mkdir()

    def back() -> None:
        folder.rmdir()
        away.rename(folder)

    return back


def at_the_unlink(monkeypatch: pytest.MonkeyPatch, act: Callable[[], None], when: str) -> None:
    unlink = LocalFolderStorage.unlink_exact
    hit: list[bool] = []

    def cut(self, name):
        first = not hit
        hit.append(True)
        if first and when == "before":
            act()
        unlink(self, name)
        if first and when == "after":
            act()

    monkeypatch.setattr(LocalFolderStorage, "unlink_exact", cut)


HOWS = ["no permission", "another folder"]


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("way", ["end", "failure", "cancel"])
def test_a_deletion_that_did_not_happen_is_not_recorded(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None, way: str, how: str
) -> None:
    source, out = upload(tmp_path), tmp_path / "out"
    inspect(source, out)
    back: list[Callable[[], None]] = []
    at_the_unlink(monkeypatch, lambda: back.append(lose(source.parent, how)), "before")
    capfd.readouterr()
    code = cli.main(
        apply_args(source, out, "--raw-retention", "delete"), pipeline=the_pipeline(way)
    )
    back[0]()
    assert source.read_bytes() == RAW, "the file is whole"
    assert code == (130 if way == "cancel" else 1)
    assert raw_events(out) == [], "neither deleted nor not found: it is not known"
    assert note_facts(out / NOTE)["sha256"] == RAW_SHA
    err = capfd.readouterr().err
    assert "raw_file_deleted" not in err and "raw_folder_unreadable" in err


@pytest.mark.parametrize("how", HOWS)
def test_a_deletion_that_cannot_be_looked_at_is_not_recorded(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None, how: str
) -> None:
    source, out = upload(tmp_path), tmp_path / "out"
    inspect(source, out)
    back: list[Callable[[], None]] = []
    at_the_unlink(monkeypatch, lambda: back.append(lose(source.parent, how)), "after")
    code = cli.main(apply_args(source, out, "--raw-retention", "delete"))
    back[0]()
    assert code == 1 and "[RAW_DELETE_FAILED]" in capfd.readouterr().err
    assert raw_events(out) == [] and not source.exists()
    assert note_facts(out / NOTE)["sha256"] == RAW_SHA


@mac_only
def test_an_ejected_disk_is_no_deletion(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None
) -> None:
    out = tmp_path / "out"
    with disk(tmp_path, tmp_path / "in") as eject:
        source = upload(tmp_path)
        inspect(source, out)
        at_the_unlink(monkeypatch, eject, "before")
        assert cli.main(apply_args(source, out, "--raw-retention", "delete")) == 1
    assert raw_events(out) == []
    assert note_facts(out / NOTE)["sha256"] == RAW_SHA


def test_an_unlink_that_is_refused_says_the_file_stays(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None
) -> None:
    """The folder can be read and not written: the file is seen there, so nothing is said
    to be gone and the log says it was kept."""
    source, out = upload(tmp_path), tmp_path / "out"
    inspect(source, out)
    at_the_unlink(monkeypatch, lambda: source.parent.chmod(0o500), "before")
    try:
        code = cli.main(apply_args(source, out, "--raw-retention", "delete"))
    finally:
        source.parent.chmod(0o700)
    assert code == 1 and source.read_bytes() == RAW and raw_events(out) == []
    err = capfd.readouterr().err
    assert "raw_file_kept" in err and "[RAW_DELETE_FAILED]" in err


def test_an_unlink_refused_once_is_tried_again_by_the_same_run(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None
) -> None:
    source, out = upload(tmp_path), tmp_path / "out"
    inspect(source, out)
    unlink, hit = LocalFolderStorage.unlink_exact, []

    def refused_once(self, name):
        if not hit:
            hit.append(True)
            raise PermissionError(errno.EPERM, "")
        unlink(self, name)

    monkeypatch.setattr(LocalFolderStorage, "unlink_exact", refused_once)
    assert cli.main(apply_args(source, out, "--raw-retention", "delete")) == 1
    (event,) = raw_events(out)
    assert (event["operation"], event["parameters"]["when"]) == (
        "raw_file_deleted",
        "after_failure",
    )
    assert not source.exists() and not (out / NOTE).exists()


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("job", ["failed apply", "expired"])
def test_the_server_claims_nothing_it_did_not_see(
    home: Path, monkeypatch: pytest.MonkeyPatch, how: str, when: str, job: str
) -> None:
    clock = lambda: datetime.now(UTC) + timedelta(hours=3)  # noqa: E731
    with in_process(home, clock=clock) as (_, runner):
        run_id = a_run(home, *(("apply", "failed") if job == "failed apply" else ()))
        write_event(home, run_id)
        folder = run_folder(home, run_id)
        back: list[Callable[[], None]] = []
        at_the_unlink(monkeypatch, lambda: back.append(lose(folder / "raw", how)), when)
        runner.sweep()
        runner.sweep()
        try:
            assert deletions(home, run_id) == [], "it was not seen gone"
            assert "delete_failed" not in (folder / "bundle" / "lineage.jsonl").read_text()
            assert notes(home, run_id) == [NOTE], "the facts wait"
            if job == "expired":
                assert json.loads((folder / "expired.json").read_bytes())["raw_deleted"] is not True
        finally:
            back[0]()
        assert len(raw_names(home, run_id)) == (1 if when == "before" else 0)
        runner.sweep()
        runner.sweep()
        assert deletions(home, run_id) == [
            (RAW_SHA, "after_job" if job == "failed apply" else "idle_limit")
        ]
        assert (raw_names(home, run_id), notes(home, run_id)) == ([], [])
        if job == "expired":
            assert json.loads((folder / "expired.json").read_bytes())["raw_deleted"] is True


def test_two_of_three_seen_gone_do_not_answer_for_the_third(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no lineage one record stands for several files, so it waits for all of them."""
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed")
        raw = run_folder(home, run_id) / "raw"
        (raw / "a.csv").write_bytes(b"a\n")
        (raw / "b.csv").write_bytes(b"b\n")
        unlink = LocalFolderStorage.unlink_exact

        def last_unknown(self, name):
            if name == CANARY_FIXTURE.name:
                raw.chmod(0)
            unlink(self, name)

        with monkeypatch.context() as patch:
            patch.setattr(LocalFolderStorage, "unlink_exact", last_unknown)
            runner.sweep()
        raw.chmod(0o700)
        assert deletions(home, run_id) == [] and notes(home, run_id) == [NOTE]
        runner.sweep()
        assert raw_names(home, run_id) == [] and notes(home, run_id) == []
        assert deletions(home, run_id) == [(None, "after_job")]


def test_a_served_apply_whose_raw_folder_went_is_not_settled_from_an_empty_one(
    home: Path, monkeypatch: pytest.MonkeyPatch, server_disk
) -> None:
    """Apply left its note, and `raw/` is now the empty folder a disk leaves behind."""
    server_disk[0] = True
    with in_process(home, command=FULL_DISK) as (client, runner):
        run_id = served_apply(client, runner, home, monkeypatch, "end", "killed", server_disk)
        back = lose(run_folder(home, run_id) / "raw", "another folder")
        server_disk[0] = False
        for _ in range(3):
            runner.sweep()
        assert deletions(home, run_id) == [] and len(notes(home, run_id)) == 1
        back()
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "end_of_apply")]
        assert notes(home, run_id) == []


@pytest.mark.parametrize("how", ["missing", "a link"])
def test_no_raw_folder_does_not_say_that_the_file_was_deleted(
    home: Path, tmp_path: Path, how: str
) -> None:
    """The file is whole in the folder that was moved away. An expired run says so."""
    with in_process(home) as (_, runner):
        run_id = a_run(home, "inspect", "done")
        write_event(home, run_id)
        raw = run_folder(home, run_id) / "raw"
        raw.rename(tmp_path / "moved")
        if how == "a link":
            raw.symlink_to(tmp_path / "moved")
        for _ in range(2):
            runner.sweep()
            expired = json.loads((run_folder(home, run_id) / "expired.json").read_bytes())
            assert expired["raw_deleted"] is False
            assert "already_absent" not in (raw.parent / "bundle" / "lineage.jsonl").read_text()
        # Back in its place, it goes, and that is recorded.
        if how == "a link":
            raw.unlink()
        (tmp_path / "moved").rename(raw)
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "idle_limit")]
        expired = json.loads((run_folder(home, run_id) / "expired.json").read_bytes())
        assert expired["raw_deleted"] is True


def test_a_bundle_that_cannot_be_looked_at_may_hold_a_note(home: Path) -> None:
    """The failure is on record beside it, so nothing else has to look in the bundle."""
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed")
        beside = {"schema": 1, "job": "apply", "when": "after_job", "verified_absent": False}
        path = run_folder(home, run_id) / "raw_deletion.json"
        path.write_text(json.dumps({**beside, "reason": "delete_failed"}), encoding="utf-8")
        bundle = applys_note(home, run_id, sha=hashlib.sha256(b"another").hexdigest()).parent
        bundle.chmod(0)
        try:
            runner.sweep()
            assert raw_names(home, run_id) == [CANARY_FIXTURE.name], "a note may name it"
        finally:
            bundle.chmod(0o700)
        runner.sweep()
        runner.sweep()
        assert (raw_names(home, run_id), notes(home, run_id)) == ([], [])


@pytest.mark.parametrize("how", [*HOWS, "no search", "no folder"])
def test_absent_is_a_name_not_found_in_the_same_readable_folder(tmp_path: Path, how: str) -> None:
    root = tmp_path / "root"
    storage = LocalFolderStorage(root)
    (root / "there").write_bytes(b"x")
    (root / "dangling").symlink_to("nowhere")
    assert [storage.absent(name) for name in ("there", "dangling", "gone")] == [False, False, True]
    if how == "no folder":
        root.rename(tmp_path / "moved")
    elif how == "no search":
        root.chmod(0o400)  # it opens, and no name in it can be looked at
    else:
        lose(root, how)
    try:
        assert [storage.absent(name) for name in ("there", "gone")] == [None, None]
    finally:
        if root.exists():
            root.chmod(0o700)


# --- B2. A run delete that cannot be recorded waits ---


def no_note(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """While the list holds True, the server cannot write the note, and nothing else fails."""
    full, write = [True], serve._write_json

    def cut(folder, name, record):
        if full[0] and name == NOTE:
            raise OSError(errno.ENOSPC, "")
        write(folder, name, record)

    monkeypatch.setattr(serve, "_write_json", cut)
    return full


@pytest.mark.parametrize("lineage", [True, False])
@pytest.mark.parametrize("ends", ["the sweep", "a second press", "a restart"])
def test_a_run_delete_waits_until_its_raw_files_deletion_can_be_recorded(
    home: Path, monkeypatch: pytest.MonkeyPatch, lineage: bool, ends: str
) -> None:
    full = no_note(monkeypatch)
    every = {"sweep_seconds": 0.1} if ends == "the sweep" else {}
    run_id = a_run(home)
    if lineage:
        write_event(home, run_id)
    before = tree(run_folder(home, run_id))
    with in_process(home, **every) as (client, runner):
        for _ in range(2):
            assert_refused(client.request("DELETE", f"/runs/{run_id}"), serve.DELETE_UNFINISHED)
            assert tree(run_folder(home, run_id)) == before, "all of it where it was"
            record = record_of(home, run_id)
            assert (record["state"], record["raw_file"]) == ("not_finished", None)
            wait_until(lambda: not runner._busy)
        # As for every waiting delete: the run is on record as going, and takes nothing.
        assert_refused(client.request("POST", f"/runs/{run_id}/apply"), serve.RUN_DELETING)
        if ends != "a restart":
            full[0] = False
        if ends == "a second press":
            assert client.request("DELETE", f"/runs/{run_id}").status == 200
        if ends == "the sweep":
            wait_until(lambda: record_of(home, run_id)["state"] == "deleted")
    if ends == "a restart":
        with in_process(home):
            assert tree(run_folder(home, run_id)) == before, "it still waits"
        full[0] = False
        with in_process(home):
            pass
    raw = assert_deleted(home, run_id)["raw_file"]
    assert (raw["sha256"], raw["size_bytes"], raw["verified_absent"]) == (RAW_SHA, RAW_SIZE, True)


@pytest.mark.parametrize("why", ["a second name", "unreadable"])
def test_a_run_delete_does_not_wait_for_a_file_it_could_not_confirm_anyway(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """ADR 58: the record can be written, and it says "not confirmed"."""
    no_note(monkeypatch)
    with in_process(home) as (client, _):
        run_id = a_run(home)
        raw = run_folder(home, run_id) / "raw" / CANARY_FIXTURE.name
        if why == "unreadable":
            raw.chmod(0)
        else:
            os.link(raw, tmp_path / "second-name.csv")
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
    assert assert_deleted(home, run_id)["raw_file"] == NOT_CONFIRMED


def test_a_sweep_that_cannot_write_the_note_still_records_its_failure_once(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a run delete waits in silence: its own record says that it is not finished."""
    full = no_note(monkeypatch)
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed")
        write_event(home, run_id)
        lineage = run_folder(home, run_id) / "bundle" / "lineage.jsonl"
        for _ in range(2):
            runner.sweep()
            assert lineage.read_text().count('"reason":"delete_failed"') == 1
        full[0] = False
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]


def test_a_run_delete_waits_while_applys_note_cannot_be_taken_out(home: Path) -> None:
    """Nothing in `raw/` can be recorded before what the note names is settled."""
    other = hashlib.sha256(b"another").hexdigest()
    with in_process(home) as (client, runner):
        run_id = a_run(home, "apply", "failed")
        write_event(home, run_id)
        bundle = applys_note(home, run_id, sha=other).parent
        before = tree(run_folder(home, run_id))
        bundle.chmod(0o500)
        try:
            assert_refused(client.request("DELETE", f"/runs/{run_id}"), serve.DELETE_UNFINISHED)
            assert tree(run_folder(home, run_id)) == before
        finally:
            bundle.chmod(0o700)
        runner.finish_deletes()
    raw = assert_deleted(home, run_id)["raw_file"]
    assert (raw["sha256"], raw["verified_absent"]) == (None, True), "two files went"


# --- S1. The honest logs, made by the engine itself ---


@pytest.mark.parametrize("cut", ["note", "killed_before"])
def test_a_deletion_the_server_made_after_a_failed_step_verifies(
    home: Path, capfd, monkeypatch: pytest.MonkeyPatch, server_disk, cut: str
) -> None:
    """`note`: neither the note nor an event could be written. `killed_before`: SIGKILL
    between the failed step's event and the unlink."""
    server_disk[0] = cut == "note"
    with in_process(home, command=FULL_DISK) as (client, runner):
        run_id = served_apply(client, runner, home, monkeypatch, "failure", cut, server_disk)
        server_disk[0] = False
        runner.sweep()
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]
    lineage = run_folder(home, run_id) / "bundle" / "lineage.jsonl"
    ends = [event["operation"] for event in read_events(lineage)][-2:]
    assert ends == ["step_failed", "raw_file_deleted"]
    capfd.readouterr()
    assert cli.main(["verify-lineage", str(lineage)]) == 3
    assert "NOT ANCHORED" in capfd.readouterr().out


# --- S2. Something else at the note's name ---

THINGS = ["link to the raw file", "link to the lineage", "dangling link", "folder", "pipe"]


def put(path: Path, what: str, run: Path) -> None:
    if what == "folder":
        path.mkdir()
        (path / "keep.txt").write_text("synthetic", encoding="utf-8")
    elif what == "pipe":
        os.mkfifo(path)
    else:
        raw = run / "raw" / CANARY_FIXTURE.name
        targets = {"link to the raw file": raw, "dangling link": run / "nowhere"}
        path.symlink_to(targets.get(what, run / "bundle" / "lineage.jsonl"))


@pytest.mark.parametrize("where", ["bundle", "."])
@pytest.mark.parametrize("what", THINGS)
def test_what_is_not_a_note_is_not_followed_and_stops_no_deletion(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str, where: str
) -> None:
    seen: list[bytes] = []
    unlink = LocalFolderStorage.unlink_exact

    def watched(self, name):
        seen.append((self.root / name).read_bytes())
        unlink(self, name)

    monkeypatch.setattr(LocalFolderStorage, "unlink_exact", watched)
    with in_process(home) as (client, runner):
        for way in ("sweep", "delete"):
            run_id = a_run(home, "apply", "failed")
            write_event(home, run_id)
            folder = run_folder(home, run_id)
            put(folder / where / NOTE, what, folder)
            if way == "sweep":
                runner.sweep()
                assert deletions(home, run_id) == [(RAW_SHA, "after_job")]
                assert not (folder / "nowhere").exists()
                assert verify_chain(folder / "bundle" / "lineage.jsonl").ok
                before = tree(folder)
                runner.sweep()
                assert tree(folder) == before, "once"
            else:
                assert client.request("DELETE", f"/runs/{run_id}").status == 200
                assert assert_deleted(home, run_id)["raw_file"]["sha256"] == RAW_SHA
    assert seen == [RAW, RAW], "the raw file was whole until it went"


@pytest.mark.parametrize("where", ["bundle", "."])
@pytest.mark.parametrize("what", ["link to the lineage", "folder", "pipe"])
def test_what_is_not_a_note_does_not_put_a_recorded_deletion_in_doubt(
    home: Path, what: str, where: str
) -> None:
    with in_process(home) as (client, runner):
        run_id = a_run(home, "apply", "failed")
        write_event(home, run_id)
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]
        folder = run_folder(home, run_id)
        put(folder / where / NOTE, what, folder)
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
    raw = assert_deleted(home, run_id)["raw_file"]
    assert (raw["sha256"], raw["verified_absent"]) == (RAW_SHA, True)


def test_applys_note_is_settled_when_a_folder_has_its_name_beside_raw(home: Path) -> None:
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed", raw=False)
        write_event(home, run_id)
        applys_note(home, run_id)
        folder = run_folder(home, run_id)
        put(folder / NOTE, "folder", folder)
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "end_of_apply")]
        assert not (folder / NOTE).exists() and not (folder / "bundle" / NOTE).exists()
        assert [(path / "keep.txt").exists() for path in folder.glob("*.aside")] == [True]


def test_applys_note_replaces_a_link_put_at_its_name_while_it_ran(
    tmp_path: Path, capfd, key: None
) -> None:
    class Plants:
        name, phase = "plants", Phase.APPLY

        def run(self, ctx: RunContext) -> RunContext:
            (ctx.lineage.path.parent / NOTE).symlink_to(ctx.lineage.path)
            return ctx

    source, out = upload(tmp_path), tmp_path / "out"
    inspect(source, out)
    pipeline = default_pipeline()
    pipeline.insert_after("score", Plants())
    code = cli.main(apply_args(source, out, "--raw-retention", "delete"), pipeline=pipeline)
    assert code == 0, capfd.readouterr().err
    assert verify_chain(out / "lineage.jsonl").ok and not os.path.lexists(out / NOTE)
    assert [e["operation"] for e in raw_events(out)] == ["raw_file_deleted"]


def test_storage_writes_and_deletes_a_name_never_what_a_link_there_points_to(
    tmp_path: Path,
) -> None:
    storage = LocalFolderStorage(tmp_path / "root")
    target = storage.root / "target"
    target.write_bytes(b"keep")
    for name in ("written", "deleted"):
        (storage.root / name).symlink_to(target)
    storage.write_bytes("written", b"new", overwrite=True)
    storage.delete("deleted")
    assert target.read_bytes() == b"keep"
    assert (storage.root / "written").read_bytes() == b"new"
    assert not (storage.root / "written").is_symlink()
    assert not os.path.lexists(storage.root / "deleted")


# --- S3. A cut line is no record ---


@pytest.mark.parametrize("whose", ["the server's", "Apply's"])
def test_an_event_cut_right_before_its_newline_is_not_a_record(home: Path, whose: str) -> None:
    when = "after_job" if whose == "the server's" else "end_of_apply"
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed", raw=False)
        path = run_folder(home, run_id) / "bundle" / "lineage.jsonl"
        writer = LineageWriter(path, run_id=run_id, config_hashes={})
        facts = {"sha256": RAW_SHA, "size_bytes": RAW_SIZE, "verified_absent": True, "when": when}
        at = {"retention": "delete", "deleted_at": "2026-12-26T10:00:00+00:00"}
        writer.emit(step="raw_file", operation="raw_file_deleted", parameters={**facts, **at})
        path.write_bytes(path.read_bytes()[:-1])
        if whose == "Apply's":
            applys_note(home, run_id)
        else:
            a_pending(home, run_id, (RAW_SHA, RAW_SIZE))
        runner.sweep()
        beside = json.loads((run_folder(home, run_id) / "raw_deletion.json").read_bytes())
        assert (beside["sha256"], beside["when"]) == (RAW_SHA, when)
        assert beside["verified_absent"] is True and notes(home, run_id) == []


# --- S4. An old note and a new Apply ---


@pytest.mark.parametrize("retention", ["delete", "keep"])
@pytest.mark.parametrize("what", ["a note", "folder"])
def test_apply_does_not_start_over_an_old_note(
    tmp_path: Path, capfd, key: None, retention: str, what: str
) -> None:
    source, out = upload(tmp_path), tmp_path / "out"
    inspect(source, out)
    if what == "a note":
        (out / NOTE).write_text('{"schema": 1}', encoding="utf-8")
    else:
        put(out / NOTE, what, out)
    before = tree(out)
    capfd.readouterr()
    assert cli.main(apply_args(source, out, "--raw-retention", retention)) == 1
    assert "[APPLY_ALREADY_RUN]" in capfd.readouterr().err
    assert tree(out) == before and source.read_bytes() == RAW, "nothing lost, nothing changed"


# --- N1. A Ctrl-C between the write and the count ---


def test_a_ctrl_c_right_after_a_line_never_writes_it_twice(tmp_path: Path) -> None:
    class Interrupts(list):
        def append(self, item: object) -> None:
            raise KeyboardInterrupt

    path = tmp_path / "lineage.jsonl"
    writer = LineageWriter(path, run_id="r", config_hashes={})
    writer.emit(step="s", operation="first")
    writer._emitted = Interrupts()
    with pytest.raises(KeyboardInterrupt):
        writer.emit(step="s", operation="second")
    writer._emitted = []
    with pytest.raises(Exception, match="LINEAGE_PARTIAL_LINE"):
        writer.emit(step="s", operation="second")
    assert verify_chain(path).ok and verify_chain(path).events == 2
