# SPDX-License-Identifier: Apache-2.0
import hashlib
import json
from pathlib import Path

from prepgate_engine import __version__
from prepgate_engine.config import load_config
from prepgate_engine.lineage import LineageWriter, verify_chain
from prepgate_engine.manifest import MANIFEST_NAME, lineage_mismatch, write_manifest
from prepgate_engine.storage import LocalFolderStorage

FIXTURE_CONFIG = Path(__file__).parent / "fixtures" / "config"


def build_bundle(tmp_path: Path) -> tuple[LocalFolderStorage, LineageWriter]:
    storage = LocalFolderStorage(tmp_path / "out")
    storage.write_bytes("profile.json", b'{"rows": 3}')
    storage.write_bytes("nested/findings.json", b"[]")
    writer = LineageWriter(storage.root / "lineage.jsonl", run_id="run-test", config_hashes={})
    for index in range(3):
        writer.emit(step="s", operation="o", rows_affected=index)
    return storage, writer


def test_manifest_lists_every_file_with_hash_and_size(tmp_path: Path) -> None:
    storage, writer = build_bundle(tmp_path)
    config = load_config(FIXTURE_CONFIG)
    write_manifest(storage, config, writer)

    manifest = json.loads(storage.read_bytes(MANIFEST_NAME))
    assert sorted(manifest) == [
        "config_hashes",
        "config_versions",
        "engine_version",
        "files",
        "lineage_event_count",
        "lineage_head_hash",
    ]
    assert manifest["engine_version"] == __version__
    assert manifest["config_hashes"] == config.config_hashes
    assert manifest["config_versions"] == config.config_versions
    assert sorted(manifest["files"]) == ["lineage.jsonl", "nested/findings.json", "profile.json"]
    assert manifest["files"]["profile.json"] == {
        "sha256": hashlib.sha256(b'{"rows": 3}').hexdigest(),
        "size": 11,
    }


def test_manifest_records_the_lineage_count_and_head_hash(tmp_path: Path) -> None:
    storage, writer = build_bundle(tmp_path)
    write_manifest(storage, load_config(FIXTURE_CONFIG), writer)
    manifest = json.loads(storage.read_bytes(MANIFEST_NAME))
    report = verify_chain(storage.root / "lineage.jsonl")
    assert manifest["lineage_event_count"] == report.events == 3
    assert manifest["lineage_head_hash"] == report.head_hash == writer.head_hash


def test_manifest_is_rewritten_byte_for_byte_and_never_lists_itself(tmp_path: Path) -> None:
    storage, writer = build_bundle(tmp_path)
    config = load_config(FIXTURE_CONFIG)
    write_manifest(storage, config, writer)
    first = storage.read_bytes(MANIFEST_NAME)
    write_manifest(storage, config, writer)
    assert storage.read_bytes(MANIFEST_NAME) == first
    assert MANIFEST_NAME not in json.loads(first)["files"]


def check(storage: LocalFolderStorage) -> str | None:
    lineage = storage.root / "lineage.jsonl"
    return lineage_mismatch(storage.root / MANIFEST_NAME, lineage, verify_chain(lineage))


def test_manifest_catches_lines_cut_from_the_end_of_lineage(tmp_path: Path) -> None:
    """The chain alone cannot see this. The count and head hash in the manifest can."""
    storage, writer = build_bundle(tmp_path)
    write_manifest(storage, load_config(FIXTURE_CONFIG), writer)
    lineage = storage.root / "lineage.jsonl"
    assert check(storage) is None

    lines = lineage.read_text().splitlines()
    lineage.write_text("".join(line + "\n" for line in lines[:-1]))

    assert verify_chain(lineage).ok, "the shortened chain still links up"
    assert check(storage) == "event_count"


def test_each_anchor_in_the_manifest_is_checked_on_its_own(tmp_path: Path) -> None:
    storage, writer = build_bundle(tmp_path)
    write_manifest(storage, load_config(FIXTURE_CONFIG), writer)
    path = storage.root / MANIFEST_NAME
    good = json.loads(path.read_text())

    def with_change(**changes: object) -> str | None:
        path.write_text(json.dumps({**good, **changes}))
        return check(storage)

    assert with_change() is None
    assert with_change(lineage_event_count=4) == "event_count"
    assert with_change(lineage_head_hash="0" * 64) == "head_hash"
    files = {**good["files"], "lineage.jsonl": {"sha256": "0" * 64, "size": 1}}
    assert with_change(files=files) == "sha256"
    assert with_change(files={}) == "sha256"
    path.write_text("not json")
    assert check(storage) == "manifest_unreadable"
    path.unlink()
    assert check(storage) == "manifest_unreadable"
