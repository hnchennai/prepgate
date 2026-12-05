# SPDX-License-Identifier: Apache-2.0
"""Criterion A. Same version, seed and fixture name: the same bytes. Another seed: other bytes."""

import hashlib
from pathlib import Path

import pytest

from conftest import CI_FILES, SEED
from prepgate_synth.fixtures import build_fixture, build_set


def digests(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())}


def test_two_ci_builds_with_one_seed_are_byte_identical(ci_dir: Path, tmp_path: Path) -> None:
    build_set("ci", tmp_path, SEED)
    first, second = digests(ci_dir), digests(tmp_path)
    assert set(CI_FILES) <= set(first)
    assert any(name.endswith(".xlsx") for name in first)
    assert any(name.endswith(".manifest.json") for name in first)
    assert any(name.endswith(".spans.jsonl") for name in first)
    assert first == second


def test_another_seed_gives_other_files(ci_dir: Path, tmp_path: Path) -> None:
    build_set("ci", tmp_path, SEED + 1)
    first, second = digests(ci_dir), digests(tmp_path)
    assert set(first) == set(second)
    for name in CI_FILES:
        assert first[name] != second[name], name


@pytest.mark.slow
def test_demo_xlsx_rebuilds_to_the_same_bytes(demo_dir: Path, tmp_path: Path) -> None:
    """The 100,000-row CSV is rebuilt in full by a test in test_demo.py."""
    build_fixture("psb_mis_extract", tmp_path, SEED)
    for name in ("psb_mis_extract.xlsx", "psb_mis_extract.manifest.json"):
        assert digests(demo_dir)[name] == digests(tmp_path)[name], name
