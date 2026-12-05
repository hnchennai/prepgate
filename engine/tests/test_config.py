# SPDX-License-Identifier: Apache-2.0
import hashlib
import io
import json
import shutil
from pathlib import Path

import pytest

from helpers import REPO_CONFIG
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError
from prepgate_engine.logging_setup import setup_logging

FIXTURE = Path(__file__).parent / "fixtures" / "config"


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    return Path(shutil.copytree(FIXTURE, tmp_path / "config"))


def test_loads_every_yaml_file_with_version_and_hash(config_dir: Path) -> None:
    (config_dir / "README.md").write_text("not config")
    (config_dir / "pii").mkdir()
    (config_dir / "pii" / "short_suffix.yml").write_text("version: 1\n")
    loaded = load_config(config_dir)

    assert sorted(loaded.files) == [
        "checks/sample_checks.yaml",
        "pii/short_suffix.yml",
        "readiness/sample_weights.yaml",
    ]
    checks = loaded.files["checks/sample_checks.yaml"]
    raw = (config_dir / "checks" / "sample_checks.yaml").read_bytes()
    assert checks.version == "3"
    assert checks.sha256 == hashlib.sha256(raw).hexdigest()
    assert checks.data["checks"][0]["threshold"] == 0.95
    assert loaded.files["readiness/sample_weights.yaml"].version == "2026-11-27"


def test_config_hashes_and_versions_are_keyed_by_relative_path(config_dir: Path) -> None:
    loaded = load_config(config_dir)
    assert list(loaded.config_hashes) == [
        "checks/sample_checks.yaml",
        "readiness/sample_weights.yaml",
    ]
    assert all(len(digest) == 64 for digest in loaded.config_hashes.values())
    assert loaded.config_versions == {
        "checks/sample_checks.yaml": "3",
        "readiness/sample_weights.yaml": "2026-11-27",
    }


def test_hash_changes_when_a_file_changes(config_dir: Path) -> None:
    before = load_config(config_dir).config_hashes
    target = config_dir / "readiness" / "sample_weights.yaml"
    target.write_text(target.read_text().replace("completeness: 0.5", "completeness: 0.6"))
    after = load_config(config_dir).config_hashes

    assert after["readiness/sample_weights.yaml"] != before["readiness/sample_weights.yaml"]
    assert after["checks/sample_checks.yaml"] == before["checks/sample_checks.yaml"]


@pytest.mark.parametrize(
    "body",
    ["checks: []\n", "version:\n", "version: [1, 2]\n", "version: {a: 1}\n", "version: true\n"],
    ids=["absent", "null", "list", "mapping", "bool"],
)
def test_file_without_a_usable_version_is_refused(config_dir: Path, body: str) -> None:
    (config_dir / "checks" / "no_version.yaml").write_text(body)
    log = io.StringIO()
    setup_logging(stream=log)
    with pytest.raises(EngineError) as caught:
        load_config(config_dir)
    assert caught.value.code == "CONFIG_VERSION_MISSING"
    refused = json.loads(log.getvalue())
    assert (refused["event"], refused["config_file"]) == (
        "config_refused",
        "checks/no_version.yaml",
    )
    assert refused["code"] == "CONFIG_VERSION_MISSING"


@pytest.mark.parametrize(
    "body",
    ["- just\n- a list\n", "", "version: 1\nkey: [unclosed MARKER\n", "version: 1\nversion: 2\n"],
    ids=["list", "empty", "bad_yaml", "duplicate_key"],
)
def test_file_that_is_not_a_clean_mapping_is_refused(config_dir: Path, body: str) -> None:
    (config_dir / "checks" / "broken.yaml").write_text(body)
    log = io.StringIO()
    setup_logging(stream=log)
    with pytest.raises(EngineError) as caught:
        load_config(config_dir)
    assert caught.value.code == "CONFIG_INVALID"
    assert json.loads(log.getvalue())["config_file"] == "checks/broken.yaml"
    assert "MARKER" not in str(caught.value) + log.getvalue()


def test_refused_file_with_an_odd_name_is_logged_by_position(config_dir: Path) -> None:
    (config_dir / "checks" / "odd name MARKER.yaml").write_text("checks: []\n")
    log = io.StringIO()
    setup_logging(stream=log)
    with pytest.raises(EngineError):
        load_config(config_dir)
    refused = json.loads(log.getvalue())
    assert "MARKER" not in log.getvalue()
    listing = sorted(config_dir.rglob("*"))
    assert listing[refused["file_index"]].name == "odd name MARKER.yaml"
    assert "config_file" not in refused


def test_missing_config_folder_is_refused(tmp_path: Path) -> None:
    with pytest.raises(EngineError) as caught:
        load_config(tmp_path / "nowhere")
    assert caught.value.code == "CONFIG_DIR_MISSING"


def test_repo_config_tree_has_its_folders_and_loads() -> None:
    for name in ("checks", "pii", "dictionary", "readiness", "regulatory"):
        assert (REPO_CONFIG / name / "README.md").is_file(), name
    load_config(REPO_CONFIG)


# --- F6: loader hardening ---


def alias_bomb(levels: int = 12, width: int = 9) -> str:
    lines = ["version: 1", 'a0: &a0 ["x"]']
    for level in range(1, levels + 1):
        refs = ",".join(f"*a{level - 1}" for _ in range(width))
        lines.append(f"a{level}: &a{level} [{refs}]")
    return "\n".join(lines) + "\n"


def refusal(config_dir: Path) -> tuple[str, dict[str, object]]:
    log = io.StringIO()
    setup_logging(stream=log)
    with pytest.raises(EngineError) as caught:
        load_config(config_dir)
    return caught.value.code, json.loads(log.getvalue().splitlines()[-1])


def test_alias_bomb_is_refused_at_once(config_dir: Path) -> None:
    """About 600 bytes that stand for 9**12 items once anything walks the result."""
    import time

    bomb = alias_bomb()
    assert len(bomb) < 700
    (config_dir / "checks" / "bomb.yaml").write_text(bomb)
    started = time.monotonic()
    code, logged = refusal(config_dir)
    assert time.monotonic() - started < 2
    assert (code, logged["config_file"]) == ("CONFIG_INVALID", "checks/bomb.yaml")


@pytest.mark.parametrize(
    "body",
    [
        "version: 1\na: &x 1\nb: *x\n",
        "version: 1\na: &unused 1\n",
        "version: 1\nbase: &base {k: v}\nchild:\n  <<: *base\n",
        "version: &v 1\n",
    ],
    ids=["alias", "anchor_alone", "merge_key", "anchor_on_version"],
)
def test_anchors_and_aliases_are_refused(config_dir: Path, body: str) -> None:
    (config_dir / "checks" / "anchors.yaml").write_text(body)
    code, logged = refusal(config_dir)
    assert (code, logged["config_file"]) == ("CONFIG_INVALID", "checks/anchors.yaml")


def test_file_over_one_megabyte_is_refused_before_it_is_read(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    big = config_dir / "checks" / "big.yaml"
    head = b"version: 1\n# "
    big.write_bytes(head + b"x" * (1024 * 1024 - len(head)))
    assert big.stat().st_size == 1024 * 1024
    assert "checks/big.yaml" in load_config(config_dir).files, "exactly 1 MB is allowed"

    big.write_bytes(big.read_bytes() + b"x")
    real_read = Path.read_bytes

    def guarded_read(path: Path) -> bytes:
        assert path.name != "big.yaml", "the oversize file was read"
        return real_read(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read)
    code, logged = refusal(config_dir)
    assert (code, logged["config_file"]) == ("CONFIG_TOO_LARGE", "checks/big.yaml")


@pytest.mark.parametrize("kind", ["file", "folder", "non_yaml_file", "dangling"])
def test_symlinks_in_the_config_tree_are_refused(
    config_dir: Path, tmp_path: Path, kind: str
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "real.yaml").write_text("version: 1\n")
    (outside / "notes.txt").write_text("notes")
    target = {
        "file": outside / "real.yaml",
        "folder": outside,
        "non_yaml_file": outside / "notes.txt",
        "dangling": outside / "missing.yaml",
    }[kind]
    name = "linked" if kind == "folder" else "linked.yaml"
    (config_dir / "checks" / name).symlink_to(target)

    code, logged = refusal(config_dir)
    assert (code, logged["config_file"]) == ("CONFIG_SYMLINK", f"checks/{name}")


def test_suffix_is_matched_in_any_case(config_dir: Path) -> None:
    (config_dir / "checks" / "Upper.YAML").write_text("version: 7\n")
    (config_dir / "checks" / "mixed.Yml").write_text("version: 8\n")
    loaded = load_config(config_dir)
    assert loaded.config_versions["checks/Upper.YAML"] == "7"
    assert loaded.config_versions["checks/mixed.Yml"] == "8"

    (config_dir / "checks" / "Shouting.YAML").write_text("no_version: true\n")
    assert refusal(config_dir)[0] == "CONFIG_VERSION_MISSING"
