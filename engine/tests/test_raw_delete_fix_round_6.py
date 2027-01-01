# SPDX-License-Identifier: Apache-2.0
"""Slice 5b, fix round 6, the engine's items. Synthetic data only.

- C1. A note that cannot be read is not "no note". The refusals are the system's own.
- C2. A deletion is claimed only for the file that was hashed. The program that moves the
  file is a real second process, run to its end at the moment of the unlink.
- C3. A run that expired with no `raw/` to look in says so in its log.
- C4. A run delete waits for a hash that a note already holds.
- C5. A file whose deletion could not be confirmed is not deleted. N1: a note that stays.
"""

import errno
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from apply_helpers import inspect
from canary.sentinels import CANARY_FIXTURE, assert_no_sentinels
from prepgate_engine import cli, serve
from prepgate_engine.lineage import LineageWriter, read_events
from prepgate_engine.pack.build import REASONS
from prepgate_engine.storage import Fate, LocalFolderStorage
from serve_helpers import in_process, new_run, run_folder
from test_raw_delete_fix_round_5 import at_the_unlink
from test_raw_delete_recorded import NOTE, WAYS, applys_note, home, key, notes, the_pipeline
from test_raw_retention import apply_args, raw_events, run_apply, upload
from test_serve_delete import (
    INPUTS,
    RAW_SHA,
    RAW_SIZE,
    a_run,
    assert_deleted,
    assert_refused,
    record_of,
    tree,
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

__all__ = ["home", "key"]  # fixtures

RAW = CANARY_FIXTURE.read_bytes()


def late() -> datetime:
    return datetime.now(UTC) + timedelta(hours=3)


def reasons(home: Path, run_id: str) -> list[object]:
    """Why a file was not deleted, from both places a record can be in."""
    folder = run_folder(home, run_id)
    events = read_events(folder / "bundle" / "lineage.jsonl")
    found = [e["parameters"]["reason"] for e in events if e["operation"] == "raw_file_not_deleted"]
    beside = folder / "raw_deletion.json"
    if beside.is_file():
        found.append(json.loads(beside.read_bytes())["reason"])
    return [reason for reason in found if reason not in ("local_run", None)]


# --- C1. A note that cannot be read ---


@pytest.mark.parametrize("where", ["beside raw", "in the bundle"])
@pytest.mark.parametrize("raw", ["there", "gone"])
def test_nothing_goes_while_the_note_cannot_be_read(home: Path, where: str, raw: str) -> None:
    with in_process(home) as (client, runner):
        run_id = a_run(home, "apply", "failed", raw=raw == "there")
        write_event(home, run_id)
        if where == "beside raw":
            note, when = a_pending(home, run_id, (RAW_SHA, RAW_SIZE), when="after_job"), "after_job"
        else:
            note, when = applys_note(home, run_id), "end_of_apply"
        words = note.read_bytes()
        note.chmod(0)
        for _ in range(3):
            runner.sweep()
        assert_refused(client.request("DELETE", f"/runs/{run_id}"), serve.DELETE_UNFINISHED)
        assert deletions(home, run_id) == []
        assert len(raw_names(home, run_id)) == (1 if raw == "there" else 0)
        (left,) = notes(home, run_id)
        assert Path(left).name == NOTE
        note = run_folder(home, run_id) / left
        note.chmod(0o600)
        assert note.read_bytes() == words, "the facts are whole"
        if raw == "gone":
            runner.finish_deletes()
            facts = assert_deleted(home, run_id)["raw_file"]
            assert (facts["sha256"], facts["verified_absent"]) == (RAW_SHA, True), when


@pytest.mark.parametrize("read", [1, 2, 3])
@pytest.mark.parametrize("raw", ["there", "gone"])
def test_one_failed_read_of_the_note_loses_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch, raw: str, read: int
) -> None:
    real, count = serve.read_small, []

    def fails_once(path: Path, limit: int) -> bytes:
        if path.name == NOTE:
            count.append(True)
            if len(count) == read:
                raise OSError(errno.EIO, "")
        return real(path, limit)

    monkeypatch.setattr(serve, "read_small", fails_once)
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed", raw=raw == "there")
        write_event(home, run_id)
        a_pending(home, run_id, (RAW_SHA, RAW_SIZE))
        count.clear()
        for _ in range(4):
            runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")], "once"
        assert (raw_names(home, run_id), notes(home, run_id)) == ([], [])


@pytest.mark.parametrize("look", [1, 2, 3])
def test_one_failed_look_for_the_note_writes_nothing_over_it(
    home: Path, monkeypatch: pytest.MonkeyPatch, look: int
) -> None:
    """It names another file than the one in `raw/`, so a note over it would lose a hash."""
    other = hashlib.sha256(b"another").hexdigest()
    real, count = serve._note_at, []

    def not_known_once(folder: Path) -> bool | None:
        if folder.name != "bundle":
            count.append(True)
            if len(count) == look:
                return None
        return real(folder)

    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed")
        write_event(home, run_id)
        a_pending(home, run_id, (other, 7))
        monkeypatch.setattr(serve, "_note_at", not_known_once)
        for _ in range(4):
            runner.sweep()
        assert len(count) >= look
        assert sorted(deletions(home, run_id)) == sorted(
            [(other, "after_job"), (RAW_SHA, "after_job")]
        )
        assert (raw_names(home, run_id), notes(home, run_id)) == ([], [])


NOT_NOTES = {
    "words": b"synthetic words",
    "another shape": b'{"schema": 2, "files": []}',
    "too long": b" " * 5000,
}


@pytest.mark.parametrize("where", [".", "bundle"])
@pytest.mark.parametrize("what", NOT_NOTES)
def test_a_file_that_is_no_note_is_kept_beside_it_and_stops_no_deletion(
    home: Path, caplog, what: str, where: str
) -> None:
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed")
        write_event(home, run_id)
        folder = run_folder(home, run_id)
        (folder / where / NOTE).write_bytes(NOT_NOTES[what])
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]
        (aside,) = folder.rglob("*.aside")
        assert aside.read_bytes() == NOT_NOTES[what], "nothing is lost"
        assert "raw_note_set_aside" in caplog.messages, "and not in silence"
        before = tree(folder)
        runner.sweep()
        assert tree(folder) == before, "once"


@pytest.mark.parametrize("record", ["raw_deletion.json", "bundle/lineage.jsonl"])
def test_a_record_that_cannot_be_read_is_not_no_record(home: Path, record: str) -> None:
    """The deletion is on record and only the note stayed. Settled blind, it would be
    recorded twice."""
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed")
        if record == "bundle/lineage.jsonl":
            write_event(home, run_id)
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]
        if record == "raw_deletion.json":
            write_event(home, run_id)
        a_pending(home, run_id, (RAW_SHA, RAW_SIZE))
        path = run_folder(home, run_id) / record
        path.chmod(0)
        for _ in range(2):
            runner.sweep()
        path.chmod(0o600)
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]
        assert notes(home, run_id) == [NOTE], "not settled yet"
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]
        assert notes(home, run_id) == []


# --- C2. Only the file that was hashed ---

MOVES = {
    # The unlink then finds nothing.
    "moved": "os.rename(sys.argv[1], sys.argv[2])",
    # The unlink then takes the other file, and reports success.
    "moved and replaced": "os.rename(sys.argv[1], sys.argv[2]); open(sys.argv[1], 'x').close()",
    "given a second name": "os.link(sys.argv[1], sys.argv[2])",
}


def another_program(how: str, source: Path, to: Path) -> Callable[[], None]:
    def acts() -> None:
        command = [sys.executable, "-c", f"import os, sys; {MOVES[how]}", str(source), str(to)]
        subprocess.run(command, check=True, timeout=60)

    return acts


@pytest.mark.parametrize("how", MOVES)
@pytest.mark.parametrize("way", WAYS)
def test_apply_does_not_claim_a_file_another_program_moved(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None, way: str, how: str
) -> None:
    source, out, taken = upload(tmp_path), tmp_path / "out", tmp_path / "taken.csv"
    inspect(source, out)
    at_the_unlink(monkeypatch, another_program(how, source, taken), "before")
    code = cli.main(
        apply_args(source, out, "--raw-retention", "delete"), pipeline=the_pipeline(way)
    )
    assert code == (130 if way == "cancel" else 1)
    assert taken.read_bytes() == RAW, "the contents are still there"
    (event,) = raw_events(out)
    assert (event["operation"], event["parameters"]["reason"]) == ("raw_file_not_deleted", "moved")
    assert not (out / NOTE).exists(), "nothing may claim it later"
    err = capfd.readouterr().err
    assert "raw_file_deleted" not in err and str(taken) not in err
    assert_no_sentinels([out / "lineage.jsonl", err])
    assert cli.main(["verify-lineage", str(out / "lineage.jsonl")]) == 3


@pytest.mark.parametrize("how", ["moved and replaced", "given a second name"])
def test_a_program_that_takes_every_new_file_gets_no_false_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: None, how: str
) -> None:
    """It takes any file the engine makes in `raw/` as well, in the same moment, as a program
    that never rests did to 4 in 10 of them. What the disk can tell is not learned from a file."""
    source, out, taken = upload(tmp_path), tmp_path / "out", tmp_path / "taken.csv"
    inspect(source, out)
    unlink = Path.unlink

    def taken_too(self: Path, missing_ok: bool = False) -> None:
        if self.parent == source.parent and self.name.startswith(".prepgate"):
            os.rename(self, tmp_path / self.name)
        else:
            unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", taken_too)
    at_the_unlink(monkeypatch, another_program(how, source, taken), "before")
    assert cli.main(apply_args(source, out, "--raw-retention", "delete")) == 1
    assert taken.read_bytes() == RAW
    assert [e["parameters"]["reason"] for e in raw_events(out)] == ["moved"]


@pytest.mark.parametrize(
    ("names_allowed", "unlinked", "fate"),
    [
        (1, True, Fate.GONE),
        (1, False, Fate.MOVED),
        (32767, True, Fate.MOVED),
        (-1, True, Fate.MOVED),
        (None, True, Fate.MOVED),
    ],
)
def test_the_free_name_decides_only_on_a_disk_where_a_file_has_one_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    names_allowed: int | None,
    unlinked: bool,
    fate: Fate,
) -> None:
    """The file has a name elsewhere. A disk that gives no answer is not one that cannot tell."""

    def asked(handle: int, name: str) -> int:
        assert name == "PC_LINK_MAX"
        if names_allowed is None:
            raise OSError(errno.EINVAL, "")
        return names_allowed

    monkeypatch.setattr(os, "fpathconf", asked)
    storage = LocalFolderStorage(tmp_path / "raw")
    (storage.root / "a.csv").write_bytes(RAW)
    with (storage.root / "a.csv").open("rb") as file:
        os.rename(storage.root / "a.csv", tmp_path / "taken.csv")
        assert storage.fate("a.csv", file, unlinked=unlinked) is fate
    assert list(storage.root.iterdir()) == []


@pytest.mark.parametrize("how", MOVES)
@pytest.mark.parametrize("job", ["failed apply", "expired", "run delete"])
@pytest.mark.parametrize("lineage", [True, False])
def test_the_server_does_not_claim_a_file_another_program_moved(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job: str, how: str, lineage: bool
) -> None:
    taken = tmp_path / "taken.csv"
    with in_process(home) as (client, runner):
        run_id = a_run(home, *(("apply", "failed") if job == "failed apply" else ()))
        if lineage:
            write_event(home, run_id)
        source = run_folder(home, run_id) / "raw" / CANARY_FIXTURE.name
        at_the_unlink(monkeypatch, another_program(how, source, taken), "before")
        if job == "run delete":
            assert client.request("DELETE", f"/runs/{run_id}").status == 200
            assert assert_deleted(home, run_id)["raw_file"] == NOT_CONFIRMED
        else:
            runner._clock = late
            for _ in range(3):
                runner.sweep()
                assert deletions(home, run_id) == []
                assert notes(home, run_id) == []
            if lineage:
                assert reasons(home, run_id) == ["moved"], "once"
            else:
                beside = json.loads((run_folder(home, run_id) / "raw_deletion.json").read_bytes())
                assert (beside["reason"], beside["verified_absent"]) == ("moved", False)
    assert taken.read_bytes() == RAW


def test_a_file_moved_on_a_retry_is_recorded_too(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first try was refused and is on record. A retry records only how it ended."""
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed")
        write_event(home, run_id)
        raw = run_folder(home, run_id) / "raw"
        raw.chmod(0o500)
        runner.sweep()
        raw.chmod(0o700)
        assert reasons(home, run_id) == ["delete_failed"]
        source = raw / CANARY_FIXTURE.name
        at_the_unlink(monkeypatch, another_program("moved", source, tmp_path / "taken"), "before")
        for _ in range(2):
            runner.sweep()
        assert reasons(home, run_id) == ["delete_failed", "moved"]
        assert deletions(home, run_id) == [] and notes(home, run_id) == []


def test_a_moved_file_with_no_room_for_its_record_is_never_claimed(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note goes before the record, so a full disk between the two claims nothing."""

    def no_room(*_: object, **__: object) -> None:
        raise OSError(errno.ENOSPC, "")

    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed")
        write_event(home, run_id)
        source = run_folder(home, run_id) / "raw" / CANARY_FIXTURE.name
        at_the_unlink(monkeypatch, another_program("moved", source, tmp_path / "taken"), "before")
        with monkeypatch.context() as full:
            full.setattr(runner, "_record_deletion", no_room)
            runner.sweep()
        assert (tmp_path / "taken").read_bytes() == RAW
        for _ in range(2):
            runner.sweep()
        assert deletions(home, run_id) == [] and notes(home, run_id) == []


def test_a_note_that_stays_after_the_file_moved_claims_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Apply recorded `moved` and could not remove its note."""
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed", raw=False)
        write_event(home, run_id)
        applys_note(home, run_id)
        path = run_folder(home, run_id) / "bundle" / "lineage.jsonl"
        run = str(read_events(path)[0]["run_id"])
        LineageWriter(path, run_id=run, config_hashes={}).emit(
            step="raw_file",
            operation="raw_file_not_deleted",
            parameters={"reason": "moved", "retention": "delete"},
        )
        runner.sweep()
        assert deletions(home, run_id) == [] and notes(home, run_id) == []


@pytest.mark.parametrize("raised", [True, False])
def test_an_unlink_cut_after_it_worked_is_still_a_deletion(
    home: Path, monkeypatch: pytest.MonkeyPatch, raised: bool
) -> None:
    """The open file has no name left, whatever the call said."""

    def cut() -> None:
        if raised:
            raise OSError(errno.EIO, "")

    at_the_unlink(monkeypatch, cut, "after")
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "failed")
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "after_job")]


@mac_only
@pytest.mark.parametrize("fs", ["ExFAT", "MS-DOS"])
def test_a_disk_that_never_reports_a_deleted_file_still_lets_one_go(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None, fs: str
) -> None:
    """An open file there keeps a link count of 1 after its unlink. The name decides then,
    when the unlink itself worked. When it did not, nothing is claimed."""
    with disk(tmp_path, tmp_path / "in", fs=fs):
        source, out = upload(tmp_path), tmp_path / "out"
        with source.open("rb") as file:
            again = source.with_name("again.csv")
            again.write_bytes(b"x")
            with again.open("rb") as other:
                again.unlink()
                assert os.fstat(other.fileno()).st_nlink == 1, "what this test is about"
            assert file.read() == RAW
        inspect(source, out)
        assert cli.main(apply_args(source, out, "--raw-retention", "delete")) == 0
        (event,) = raw_events(out)
        assert (event["operation"], event["parameters"]["sha256"]) == ("raw_file_deleted", RAW_SHA)
        assert not source.exists() and not (out / NOTE).exists()
        assert not list(source.parent.glob(".prepgate*")), "nothing of ours stays"

        source, out = upload(tmp_path), tmp_path / "second"
        inspect(source, out)
        taken = source.with_name("taken.csv")
        at_the_unlink(monkeypatch, another_program("moved", source, taken), "before")
        assert cli.main(apply_args(source, out, "--raw-retention", "delete")) == 1
        assert [e["parameters"]["reason"] for e in raw_events(out)] == ["moved"]
        assert taken.read_bytes() == RAW


@mac_only
def test_a_store_on_a_disk_that_never_reports_a_deleted_file(home: Path, tmp_path: Path) -> None:
    home = tmp_path / "small"
    with disk(tmp_path, home, fs="ExFAT"):
        (home / "runs").mkdir()
        with in_process(home) as (_, runner):
            run_id = a_run(home, "apply", "failed")
            write_event(home, run_id)
            runner.sweep()
            # macOS keeps a file of its own beside each file there, and that one goes too.
            assert (RAW_SHA, "after_job") in deletions(home, run_id)
            assert (raw_names(home, run_id), notes(home, run_id)) == ([], [])


# --- C3. An honest log of a run whose raw folder went ---


@pytest.mark.parametrize("how", ["missing", "a link"])
@pytest.mark.parametrize("noted", [False, True])
def test_an_expired_run_with_no_raw_folder_verifies(
    home: Path, tmp_path: Path, capfd, how: str, noted: bool
) -> None:
    with in_process(home, command=serve.ENGINE_COMMAND) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        assert client.wait_for_job(run_id)["state"] == "done"
        folder = run_folder(home, run_id)
        lineage, raw, away = folder / "bundle" / "lineage.jsonl", folder / "raw", tmp_path / "away"
        inspected = lineage.read_bytes()
        if noted:  # a server that was killed as it began
            a_pending(home, run_id, (RAW_SHA, RAW_SIZE), when="idle_limit")
            expired = {"schema": 1, "expired_at": "2026-12-01T00:00:00+00:00"}
            expired.update(idle_limit_minutes=120, raw_deleted=None)
            (folder / "expired.json").write_text(json.dumps(expired), encoding="utf-8")
        raw.rename(away)
        if how == "a link":
            raw.symlink_to(away)
        for _ in range(3):
            runner.sweep()
        (event,) = [e for e in read_events(lineage) if e["step"] == "raw_file"]
        assert event["operation"] == "raw_file_not_deleted"
        assert event["parameters"] == {
            **{"reason": "raw_folder_missing", "retention": "delete", "when": "idle_limit"}
        }
        capfd.readouterr()
        assert cli.main(["verify-lineage", str(lineage)]) == 3
        assert "raw_file_not_deleted (idle_limit)" in capfd.readouterr().out
        whole = lineage.read_bytes()
        lineage.write_bytes(inspected)
        assert cli.main(["verify-lineage", str(lineage)]) == 1
        assert capfd.readouterr().out.startswith("BROKEN"), "a cut log stays broken"
        lineage.write_bytes(whole)
        assert notes(home, run_id) == ([NOTE] if noted else [])
        # Back in its place, the file goes, and that is recorded as usual.
        if how == "a link":
            raw.unlink()
        away.rename(raw)
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "idle_limit")]
        assert cli.main(["verify-lineage", str(lineage)]) == 3


def test_a_run_with_no_lineage_says_so_beside_it(home: Path, tmp_path: Path) -> None:
    with in_process(home) as (client, runner):
        run_id = a_run(home)
        raw = run_folder(home, run_id) / "raw"
        raw.rename(tmp_path / "away")
        for _ in range(2):
            runner.sweep()
        beside = json.loads((raw.parent / "raw_deletion.json").read_bytes())
        assert (beside["reason"], beside["verified_absent"], beside["when"]) == (
            *("raw_folder_missing", False, "idle_limit"),
        )
        assert not raw.exists(), "looking makes no folder"
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
    assert assert_deleted(home, run_id)["raw_file"] == NOT_CONFIRMED


def test_the_pack_has_words_for_the_new_reasons() -> None:
    assert {"moved", "raw_folder_missing"} <= set(REASONS)
    assert all(words.startswith("Not deleted") for words in REASONS.values())


# --- C4. A run delete keeps the hash it has ---


@pytest.mark.parametrize("how", ["missing", "another folder", "no permission"])
@pytest.mark.parametrize("whose", ["the server's", "Apply's"])
def test_a_run_delete_waits_for_the_hash_a_note_holds(
    home: Path, tmp_path: Path, how: str, whose: str
) -> None:
    with in_process(home) as (client, runner):
        run_id = a_run(home, "apply", "failed", raw=False)
        write_event(home, run_id)
        if whose == "the server's":
            a_pending(home, run_id, (RAW_SHA, RAW_SIZE))
        else:
            applys_note(home, run_id)
        raw, away = run_folder(home, run_id) / "raw", tmp_path / "away"
        if how == "no permission":
            raw.chmod(0)
        else:
            raw.rename(away)
        if how == "another folder":
            raw.mkdir()
        for _ in range(2):
            assert_refused(client.request("DELETE", f"/runs/{run_id}"), serve.DELETE_UNFINISHED)
            assert record_of(home, run_id)["raw_file"] is None
            assert len(notes(home, run_id)) == 1, "the hash is not thrown away"
        if how == "no permission":
            raw.chmod(0o700)
        else:
            if how == "another folder":
                raw.rmdir()
            away.rename(raw)
        runner.finish_deletes()
    raw_file = assert_deleted(home, run_id)["raw_file"]
    assert (raw_file["sha256"], raw_file["size_bytes"]) == (RAW_SHA, RAW_SIZE)
    assert raw_file["verified_absent"] is True


# --- C5. Not deleted when it could not be confirmed ---


@pytest.mark.parametrize("way", WAYS)
def test_apply_leaves_a_file_in_a_folder_it_cannot_list(
    tmp_path: Path, capfd, key: None, way: str
) -> None:
    """Mode 300: the unlink would work, and nothing could look whether it did."""
    source, out = upload(tmp_path), tmp_path / "out"
    inspect(source, out)
    source.parent.chmod(0o300)
    try:
        code = cli.main(
            apply_args(source, out, "--raw-retention", "delete"), pipeline=the_pipeline(way)
        )
    finally:
        source.parent.chmod(0o700)
    assert code == (130 if way == "cancel" else 1) and source.read_bytes() == RAW
    assert [e["parameters"]["reason"] for e in raw_events(out)] == ["delete_failed"]
    assert not (out / NOTE).exists()
    assert "raw_file_kept" in capfd.readouterr().err or way == "end"


def test_the_server_leaves_a_file_in_a_folder_it_cannot_list(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "a.csv").write_bytes(RAW)
    raw.chmod(0o300)
    try:
        (one,) = serve._delete_raw(raw, ["a.csv"])
    finally:
        raw.chmod(0o700)
    assert (raw / "a.csv").read_bytes() == RAW
    assert one is not None and (one.verified_absent, one.reason) == (False, "delete_failed")


# --- N1. The note cannot be removed ---


def test_a_note_that_cannot_be_removed_breaks_no_log(
    tmp_path: Path, capfd, monkeypatch: pytest.MonkeyPatch, key: None
) -> None:
    delete = LocalFolderStorage.delete

    def refused(self, name):
        if name == NOTE:
            raise PermissionError(errno.EPERM, "")
        delete(self, name)

    monkeypatch.setattr(LocalFolderStorage, "delete", refused)
    code, source, out, err = run_apply(tmp_path, capfd, "--raw-retention", "delete")
    assert code == 0, err
    assert not source.exists() and (out / NOTE).exists()
    assert [e["operation"] for e in raw_events(out)] == ["raw_file_deleted"]
    assert cli.main(["verify-lineage", str(out / "lineage.jsonl")]) == 0
    assert NOTE not in json.loads((out / "manifest.json").read_bytes())["files"]


def test_a_note_left_in_a_finished_bundle_is_dropped_and_claims_nothing(home: Path) -> None:
    """The deletion is on record. The server takes the note out and records nothing."""
    with in_process(home) as (_, runner):
        run_id = a_run(home, "apply", "done", raw=False)
        path = run_folder(home, run_id) / "bundle" / "lineage.jsonl"
        facts = {"sha256": RAW_SHA, "size_bytes": RAW_SIZE, "verified_absent": True}
        at = {"when": "end_of_apply", "retention": "delete", "deleted_at": datetime.now(UTC)}
        at["deleted_at"] = datetime.now(UTC).isoformat(timespec="seconds")
        LineageWriter(path, run_id=run_id, config_hashes={}).emit(
            step="raw_file", operation="raw_file_deleted", parameters={**facts, **at}
        )
        applys_note(home, run_id)
        runner.sweep()
        assert deletions(home, run_id) == [(RAW_SHA, "end_of_apply")]
        assert notes(home, run_id) == []
