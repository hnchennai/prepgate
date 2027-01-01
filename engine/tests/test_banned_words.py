# SPDX-License-Identifier: Apache-2.0
"""Spec AC 21: three words never appear in user-facing text.

PrepGate is a check, not a certification. This file states the rule, so it is not scanned.
Docs that state the rule (CONSTITUTION.md, DESIGN.md, CLAUDE.md, the rest of docs/)
are not scanned either. Later slices add the rendered pack text to the scan.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).parents[2]
BANNED = ("compliant", "certified", "guaranteed")
# Whole word, any case. A hyphen, underscore or digit next to it still counts as a hit,
# so "non-compliant" and "is_certified" are caught. "certification" is a different word.
PATTERN = re.compile(r"(?<![A-Za-z])(" + "|".join(BANNED) + r")(?![A-Za-z])", re.IGNORECASE)
SKIP_DIRS = {"node_modules", ".next", "__pycache__", ".venv", ".git"}

type Hit = tuple[str, int, str]


def find_banned(text: str) -> list[str]:
    return [match.group(1).lower() for match in PATTERN.finditer(text)]


def scan_tree(root: Path) -> tuple[int, list[Hit]]:
    """Scan every text file under `root`. Returns (files scanned, hits)."""
    scanned = 0
    hits: list[Hit] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or SKIP_DIRS & set(path.relative_to(root).parts):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        scanned += 1
        for number, line in enumerate(text.splitlines(), start=1):
            hits.extend((str(path.relative_to(root)), number, word) for word in find_banned(line))
    return scanned, hits


@pytest.mark.parametrize(
    "text",
    [
        "Your data is compliant.",
        "RBI Compliant",
        "CERTIFIED by PrepGate",
        "Results are guaranteed!",
        "This tape is non-compliant with the draft.",
        "pre-certified",
        '"is_compliant": true',
        "<b>Guaranteed</b>",
    ],
)
def test_banned_forms_are_found(text: str) -> None:
    assert find_banned(text)


@pytest.mark.parametrize(
    "text",
    [
        "Pre-flight check. Not a certification.",
        "compliance team",
        "We give no guarantee.",
        "certificate chain",
        "",
    ],
)
def test_other_words_are_left_alone(text: str) -> None:
    assert find_banned(text) == []


def test_scan_fails_on_a_planted_sample(tmp_path: Path) -> None:
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "pack.html").write_text("<p>ok</p>\n<p>Fully Certified data</p>\n")
    (tmp_path / "messages.py").write_text('MESSAGE = "Your file is non-compliant."\n')
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "dep.js").write_text("// guaranteed\n")
    (tmp_path / "image.bin").write_bytes(b"\xff\xfe\x00compliant")

    scanned, hits = scan_tree(tmp_path)

    assert scanned == 2
    assert hits == [("messages.py", 1, "compliant"), ("templates/pack.html", 2, "certified")]


@pytest.mark.parametrize("folder", ["engine/src", "config", "web", "tools"])
def test_repo_user_facing_text_has_no_banned_words(folder: str) -> None:
    root = REPO / folder
    if folder == "web" and not root.exists():
        pytest.skip("web/ is not built yet")
    scanned, hits = scan_tree(root)
    assert scanned > 0, f"nothing was scanned under {folder}"
    assert hits == []


@pytest.mark.parametrize("name", ["README.md", "docs/try-it.md", "prepgate"])
def test_what_a_stranger_reads_first_has_no_banned_words(name: str) -> None:
    """Slice 6: the README, the try-it walk and the start command."""
    text = (REPO / name).read_text(encoding="utf-8")
    assert len(text) > 200
    assert find_banned(text) == []


# --- slice 5a: the rendered evidence pack (spec AC 21, criterion C) ---


def _pack_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    import shutil

    from apply_helpers import set_key
    from canary.sentinels import CANARY_FIXTURE
    from pack_helpers import PACK, bundle_run, pages

    set_key(monkeypatch)
    source = tmp_path / "in" / "canary.csv"
    source.parent.mkdir()
    shutil.copy(CANARY_FIXTURE, source)
    out = bundle_run(source, tmp_path, extra_inspect=("--synthetic",))
    return "\n".join(pages((out / PACK).read_bytes()))


def test_the_rendered_pack_text_has_no_banned_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = _pack_text(tmp_path, monkeypatch)
    assert "Not a certification." in text and len(text) > 5000, "the text was read"
    assert find_banned(text) == []


def test_control_a_banned_word_drawn_into_the_pack_is_found_in_its_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control: the scan reads the PDF's text, not its compressed bytes."""
    from prepgate_engine.pack import build

    monkeypatch.setattr(build, "TITLE", "Evidence pack, " + "certi" + "fied")
    text = _pack_text(tmp_path, monkeypatch)
    assert find_banned(text) == ["certified"]
