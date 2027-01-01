# SPDX-License-Identifier: Apache-2.0
"""Slice 5a: the regulatory mapping and the classification live in config files only.

Constitution: "RBI mapping lives in an editable config file, not in code". Spec section 9
and AC 20. Each file is held to a fixed shape. Anything else is refused with
CONFIG_VALUE_INVALID before a pack is drawn.
"""

import re
import shutil
from pathlib import Path

import pytest

from helpers import REPO_CONFIG, config_with
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError
from prepgate_engine.pack.config import SECTION_KEYS, load_pack_config

MAPPING = "regulatory/rbi-dg-draft-2026-07.yaml"
CROSS = "regulatory/cross-references.yaml"
CLASSES = "regulatory/classification.yaml"


def refused(tmp_path: Path, path: str, old: str, new: str) -> str:
    edited = config_with(tmp_path, {path: [(old, new)]})
    with pytest.raises(EngineError) as caught:
        load_pack_config(load_config(edited))
    return caught.value.code


def test_the_repo_mapping_loads_and_every_row_is_unverified() -> None:
    pack = load_pack_config(load_config(REPO_CONFIG))
    (instrument,) = pack.instruments
    assert instrument.path == MAPPING
    assert (instrument.status, instrument.issued_on, instrument.comments_closed_on) == (
        "draft",
        "15 Jul 2026",
        "17 Aug 2026",
    )
    clauses = [row.clause for row in instrument.rows]
    # The clause numbers the spec records, and nothing else (spec section 9).
    assert [c for c in clauses if c] == [
        "¶38 to 40",
        "¶39",
        "¶41 to 42",
        "¶47 to 51",
        "¶52 to 55",
        "¶56 to 59",
        "¶15",
        "¶8",
        "¶9 to 14",
        "¶22 to 31",
        "¶60 to 63",
        "¶16 to 21, 32 to 37, 43 to 46",
    ]
    not_covered = [row.topic for row in instrument.rows if row.coverage == "not_covered"]
    assert not_covered == ["Board", "Committees", "Roles", "Third parties", "Other paragraphs"]
    assert all(row.clause for row in instrument.rows), "every row names its paragraphs"
    assert all(row.verified_on is None and not row.verified_by for row in instrument.rows)
    # Fix round 1, S6: every row is the builder's proposal until the owner agrees it.
    assert {row.status for row in instrument.rows} == {"proposed"}
    assert {ref.status for ref in pack.cross_references} == {"proposed"}
    assert all(set(row.evidence) <= set(SECTION_KEYS) for row in instrument.rows)
    assert [ref.instrument for ref in pack.cross_references] == [
        "FREE-AI",
        "Model Risk Management guidance",
        "DPDP Act and Rules",
    ]
    assert all(ref.verified_on is None for ref in pack.cross_references)
    assert [tier.id for tier in pack.classification.tiers] == [
        "restricted",
        "confidential",
        "internal",
    ]


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (MAPPING, "evidence: [deletion]", "evidence: [deletions]"),
        (MAPPING, "coverage: partial", "coverage: most"),
        (MAPPING, "checks: all", "checks: [XYZ-001]"),
        (MAPPING, "checks: all", "checks: some"),
        (MAPPING, "topic: Board\n    evidence: []", "topic: Board\n    evidence: [pii]"),
        (MAPPING, 'clause: "¶39"', 'clause: "¶39"\n    note: extra'),
        (MAPPING, 'verified_on: ""', 'verified_on: "yesterday"'),
        (MAPPING, 'verified_on: ""', "verified_on: 2026-12-01"),  # a date needs a name
        (MAPPING, "topic: Masking", 'topic: ""'),
        (MAPPING, "status: draft", "status: 7"),
        (CROSS, "evidence: [pii, deletion]", "evidence: [pii, nowhere]"),
        (CROSS, "instrument: FREE-AI", "instrument: 12"),
        (MAPPING, "status: proposed", "status: settled"),
        (MAPPING, "    status: proposed\n", ""),
        (CROSS, "status: proposed", "status: done"),
        (CLASSES, "pan: restricted", "pan: secret"),
        (CLASSES, "  quasi_dob: confidential", "  quasi_age: confidential"),
        (CLASSES, "  tenure: internal", "  tenor: internal"),
        (CLASSES, "default_tier: restricted", "default_tier: open"),
        (CLASSES, "protected_tier: restricted", "protected_tier: high"),
    ],
)
def test_a_file_off_its_shape_is_refused(tmp_path: Path, path: str, old: str, new: str) -> None:
    assert refused(tmp_path, path, old, new) == "CONFIG_VALUE_INVALID"


def test_a_row_verified_by_a_named_person_on_a_date_is_read_as_verified(tmp_path: Path) -> None:
    edited = config_with(
        tmp_path,
        {
            MAPPING: [
                (
                    "topic: Disposal\n    evidence: [deletion]\n    checks: []\n"
                    "    coverage: partial\n    status: proposed\n"
                    '    verified_by: ""\n    verified_on: ""',
                    "topic: Disposal\n    evidence: [deletion]\n    checks: []\n"
                    "    coverage: partial\n    status: proposed\n"
                    "    verified_by: Asha Verma\n    verified_on: 2026-12-01",
                )
            ]
        },
    )
    (instrument,) = load_pack_config(load_config(edited)).instruments
    row = next(row for row in instrument.rows if row.topic == "Disposal")
    assert (row.verified_by, row.verified_on) == ("Asha Verma", "1 Dec 2026")


def test_the_mapping_files_are_found_by_folder_not_by_a_name_in_code(tmp_path: Path) -> None:
    folder = config_with(tmp_path, {})
    second = folder / "regulatory" / "another-instrument.yaml"
    text = (folder / MAPPING).read_text(encoding="utf-8")
    second.write_text(text.replace("instrument: rbi-dg-draft-2026-07", "instrument: other-2027"))
    pack = load_pack_config(load_config(folder))
    assert [item.instrument for item in pack.instruments] == ["other-2027", "rbi-dg-draft-2026-07"]


def test_a_missing_classification_file_is_refused(tmp_path: Path) -> None:
    folder = config_with(tmp_path, {})
    (folder / CLASSES).unlink()
    with pytest.raises(EngineError) as caught:
        load_pack_config(load_config(folder))
    assert caught.value.code == "CONFIG_FILE_NEEDED"


# --- fix round 1, S5: a protected attribute is Restricted whatever its class, and a column
# the engine could not classify is Restricted, so "fails closed" is true ---


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        ({"pii_class": "quasi_gender", "protected": True}, ("restricted", "protected attribute")),
        (
            {"pii_class": None, "protected": True, "role": "marital_status"},
            ("restricted", "protected attribute"),
        ),
        (
            {"pii_class": None, "role": None, "role_suggestion": None},
            ("restricted", "not classified, fails closed"),
        ),
        ({"pii_class": "quasi_dob", "protected": False}, ("confidential", "class quasi_dob")),
        ({"pii_class": None, "role": "tenure"}, ("internal", "role tenure")),
    ],
)
def test_s5_tiers_protected_first_and_an_unclassified_column_fails_closed(
    meta: dict, expected: tuple[str, str]
) -> None:
    from prepgate_engine.pack.build import tier_of

    classification = load_pack_config(load_config(REPO_CONFIG)).classification
    assert classification.default_tier == "restricted"
    assert tier_of(meta, classification) == expected


# --- slice 5c, E: a developer's own branding file changes no test ---

TESTS = Path(__file__).parent
BRANDING = "pack/branding.yaml"


def test_e_the_tests_config_never_holds_a_branding_file() -> None:
    """`config/pack/branding.yaml` is git-ignored: a developer may have one, CI never
    does. The tests read a copy of the tracked config, so the file is never in it."""
    assert BRANDING not in load_config(REPO_CONFIG).files
    assert (REPO_CONFIG / "pack" / "README.md").is_file()


def test_e_the_copy_leaves_out_the_branding_file_and_keeps_every_other(tmp_path: Path) -> None:
    from helpers import tracked_config

    source = Path(shutil.copytree(REPO_CONFIG, tmp_path / "source"))
    (source / BRANDING).write_text("version: 1\ncredit: Asha Verma\n", encoding="utf-8")
    assert BRANDING in load_config(source).files
    copy = tracked_config(source, tmp_path / "copy")
    assert load_config(copy).config_hashes == load_config(REPO_CONFIG).config_hashes
    assert sorted(p.relative_to(copy) for p in copy.rglob("*")) == sorted(
        p.relative_to(source) for p in source.rglob("*") if p != source / BRANDING
    )


def test_e_no_test_points_at_the_repo_config_folder_itself() -> None:
    """Every test reads the repo config through `helpers.REPO_CONFIG`, the tracked copy."""
    direct = re.compile(r"""(parents\[2\]|parent\.parent)\s*/\s*["']config["']""")
    found = [
        str(path.relative_to(TESTS))
        for path in sorted(TESTS.rglob("*.py"))
        if path.name != "helpers.py" and direct.search(path.read_text(encoding="utf-8"))
    ]
    assert found == []


# --- slice 5c: the cover credit (spec D41) ---


def with_branding(tmp_path: Path, text: str) -> Path:
    folder = config_with(tmp_path, {})
    (folder / BRANDING).write_text(text, encoding="utf-8")
    return folder


def test_5c_no_branding_file_means_no_credit() -> None:
    assert load_pack_config(load_config(REPO_CONFIG)).credit is None


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("credit: Asha Verma", "Asha Verma"),
        ('credit: "  Asha Verma  "', "Asha Verma"),
        ("credit: Asha Vérma Iyer", "Asha Vérma Iyer"),
        ("credit: " + "A" * 80, "A" * 80),
        ('credit: "' + " " * 5 + "A" * 80 + '"', "A" * 80),
    ],
)
def test_5c_a_valid_credit_is_read_trimmed(tmp_path: Path, line: str, expected: str) -> None:
    folder = with_branding(tmp_path, f"version: 1\n{line}\n")
    assert load_pack_config(load_config(folder)).credit == expected
