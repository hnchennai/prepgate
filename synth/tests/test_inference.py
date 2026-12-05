# SPDX-License-Identifier: Apache-2.0
"""S1 and S2. Column truth is re-derived from the cells alone, then compared with the manifest.

The type and class of each column are inferred by shape and validator with no manifest input.
Variant counts for names, addresses, dates and gender are recounted by the oracle's own rules.
"""

from collections import Counter
from pathlib import Path

import pytest

import oracle
from conftest import CI_FILES, DEMO_FILES
from test_truth import read

# Manifest types, grouped the way shape alone can tell them apart.
FAMILY = {
    "id": "id", "code": "id", "date": "date", "boolean": "boolean", "amount": "amount",
    "integer": "integer", "decimal": "decimal", "category": "text", "text": "text",
    "free_text": "text",
}  # fmt: skip
# Written here, not imported: spec section 8 (protected) and section 12 plus the slice brief.
PROTECTED_ROLES = {"gender", "marital_status"}
LEAKAGE_ROLES = {"write_off_date", "collection_status", "closure_date", "settlement_flag"}
UNTELLABLE = {"name"}  # a name cannot be told from a city or a firm by shape


def check(path: Path) -> None:
    sheet, m, _ = read(path)
    t = oracle.Table(sheet, m)
    empty = set(m["structure"]["empty_columns"])
    roles = set()
    for col in m["columns"]:
        p = col["position"]
        where = (path.name, p)
        cells = t.column(p)
        roles.add(col["role"])
        inferred = oracle.infer_type(cells)
        if inferred == "empty":
            assert p in empty, where
        else:
            assert inferred == FAMILY[col["type"]], (*where, inferred, col["type"])
        truth = col["truth"]
        stated = truth.get("class") if truth["kind"] in ("pii", "quasi") else None
        if stated in UNTELLABLE:
            stated = None
        seen = oracle.infer_class(cells)
        if truth.get("undecidable") and truth["kind"] == "lookalike":
            assert seen == truth["resembles"], where
        else:
            assert seen == stated, (*where, seen, stated)
        assert col["protected"] == (col["role"] in PROTECTED_ROLES), where
        assert col["leakage_suspect"] == (col["role"] in LEAKAGE_ROLES), where

        present = [x for x in cells if not oracle.is_missing(x)]
        if truth == {"kind": "pii", "class": "name"}:
            assert dict(Counter(oracle.name_variant(x) for x in present)) == col["variants"], where
        if truth == {"kind": "pii", "class": "address"}:
            assert dict(Counter(oracle.address_variant(x) for x in present)) == col["variants"], (
                where
            )
        if truth == {"kind": "quasi", "class": "gender"}:
            assert (
                dict(Counter(oracle.GENDER_WORDS[x.strip().lower()] for x in present))
                == col["variants"]
            ), where
        if col["type"] == "date":
            birth = col["role"] == "date_of_birth"
            labels = Counter()
            for x in present:
                hit = oracle.parse_date(x, t.as_of, birth)
                if hit:
                    labels[hit[1]] += 1
            assert dict(labels) == col["format_counts"], where
            if labels:
                assert col["date_format"] == labels.most_common(1)[0][0], where
            if truth == {"kind": "quasi", "class": "dob"}:
                assert sum(labels.values()) + len(cells) - len(present) + sum(
                    1 for x in present if not oracle.parse_date(x, t.as_of, True)
                ) == len(cells)
    if "loan_id" in roles:
        assert roles >= PROTECTED_ROLES and roles >= LEAKAGE_ROLES, path.name


@pytest.mark.parametrize("name", CI_FILES)
def test_type_class_flags_and_variants_inferred_from_cells_alone(ci_dir: Path, name: str) -> None:
    check(ci_dir / name)


@pytest.mark.slow
@pytest.mark.parametrize("name", DEMO_FILES)
def test_demo_type_class_flags_and_variants_inferred_from_cells_alone(
    demo_dir: Path, name: str
) -> None:
    check(demo_dir / name)


def test_inference_can_tell_a_mislabelled_column() -> None:
    """The rules must disagree with a wrong label, or the comparison above proves nothing."""
    assert oracle.infer_type(["250000", "1,25,000", "40000"] * 10) == "amount"
    assert oracle.infer_type(["12", "24", "36", "120"] * 10) == "integer"
    assert oracle.infer_type(["13.75", "9.00", "24.50"] * 10) == "decimal"
    assert oracle.infer_type(["412345678901", "2345 6789 0123"] * 10) == "id"
    assert oracle.infer_type(["Y", "N", "N"] * 10) == "boolean"
    assert oracle.infer_type(["0"] * 95 + [str(n) for n in range(30, 40)]) == "integer"
    assert oracle.infer_type(["27-11-2026", "01-Jan-2025"] * 10) == "date"
    assert oracle.infer_type(["Chennai", "Pune"] * 10) == "text"
    assert oracle.infer_class([f"6{n:09d}" for n in range(100)]) is None
    assert oracle.infer_class(["Rajesh Sharma", "Chennai"] * 20) is None
    assert oracle.name_variant("RAJESH S.") == "initials"
    assert oracle.name_variant("Mr RAJESH SHARMA") == "with_honorific"
    assert oracle.address_variant("C/o R SHARMA, NO. 4, MG ROAD") == "care_of"
