# SPDX-License-Identifier: Apache-2.0
"""Criteria B and C. The oracle re-reads each file and recounts every check from simple rules.

B: every planted defect is where the manifest says, in the count it says.
C: the oracle finds nothing the manifest does not list. No accidental defects.
The comparison is exact in both directions, so one test body covers both.
"""

from pathlib import Path

import pytest

import oracle
from conftest import CI_FILES

EVERY_CHECK = {
    "STR-001", "STR-002", "STR-003", "STR-004", "STR-005", "STR-006", "STR-007", "STR-008",
    "CMP-001", "CMP-002", "CMP-003", "UNQ-001", "UNQ-002", "UNQ-003",
    "VAL-001", "VAL-002", "VAL-003", "VAL-004", "VAL-005", "VAL-010", "VAL-011", "VAL-012",
    "VAL-013", "VAL-020", "VAL-021", "VAL-022", "VAL-023", "VAL-024", "VAL-025", "VAL-026",
    "VAL-030", "CON-001", "CON-002", "CON-003", "EXD-001", "EXD-002", "EXD-003", "EXD-004",
    "OUT-001", "TIM-001", "TIM-002", "TIM-003",
}  # fmt: skip
ROW_CHECKS_OVER_20 = EVERY_CHECK - {
    "STR-001", "STR-002", "STR-003", "STR-004", "STR-005", "STR-006", "STR-008",
    "VAL-030", "TIM-001", "TIM-003",
}  # fmt: skip


def read(path: Path) -> tuple[oracle.Sheet, dict, int]:
    m = oracle.load_manifest(path)
    if path.suffix == ".xlsx":
        sheets = oracle.read_xlsx(path)
        return sheets[m["file"]["sheet"]], m, len(sheets) - 1
    return oracle.read_csv(path)[0], m, 0


def compare(path: Path) -> None:
    sheet, m, others = read(path)
    assert len(sheet.rows) - m["file"]["data_start_row"] + 1 == m["file"]["data_rows"]
    found = oracle.recount(sheet, m, others)
    listed = oracle.manifest_rows(path, m)
    expected = {(e["check_id"], tuple(sorted(e["positions"]))): e for e in m["expected_findings"]}
    assert set(found) == set(expected), "the oracle and the manifest cover different checks"
    for key, (rows, denominator) in found.items():
        e = expected[key]
        count = rows if isinstance(rows, int) else len(rows)
        assert count == e["count"], f"{key}: oracle {count}, manifest {e['count']}"
        assert denominator == e["denominator"], f"{key}: denominator"
        planted = listed.get(key, 0 if isinstance(rows, int) else set())
        if isinstance(rows, set):
            missed = len(planted - rows)
            accidental = len(rows - planted)
            assert missed == 0, f"{key}: {missed} planted rows the oracle does not see"
            assert accidental == 0, f"{key}: {accidental} failing rows the manifest does not list"
        else:
            assert planted == rows, key


def realism(path: Path) -> int:
    """Rules no check in the catalogue covers. Returns how many rows were examined."""
    sheet, m, _ = read(path)
    t = oracle.Table(sheet, m)
    listed = oracle.manifest_rows(path, m)
    examined = 0
    # N2: outstanding principal is never above the disbursed amount, unless a defect was planted.
    out, paid = t.by_role("outstanding_principal"), t.by_role("disbursed_amount")
    if out and paid:
        planted: set[int] = set()
        for (check, positions), rows in listed.items():
            if isinstance(rows, set) and check != "CMP-001" and set(positions) & {out, paid}:
                planted |= rows
        for i, (a, b) in enumerate(zip(t.column(out), t.column(paid), strict=True)):
            x, y = oracle.parse_number(a), oracle.parse_number(b)
            if x is None or y is None:
                continue
            examined += 1
            assert x <= y or t.src(i) in planted, (path.name, "outstanding above disbursed")
    # N1: the branch part of every well-formed IFSC holds a letter.
    for col in m["columns"]:
        if col["truth"].get("class") == "ifsc":
            for x in t.column(col["position"]):
                if oracle.IFSC_RE.fullmatch(x.strip()):
                    examined += 1
                    assert any(ch.isalpha() for ch in x.strip()[5:]), (path.name, "numeric branch")
    return examined


@pytest.mark.parametrize("name", CI_FILES)
def test_realism_rules_hold_outside_planted_cells(ci_dir: Path, name: str) -> None:
    assert realism(ci_dir / name) > 300


@pytest.mark.parametrize("name", CI_FILES)
def test_oracle_recount_equals_manifest_both_ways(ci_dir: Path, name: str) -> None:
    compare(ci_dir / name)


def test_defect_tape_plants_every_check_with_more_than_20_where_rows_exist(ci_dir: Path) -> None:
    planted: dict[str, int] = {}
    for name in CI_FILES:
        m = oracle.load_manifest(ci_dir / name)
        for e in m["expected_findings"]:
            if e["count"]:
                planted[e["check_id"]] = max(planted.get(e["check_id"], 0), e["count"])
    assert set(planted) == EVERY_CHECK, sorted(EVERY_CHECK - set(planted))
    m = oracle.load_manifest(ci_dir / "defects_2k.csv")
    best: dict[str, int] = {}
    for e in m["expected_findings"]:
        best[e["check_id"]] = max(best.get(e["check_id"], 0), e["count"])
    thin = sorted(c for c in ROW_CHECKS_OVER_20 if best.get(c, 0) <= 20)
    assert thin == [], f"checks with 20 or fewer planted rows in one column: {thin}"


def test_one_planted_defect_per_cell_unless_listed_as_overlap(ci_dir: Path) -> None:
    path = ci_dir / "defects_2k.csv"
    m = oracle.load_manifest(path)
    side = {rec["key"]: rec["rows"] for rec in oracle.load_side(path, ".rows.jsonl")}

    def rows_of(ref: dict) -> list[int]:
        return ref["values"] if ref["kind"] == "list" else side[ref["key"]]

    by_definition = {"CMP-001", "CMP-002", "CMP-003"}
    hits: dict[tuple[int, int], set[str]] = {}
    for d in m["defects"]:
        if d["rows"] is None or d["check_id"] in by_definition:
            continue
        anchor = d.get("planted_position") or d["position"] or 0
        for row in rows_of(d["rows"]):
            hits.setdefault((row, anchor), set()).add(d["check_id"])
    double = {cell: checks for cell, checks in hits.items() if len(checks) > 1}
    listed: dict[tuple[int, int], set[str]] = {}
    for o in m["overlaps"]:
        for row in rows_of(o["rows"]):
            listed.setdefault((row, o["position"] or 0), set()).update(o["checks"])
    assert double == listed
    assert m["overlaps"], "the defect tape must hold at least one listed overlap"


def test_clean_tapes_hold_no_defect_at_all(ci_dir: Path) -> None:
    for name in CI_FILES:
        if not name.startswith("clean_small"):
            continue
        m = oracle.load_manifest(ci_dir / name)
        for e in m["expected_findings"]:
            if e["check_id"] not in ("CMP-001",):
                assert e["count"] == 0, (name, e["check_id"], e["position"])
        variants = {d["variant"] for d in m["defects"]}
        assert variants == {"blank_structural"}


@pytest.mark.parametrize("name", ["defects_2k.csv", "messy_layout.xlsx"])
def test_total_rows_are_left_out_of_every_row_and_cell_count(ci_dir: Path, name: str) -> None:
    """Spec decision D29. A total row stays in the file and STR-004 reports it. No other
    row or cell count holds it: not in a count, not in a denominator, not in a row list."""
    path = ci_dir / name
    m = oracle.load_manifest(path)
    totals = {entry["source_row"] for entry in m["structure"]["total_rows"]}
    assert totals, "the fixture ends in a total row"
    data_rows = m["file"]["data_rows"]
    counted = data_rows - len(totals)
    listed = oracle.manifest_rows(path, m)
    for e in m["expected_findings"]:
        key = (e["check_id"], tuple(sorted(e["positions"])))
        rows = listed.get(key)
        if e["check_id"] == "STR-004":
            assert (rows, e["count"], e["denominator"]) == (totals, len(totals), data_rows)
            continue
        if e["unit"] in ("row", "cell"):
            assert e["denominator"] <= counted, key
        if e["check_id"] in ("CMP-001", "CMP-002", "CMP-003", "STR-007", "UNQ-001"):
            assert e["denominator"] == counted, key
        if isinstance(rows, set):
            assert not rows & totals, key
    for d in m["defects"]:
        if d["check_id"] != "STR-004":
            assert d["denominator"] <= max(counted, 1), d["id"]


def test_a_tape_with_no_total_row_counts_every_data_row(ci_dir: Path) -> None:
    m = oracle.load_manifest(ci_dir / "clean_small_utf8.csv")
    assert m["structure"]["total_rows"] == []
    full = [e for e in m["expected_findings"] if e["check_id"] == "CMP-001"]
    assert full and {e["denominator"] for e in full} == {m["file"]["data_rows"]}
