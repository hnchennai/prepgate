# SPDX-License-Identifier: Apache-2.0
"""EXD-003 as the generator plants it from version 0.1.1 on.

Excel keeps 15 significant digits, and it does so for every number in a column. So the
defect tape and the demo tape hold a bank account column where every 16-digit value ends
in 0. A clean column is different: its 16-digit accounts end in 0 one time in ten, by
chance, and that is not counted.

The definition, restated in `oracle.py`: a zero tail in a cell of 17 or more digits always
counts. A 16-digit cell that ends in 0 counts only when at least 30% of the column's
16-digit cells end in 0.
"""

from pathlib import Path
from random import Random

import pytest

import oracle
from prepgate_synth import ids
from test_truth import read


def account_cells(path: Path) -> tuple[list[str], dict, int]:
    sheet, manifest, _ = read(path)
    column = next(c for c in manifest["columns"] if c["role"] == "bank_account")
    cells = oracle.Table(sheet, manifest).column(column["position"])
    return [cell.strip() for cell in cells], manifest, column["position"]


def planted(manifest: dict, position: int) -> dict[str, int]:
    return {
        d["variant"]: d["count"]
        for d in manifest["defects"]
        if d["check_id"] == "EXD-003" and d["positions"] == [position]
    }


def test_a_16_digit_account_ends_in_zero_one_time_in_ten_and_longer_ones_never() -> None:
    rng = Random(7)
    sixteen = [ids.new_account(rng, 16) for _ in range(5000)]
    assert all(len(a) == 16 and a.isdigit() and a[0] != "0" for a in sixteen)
    share = sum(a.endswith("0") for a in sixteen) / len(sixteen)
    assert 0.07 < share < 0.13, share
    for length in (9, 12, 15, 17, 18, 20):
        assert not any(ids.new_account(rng, length).endswith("0") for _ in range(2000)), length


def check_column_wide(path: Path, longer: dict[str, int]) -> None:
    cells, manifest, position = account_cells(path)
    digits = [cell for cell in cells if cell.isdigit()]
    sixteen = [cell for cell in digits if len(cell) == 16]
    assert len(sixteen) > 100 and all(cell.endswith("0") for cell in sixteen)
    assert sum(len(cell) != 16 for cell in digits) > len(sixteen), "other lengths are there too"
    found = planted(manifest, position)
    assert found == {"tail_zero_16": len(sixteen), **longer}
    listed = next(e for e in manifest["expected_findings"] if e["check_id"] == "EXD-003")
    assert listed["count"] == len(sixteen) + sum(longer.values())
    assert listed["denominator"] == sum(len(cell) >= 16 for cell in digits)


def test_the_defect_tape_holds_a_column_truncated_the_way_excel_does_it(ci_dir: Path) -> None:
    check_column_wide(ci_dir / "defects_2k.csv", {"tail_zero_17": 10, "tail_zero_18": 8})


@pytest.mark.slow
def test_the_demo_tape_holds_a_column_truncated_the_way_excel_does_it(demo_dir: Path) -> None:
    check_column_wide(demo_dir / "nbfc_retail_100k.csv", {"tail_zero_17": 40, "tail_zero_18": 30})


@pytest.mark.parametrize(
    ("name", "some_end_in_zero"),
    [("clean_small_utf8.csv", True), ("messy_layout.xlsx", True), ("corpus_01.csv", True)],
)
def test_a_clean_column_keeps_its_chance_zero_tails_and_they_are_not_counted(
    ci_dir: Path, name: str, some_end_in_zero: bool
) -> None:
    """Each of the three tapes holds some 16-digit accounts that end in 0 by chance.
    Re-measured on generator 0.1.2, which reseeds every tape: on 0.1.1 the small clean
    tape happened to hold none."""
    cells, manifest, position = account_cells(ci_dir / name)
    sixteen = [cell for cell in cells if cell.isdigit() and len(cell) == 16]
    zero = sum(cell.endswith("0") for cell in sixteen)
    assert len(sixteen) >= 20 and zero < 0.3 * len(sixteen), (zero, len(sixteen))
    assert (zero > 0) == some_end_in_zero, zero
    assert planted(manifest, position) == {}
    listed = [e for e in manifest["expected_findings"] if e["check_id"] == "EXD-003"]
    assert [e["count"] for e in listed if e["positions"] == [position]] == [0]
