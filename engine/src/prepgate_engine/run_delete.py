# SPDX-License-Identifier: Apache-2.0
"""Deleting a whole run on disk (slice 5b, spec D71 and D73, AC 29).

The engine server decides when a run may go and holds its locks (`serve.JobRunner`). This
module is the disk side of it: where a run is set aside, how its tree is removed, and the
one record that stays.

- `<home>/deleted-runs/<run_id>.json` is the record of D73. It is written before anything
  is deleted, with the state `not_finished`, so a crash at any later point is finished by
  the next start. It holds a run id, times, a hash, a size and fixed words. No name and no
  value ever goes into it.
- `<home>/deleting/<run_id>/` is the run folder after one rename out of `runs/`. Its raw
  file went before that, so a run under `runs/` can be without it while its delete waits.

No link is ever followed: a link in the tree is unlinked, and its target is not touched.

The three folders must be real folders that can be read, and `runs/` and `deleting/` on one disk
(`store_is_sound`). When they are not, nothing is deleted and nothing is claimed gone.
"""

import contextlib
import json
import os
import re
import shutil
import stat
from pathlib import Path

from prepgate_engine.errors import EngineError
from prepgate_engine.lineage import LINEAGE_NAME, read_events, verify_chain
from prepgate_engine.raw_file import OP_DELETED, OP_NOT_DELETED, STEP_NAME
from prepgate_engine.storage import LocalFolderStorage, read_small, sync_folder

RUNS_DIR = "runs"
DELETED_DIR = "deleted-runs"
DELETING_DIR = "deleting"
SCHEMA = 1
NOT_FINISHED = "not_finished"
DELETED = "deleted"
STORE_DIRS = (RUNS_DIR, DELETING_DIR, DELETED_DIR)
MAX_RECORD_BYTES = 4096
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
ALREADY_ABSENT = "already_absent"
_KEYS = frozenset(
    {"schema", "run_id", "state", "requested_at", "finished_at", "verified_absent", "raw_file"}
)
_RUN_ID = re.compile(r"[0-9a-f]{32}")
# What a write of a record leaves when it is cut before its rename (`write_bytes`).
CUT_RECORD = re.compile(r"\.[0-9a-f]{32}\.json\.[0-9a-f]{16}\.tmp")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+00:00")
# The run's own records do not say the raw file was deleted, or it is still there.
RAW_NOT_CONFIRMED: dict[str, object] = {
    "sha256": None,
    "size_bytes": None,
    "deleted_at": None,
    "verified_absent": False,
}


def new_record(run_id: str, requested_at: str) -> dict[str, object]:
    return {
        "schema": SCHEMA,
        "run_id": run_id,
        "state": NOT_FINISHED,
        "requested_at": requested_at,
        "finished_at": None,
        "verified_absent": False,
        "raw_file": None,
    }


def write_record(home: Path, record: dict[str, object]) -> None:
    """All of it or nothing, and on disk before this returns."""
    data = (json.dumps(record, sort_keys=True, indent=2) + "\n").encode("utf-8")
    LocalFolderStorage(home / DELETED_DIR).write_bytes(
        f"{record['run_id']}.json", data, overwrite=True
    )


def _is_timestamp(value: object) -> bool:
    return isinstance(value, str) and bool(_TIMESTAMP.fullmatch(value))


def _fits(record: object, run_id: str) -> bool:
    """Every value in the shape `new_record` and a finished delete give it. Only such a
    record is acted on, and only its values are ever carried into the next one."""
    if not isinstance(record, dict) or set(record) != _KEYS:
        return False
    if type(record["schema"]) is not int or record["schema"] != SCHEMA:
        return False
    if record["run_id"] != run_id or not _is_timestamp(record["requested_at"]):
        return False
    ended = record["state"] == DELETED
    if ended:
        ends = _is_timestamp(record["finished_at"]) and record["verified_absent"] is True
    else:
        ends = record["finished_at"] is None and record["verified_absent"] is False
    raw = record["raw_file"]
    return (
        ends
        and record["state"] in (NOT_FINISHED, DELETED)
        and (raw is None or raw == RAW_NOT_CONFIRMED or raw == _deletion(raw))
    )


def read_record(home: Path, run_id: str) -> dict[str, object] | None:
    """The run's delete record, or None when there is none in this shape."""
    try:
        data = read_small(home / DELETED_DIR / f"{run_id}.json", MAX_RECORD_BYTES)
        record = json.loads(data)
    except (OSError, ValueError, RecursionError):
        return None
    return record if _fits(record, run_id) else None


def no_record(home: Path, run_id: str) -> bool:
    """Looked, and there is no record of a delete of this run, of any shape."""
    return _absent(home / DELETED_DIR / f"{run_id}.json")


def is_waiting(home: Path, run_id: str) -> bool:
    """A record says this run's delete was asked for and has not ended. Without one, a
    run under `runs/` is never deleted."""
    record = read_record(home, run_id)
    return record is not None and record["state"] == NOT_FINISHED


def is_real_folder(folder: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(folder).st_mode)
    except OSError:
        return False


def _absent(path: Path) -> bool:
    """Looked, and nothing is there. A place that cannot be looked at is not that."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def store_is_sound(home: Path) -> bool:
    """The three folders are real folders, not links, that can be read, and `runs/` and
    `deleting/` are on one disk, so a run is set aside in one step and nothing outside the
    home is touched."""
    try:
        found = [os.lstat(home / name) for name in STORE_DIRS]
    except OSError:
        return False
    return (
        all(stat.S_ISDIR(one.st_mode) for one in found)
        and found[0].st_dev == found[1].st_dev
        and all(_can_read(home / name) for name in STORE_DIRS)
    )


def _can_read(folder: Path) -> bool:
    return os.access(folder, os.R_OK | os.X_OK)


def make_store(home: Path) -> None:
    """Make the folders that are not there yet. Not when a delete is waiting whose run is
    at neither place: the missing folder may hold it, and an empty new one would look
    like proof that the run is gone. Nor when the records cannot be read to know that."""
    missing = [name for name in STORE_DIRS if _absent(home / name)]
    if not {RUNS_DIR, DELETING_DIR}.isdisjoint(missing):
        if DELETED_DIR not in missing and not _can_read(home / DELETED_DIR):
            return
        for run_id in _waiting(home):
            if all(_absent(home / parent / run_id) for parent in (RUNS_DIR, DELETING_DIR)):
                return
    for name in missing:
        (home / name).mkdir(mode=0o777 if name == RUNS_DIR else 0o700)


def clear_cut_writes(folder: Path, cut: re.Pattern[str]) -> None:
    """Remove what a crash inside a record's write left in this folder: regular files of
    that exact name only. Called with the home's lock held, when nothing writes there."""
    for name in _names(folder):
        path = folder / name
        with contextlib.suppress(OSError):
            if cut.fullmatch(name) and stat.S_ISREG(os.lstat(path).st_mode):
                os.unlink(path)


def on_one_disk(folder: Path) -> bool:
    """Nothing in the tree, the folder itself included, is on another disk than the store:
    a disk mounted at or inside a run is not the run's. A folder that cannot be read is
    not entered, here or by the removal."""
    device = os.lstat(folder.parent).st_dev
    if os.lstat(folder).st_dev != device:
        return False
    folders = [folder]
    while folders:
        with contextlib.suppress(PermissionError), os.scandir(folders.pop()) as listing:
            for entry in listing:
                if entry.stat(follow_symlinks=False).st_dev != device:
                    return False
                if entry.is_dir(follow_symlinks=False):
                    folders.append(Path(entry.path))
    return True


def _names(folder: Path) -> list[str]:
    """What a real folder holds. A link, or nothing, holds nothing of ours. What cannot be
    read is not known: a store with such a folder is not sound."""
    if not is_real_folder(folder) or not _can_read(folder):
        return []
    return sorted(os.listdir(folder))


def _waiting(home: Path) -> set[str]:
    names = {name.removesuffix(".json") for name in _names(home / DELETED_DIR)}
    return {name for name in names if _RUN_ID.fullmatch(name) and is_waiting(home, name)}


def _set_aside(home: Path) -> set[str]:
    return {name for name in _names(home / DELETING_DIR) if _RUN_ID.fullmatch(name)}


def unfinished(home: Path) -> set[str]:
    """The runs whose delete began and is not known to have ended: a record that says so,
    or a folder set aside with no run of that id under `runs/`."""
    aside = {name for name in _set_aside(home) if _absent(home / RUNS_DIR / name)}
    return _waiting(home) | aside


def leftovers(home: Path) -> set[str]:
    """Set-aside folders beside a run of the same id that no record says to delete. The
    folder goes. The run stays."""
    return {
        name
        for name in _set_aside(home)
        if not _absent(home / RUNS_DIR / name) and not is_waiting(home, name)
    }


def where(home: Path, run_id: str) -> Path | None:
    """The run's folder: under `runs/`, or set aside. A link is never taken for one."""
    for parent in (RUNS_DIR, DELETING_DIR):
        folder = home / parent / run_id
        if folder.is_dir() and not folder.is_symlink():
            return folder
    return None


def set_aside(home: Path, run_id: str) -> None:
    """Move the run folder out of `runs/` in one step, on the same file system."""
    target = home / DELETING_DIR / run_id
    if not _absent(target):
        remove_tree(target)  # left by an earlier delete of a run put back under this id
    os.rename(home / RUNS_DIR / run_id, target)
    sync_folder(home / RUNS_DIR)
    sync_folder(home / DELETING_DIR)


def remove_tree(folder: Path) -> int:
    """Remove a folder and all in it. Links are unlinked, never followed: the standard
    library does this by open folder handles here (`avoids_symlink_attacks`). What cannot
    be removed is left and the rest still goes. A link or a file in the folder's own
    place is unlinked. The count of refusals, no name."""
    if _absent(folder):
        return 0
    if not is_real_folder(folder):
        os.unlink(folder)
        sync_folder(folder.parent)
        return 0
    refused = 0

    def kept(function: object, path: object, error: BaseException) -> None:
        nonlocal refused
        refused += 1

    shutil.rmtree(folder, onexc=kept)
    sync_folder(folder.parent)
    return refused


def is_gone(home: Path, run_id: str) -> bool:
    """Nothing is at either place of the run's folder, a dangling link included. Never
    true when a place cannot be looked at, or is not the store's own folder."""
    places = [home / parent / run_id for parent in (RUNS_DIR, DELETING_DIR)]
    return store_is_sound(home) and all(_absent(place) for place in places)


def unlink_stand_ins(home: Path, run_id: str) -> bool:
    """A link or a file where the run's folder should be: remove that name itself, never
    what it points to. True when there was one. Only for a run whose delete is waiting."""
    found = False
    for parent in (RUNS_DIR, DELETING_DIR):
        place = home / parent / run_id
        if not _absent(place) and not is_real_folder(place):
            remove_tree(place)
            found = True
    return found


def _deletion(values: object) -> dict[str, object] | None:
    """One deletion of the raw file that the run's records say was checked, in the shape
    of `raw_file`, or None. Null hash and size: more than one file was deleted."""
    if not isinstance(values, dict) or values.get("verified_absent") is not True:
        return None
    sha, size, at = (values.get(key) for key in ("sha256", "size_bytes", "deleted_at"))
    if not _is_timestamp(at):
        return None
    several = sha is None and size is None
    one = isinstance(sha, str) and _SHA256.fullmatch(sha) and type(size) is int and size >= 0
    if not several and not one:
        return None
    return {"sha256": sha, "size_bytes": size, "deleted_at": at, "verified_absent": True}


def is_own_lineage(lineage: Path) -> bool:
    """An intact lineage in a real `bundle/`, and the one the bundle's own manifest was
    written over: the event the manifest counts to has the hash it records. Events after
    that are the raw file's (rule 19 of the ADR). No file of a bundle holds the run
    folder's id, so the manifest is what ties the log to its bundle. A bundle with no
    manifest is an Inspect that did not end: taken as it is. False for any of it that
    cannot be read."""
    try:
        if not is_real_folder(lineage.parent) or lineage.is_symlink() or not lineage.is_file():
            return False
        if not verify_chain(lineage).ok:
            return False
        try:
            manifest = json.loads(read_small(lineage.parent / "manifest.json", MAX_MANIFEST_BYTES))
        except FileNotFoundError:
            return True
        if not isinstance(manifest, dict):
            return False
        count, events = manifest.get("lineage_event_count"), read_events(lineage)
    except (OSError, ValueError, RecursionError, EngineError):
        return False
    if type(count) is not int or not 0 < count <= len(events):
        return False
    return events[count - 1].get("hash") == manifest.get("lineage_head_hash")


def raw_facts(folder: Path) -> dict[str, object] | None:
    """What the run's own records say of its raw file, for the D73 record: from an intact
    lineage, else from `raw_deletion.json`. None when they say nothing. A deletion wins
    over a failure: a retry that deleted comes after the failure it repairs. A file that
    was already gone when the engine looked is neither: nothing is said of it (item 17 of
    fix round 1), wherever that is recorded."""
    deletions: list[dict[str, object]] = []
    kept = False
    lineage = folder / "bundle" / LINEAGE_NAME
    with contextlib.suppress(OSError, ValueError, EngineError):
        if is_own_lineage(lineage):
            for event in read_events(lineage):
                if event.get("step") != STEP_NAME:
                    continue
                parameters = event.get("parameters")
                found = _deletion(parameters)
                if event.get("operation") == OP_DELETED and found is not None:
                    deletions.append(found)
                kept = kept or (
                    event.get("operation") == OP_NOT_DELETED
                    and not (
                        isinstance(parameters, dict) and parameters.get("reason") == ALREADY_ABSENT
                    )
                )
    with contextlib.suppress(OSError, ValueError, RecursionError):
        values = json.loads(read_small(folder / "raw_deletion.json", MAX_RECORD_BYTES))
        found = _deletion(values)
        if found is not None and not deletions:
            deletions.append(found)
        kept = kept or (isinstance(values, dict) and values.get("verified_absent") is False)
    if len(deletions) == 1:
        return deletions[0]
    if deletions:
        latest = max(str(deletion["deleted_at"]) for deletion in deletions)
        return {**RAW_NOT_CONFIRMED, "deleted_at": latest, "verified_absent": True}
    return dict(RAW_NOT_CONFIRMED) if kept else None
