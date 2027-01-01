# SPDX-License-Identifier: Apache-2.0
"""The check catalogue and the checks in code must match, or the engine does not start.

Spec AC 5 and criterion A of slice 2a-ii (design test 41). "Every check in config runs"
is enforced here, not hoped for: an entry with no code, or code with no entry, stops the
engine with a fixed error before any file is read.
"""

import re
from pathlib import Path

import pytest

from helpers import REPO_CONFIG, config_with
from prepgate_engine import cli
from prepgate_engine.checks import NOT_BUILT, REGISTRY, validate_catalogue
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.settings import CHECKS_FILE, load_check_catalogue, load_dictionary
from prepgate_engine.wording import holds_banned_word

SLICE_3A = {"UNQ-003", *(f"VAL-{number:03d}" for number in range(20, 27))}
EXTRA_ENTRY = """
  - id: ZZZ-999
    name: A check nobody wrote
    dimension: validity
    family: types
    unit: cell
    measures: Nothing.
    why: Nothing goes wrong.
    pass_share: "1"
    severity: info
    applies_to: file
    roles: {}
    params: {}
    slice: 2a
    origin: design
"""


def entry_text(check_id: str) -> str:
    """The YAML text of one catalogue entry, from its `- id:` line to the next one."""
    text = (REPO_CONFIG / CHECKS_FILE).read_text(encoding="utf-8")
    found = re.search(rf"  - id: {check_id}\n(?:(?!  - id: |  # -).*\n)*", text)
    assert found is not None
    return found.group(0)


def refused(config_dir: Path) -> ErrorCode:
    with pytest.raises(EngineError) as caught:
        validate_catalogue(load_config(config_dir))
    return caught.value.code


def test_the_repo_catalogue_loads_and_matches_the_checks_in_code() -> None:
    config = load_config(REPO_CONFIG)
    catalogue = load_check_catalogue(config)
    ids = [entry.id for entry in catalogue.entries]
    assert len(ids) == len(set(ids)) == 42
    assert {entry.id for entry in catalogue.entries if entry.slice == "3a"} == SLICE_3A
    # Slice 3a-1: all 42 have code. The eight that use the PII patterns say so in code too.
    assert set(ids) == set(REGISTRY), "42 checks have code, and each has an entry"
    assert len(REGISTRY) == 42 and frozenset() == NOT_BUILT
    assert {check_id for check_id, made in REGISTRY.items() if made.slice == "3a"} == SLICE_3A
    roles = {role.id for role in load_dictionary(config).roles}
    assert all(set(entry.all_of) | set(entry.any_of) <= roles for entry in catalogue.entries)
    assert (catalogue.sample_rows, catalogue.pass_share_decimals) == (20, 6)
    validate_catalogue(config)


def test_an_entry_with_no_code_stops_the_engine(tmp_path: Path) -> None:
    last = entry_text("TIM-003")
    config_dir = config_with(tmp_path, {CHECKS_FILE: [(last, last + EXTRA_ENTRY)]})
    assert refused(config_dir) is ErrorCode.CHECK_CATALOGUE_MISMATCH


def test_code_with_no_entry_stops_the_engine(tmp_path: Path) -> None:
    config_dir = config_with(tmp_path, {CHECKS_FILE: [(entry_text("CMP-002"), "")]})
    assert refused(config_dir) is ErrorCode.CHECK_CATALOGUE_MISMATCH


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # A built check cannot be parked by marking it for the later slice.
        ("    origin: spec-5\n\n  - id: STR-002", "    origin: spec-5\n\n  - id: STR-002"),
        ("slice: 3a                    # built in slice 3a-1", "slice: 2a  #"),
    ],
    ids=["control_no_change", "a_3a_entry_marked_2a"],
)
def test_only_the_eight_entries_of_slice_3a_may_lack_code(
    tmp_path: Path, old: str, new: str
) -> None:
    config_dir = config_with(tmp_path, {CHECKS_FILE: [(old, new)]})
    if old == new:
        validate_catalogue(load_config(config_dir))
    else:
        assert refused(config_dir) is ErrorCode.CHECK_CATALOGUE_MISMATCH


def test_a_built_check_marked_for_slice_3a_is_refused(tmp_path: Path) -> None:
    entry = entry_text("CMP-001")
    parked = entry.replace("    slice: 2a\n", "    slice: 3a\n")
    assert parked != entry
    config_dir = config_with(tmp_path, {CHECKS_FILE: [(entry, parked)]})
    assert refused(config_dir) is ErrorCode.CHECK_CATALOGUE_MISMATCH


def test_a_3a_entry_that_is_deleted_is_refused(tmp_path: Path) -> None:
    config_dir = config_with(tmp_path, {CHECKS_FILE: [(entry_text("VAL-024"), "")]})
    assert refused(config_dir) is ErrorCode.CHECK_CATALOGUE_MISMATCH


# The `why` line of STR-001, as the repo catalogue has it (D49).
STR_001_WHY = (
    "    why: A column with no header cannot be mapped to a role, so a model or pipeline "
    "may drop it or read it wrongly.\n"
)


def test_every_check_says_why_it_matters_in_one_short_plain_sentence() -> None:
    """D49: the checks page shows "Why it matters" from the catalogue. One sentence, under
    25 words, no banned word. The loader keeps the line on the entry."""
    catalogue = load_check_catalogue(load_config(REPO_CONFIG))
    assert len(catalogue.entries) == 42
    for entry in catalogue.entries:
        why = entry.why
        assert why == why.strip() and why.endswith("."), entry.id
        assert why.count(". ") == 0, f"{entry.id}: one sentence"
        assert len(why.split()) < 25, f"{entry.id}: under 25 words"
        assert not holds_banned_word(why), entry.id
        assert "\u2014" not in why, entry.id


# 2b-2 fix round 2: five why lines claimed more than the check can show. Each stays hedged.
HEDGED_WHY = {
    "EXD-001": ("may have lost digits", "may no longer match the same record"),
    "STR-002": ("Many tools rename, overwrite or drop",),
    "TIM-002": ("likely",),
    "VAL-020": ("may not match bureau or KYC records",),
    "STR-004": ("inflates",),
}
UNSUPPORTED_WHY = {
    "EXD-001": ("has lost digits", "no longer matches", "loan"),
    "STR-002": ("Most tools",),
    "TIM-002": ("so it is a",),
    "VAL-020": ("cannot be matched",),
    "STR-004": ("doubles",),
}


@pytest.mark.parametrize("check_id", sorted(HEDGED_WHY))
def test_a_why_line_claims_only_what_the_check_can_show(check_id: str) -> None:
    catalogue = load_check_catalogue(load_config(REPO_CONFIG))
    why = next(entry.why for entry in catalogue.entries if entry.id == check_id)
    for words in HEDGED_WHY[check_id]:
        assert words in why, (check_id, words)
    for words in UNSUPPORTED_WHY[check_id]:
        assert words not in why, (check_id, words)


WRONG_VALUES = {
    "unknown_param": ("      max_lag_days: 45", "      max_lag_dayz: 45"),
    "param_not_a_number": ("      max_lag_days: 45", "      max_lag_days: forty-five"),
    "param_out_of_range": ("      k: 3.5 ", "      k: -1 "),
    "share_above_one": ("      modal_share_min: 0.90", "      modal_share_min: 1.5"),
    "bool_written_as_number": ("      allow_equal: true", "      allow_equal: 1"),
    "extra_param": ("      classes_required: 2\n", "      classes_required: 2\n      extra: 1\n"),
    "unknown_role": ("roles: {all_of: [loan_id]}", "roles: {all_of: [loan_idd]}"),
    "negative_sample_rows": ("  sample_rows: 20", "  sample_rows: -1"),
    "unknown_unit": ("    unit: file\n    measures: Work", "    unit: sheet\n    measures: Work"),
    "bad_floor": ("    STR-004: {recall_min: 0.95,", "    STR-004: {recall_min: 2,"),
    "floor_for_an_unknown_check": ("    EXD-002: {recall_min", "    EXD-999: {recall_min"),
    "repeated_id": ("  - id: STR-002", "  - id: STR-001"),
    "pattern_does_not_compile": ("scientific_pattern: '^[+-]?", "scientific_pattern: '^(([+-]?"),
    # D49 (slice 2b-2 fix round 1): every check says why it matters, in one plain line.
    "why_missing": (STR_001_WHY, ""),
    "why_empty": (STR_001_WHY, "    why: ''\n"),
    "why_blank": (STR_001_WHY, "    why: '   '\n"),
    "why_not_text": (STR_001_WHY, "    why: [one, two]\n"),
    "why_too_long": (STR_001_WHY, "    why: " + "word " * 60 + "\n"),
}  # fmt: skip


@pytest.mark.parametrize("case", sorted(WRONG_VALUES))
def test_a_wrong_value_in_the_catalogue_is_refused(tmp_path: Path, case: str) -> None:
    old, new = WRONG_VALUES[case]
    config_dir = config_with(tmp_path, {CHECKS_FILE: [(old, new)]})
    assert refused(config_dir) is ErrorCode.CONFIG_VALUE_INVALID


def test_the_cli_refuses_to_start_and_stores_nothing(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    config_dir = config_with(tmp_path, {CHECKS_FILE: [(entry_text("CMP-002"), "")]})
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "tape.csv").write_text("loan_id,amount\nL-1,100\n", encoding="utf-8")
    code = cli.main(
        [
            "run",
            *("--input", str(tmp_path / "in" / "tape.csv")),
            *("--out", str(tmp_path / "out")),
            *("--config", str(config_dir)),
            *("--phase", "inspect", "--workspace", "ws-test", "--as-of", "2026-10-31"),
        ]
    )
    captured = capfd.readouterr()
    assert code == 1
    assert "[CHECK_CATALOGUE_MISMATCH]" in captured.err.splitlines()[-1]
    assert "1 check(s) in code have no entry" in captured.err.splitlines()[-1]
    assert not (tmp_path / "out").exists(), "the engine stopped before any file was read"
    assert '"config_file": "checks/checks.yaml"' in captured.err, "the log names the file"
