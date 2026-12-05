# SPDX-License-Identifier: Apache-2.0
"""Spec decision D29: rows detected as totals are left out of row-level and cell-level
counts, and the number left out is stated.

Every file here is written in the test. Row numbers are source rows: the header is
row 1 and the first data row is row 2.

What is held:
- A. CMP-001, VAL-001 and OUT-001 no longer count a total row, and their denominators
  drop by the number of total rows.
- B. `findings.json` states the rows left out, once. With no total row it states zero.
- The safety valve. Detection is a heuristic, so only a flagged row is left out. A real
  loan row that is not flagged is counted, wherever it sits.
- STR-004 still reports the total rows. Column-level structure checks read every row.
- D. The same file gives the same bytes on any number of threads.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from checks_helpers import checked, found, tally, tape
from helpers import REPO_CONFIG
from prepgate_engine.checks import findings_document
from prepgate_engine.checks.engine import CheckRun
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError, ErrorCode

CONSOLE_SCRIPT = Path(sys.executable).parent / "prepgate-engine"
HEADERS = ["loan_id", "sanctioned_amount", "product"]
ROLES = {"loan_id": "loan_id", "sanctioned_amount": "sanctioned_amount"}
LOANS = [[f"LN{1000 + n}", str(100000 + 2500 * n), "Home Loan"] for n in range(1, 41)]
SUM = str(sum(int(row[1]) for row in LOANS))
TOTAL = ["Total", SUM, ""]
TOTAL_AT = 42  # 40 loans in rows 2 to 41, then the total row


def left_out(run: CheckRun) -> object:
    return findings_document(run, load_config(REPO_CONFIG))["total_rows_left_out"]


def rows_named(run: CheckRun, *, but: tuple[str, ...] = ("STR-004",)) -> set[int]:
    """Every row any finding names, the findings of `but` aside."""
    return {
        row
        for finding in run.findings
        if finding.entry.id not in but
        for row in finding.result.rows or []
    }


def test_a_total_row_is_not_counted_and_the_denominators_drop_by_one(tmp_path: Path) -> None:
    """Criterion A. Its blank cell is no missing value, its label is no bad id and its
    sum is no outlier."""
    run = checked(tmp_path, tape(HEADERS, [*LOANS, TOTAL]), roles=ROLES)
    assert tally(run, "STR-004") == ("ok", 1, 41, [TOTAL_AT]), "STR-004 still reports it"
    assert tally(run, "CMP-001", "product") == ("ok", 0, 40, [])
    assert tally(run, "CMP-001", "loan_id") == ("ok", 0, 40, [])
    assert tally(run, "VAL-001", "loan_id") == ("ok", 0, 40, [])
    assert tally(run, "VAL-001", "sanctioned_amount") == ("ok", 0, 40, [])
    assert tally(run, "OUT-001", "sanctioned_amount") == ("ok", 0, 40, [])
    assert tally(run, "UNQ-001") == ("ok", 0, 40, [])
    assert tally(run, "UNQ-002") == ("ok", 0, 40, [])
    assert TOTAL_AT not in rows_named(run)
    assert run.data_rows == 41, "the row stays in the dataset"
    for finding in run.findings:
        unit, result = finding.entry.unit, finding.result
        if finding.entry.id != "STR-004" and unit in ("row", "cell") and result.denominator:
            assert result.denominator <= 40, finding.entry.id


def test_the_same_last_row_is_counted_when_it_is_not_flagged_as_a_total(tmp_path: Path) -> None:
    """The safety valve. A real loan at the foot with a blank cell and a very large
    amount is not a total row: no keyword, and its amount is not the sum. It is counted
    by every check, and the file says that nothing was left out."""
    last = ["LN2000", "987654321", ""]
    run = checked(tmp_path, tape(HEADERS, [*LOANS, last]), roles=ROLES)
    assert tally(run, "STR-004") == ("ok", 0, 41, [])
    assert tally(run, "CMP-001", "product") == ("ok", 1, 41, [TOTAL_AT])
    assert tally(run, "VAL-001", "loan_id") == ("ok", 0, 41, [])
    assert tally(run, "OUT-001", "sanctioned_amount") == ("ok", 1, 41, [TOTAL_AT])
    assert left_out(run) == {"count": 0, "source_rows": []}


def test_findings_state_the_rows_left_out_once_at_the_top_level(tmp_path: Path) -> None:
    """Criterion B. A count and the source rows. No cell text."""
    run = checked(tmp_path / "with", tape(HEADERS, [*LOANS, TOTAL]), roles=ROLES)
    document = findings_document(run, load_config(REPO_CONFIG))
    assert document["total_rows_left_out"] == {"count": 1, "source_rows": [TOTAL_AT]}
    assert document["rows"]["data_rows"] == 41  # type: ignore[index]
    # 1.1: this block was added, and the denominators no longer hold a total row.
    assert document["schema_version"] == "1.1"
    text = json.dumps(document)
    assert text.count("total_rows_left_out") == 1
    assert SUM not in text and "LN10" not in text
    plain = checked(tmp_path / "without", tape(HEADERS, LOANS), roles=ROLES)
    assert left_out(plain) == {"count": 0, "source_rows": []}
    assert tally(plain, "CMP-001", "product") == ("ok", 0, 40, [])


def test_a_real_row_after_a_total_row_is_counted_under_its_own_row_number(tmp_path: Path) -> None:
    """A sub total inside the last rows, and real loans after it. The loans after it are
    counted, and each failure is reported at the row a spreadsheet shows, not one up."""
    late = [
        ["LN3001", "150000", ""],  # row 43: a missing product
        ["LN1001", "102500", "Home Loan"],  # row 44: the loan of row 2 once more
        ["LN3003", "bad", "Home Loan"],  # row 45: an amount that is no number
    ]
    run = checked(tmp_path, tape(HEADERS, [*LOANS, ["Sub Total", SUM, ""], *late]), roles=ROLES)
    assert tally(run, "STR-004") == ("ok", 1, 44, [TOTAL_AT])
    assert left_out(run) == {"count": 1, "source_rows": [TOTAL_AT]}
    assert tally(run, "CMP-001", "product") == ("ok", 1, 43, [43])
    assert tally(run, "UNQ-001") == ("ok", 1, 43, [44])
    assert tally(run, "UNQ-002") == ("ok", 1, 43, [44])
    assert tally(run, "VAL-003", "sanctioned_amount") == ("ok", 1, 43, [45])
    assert tally(run, "VAL-001", "sanctioned_amount") == ("ok", 1, 43, [45])
    assert TOTAL_AT not in rows_named(run)


def test_two_equal_total_rows_are_not_counted_as_duplicate_rows(tmp_path: Path) -> None:
    run = checked(tmp_path, tape(HEADERS, [*LOANS, TOTAL, TOTAL]), roles=ROLES)
    assert tally(run, "STR-004") == ("ok", 2, 42, [42, 43])
    assert left_out(run) == {"count": 2, "source_rows": [42, 43]}
    assert tally(run, "UNQ-001") == ("ok", 0, 40, [])
    assert tally(run, "UNQ-002") == ("ok", 0, 40, [])


def test_column_level_structure_checks_still_read_every_row(tmp_path: Path) -> None:
    """A column that only the total row fills is not an empty column: STR-003 is about
    the file, and it is unchanged. Its cells are still missing in all 40 loans."""
    headers = [*HEADERS, "remarks"]
    loans = [[*row, ""] for row in LOANS]
    run = checked(tmp_path, tape(headers, [*loans, ["", SUM, "", "Grand Total"]]), roles=ROLES)
    assert tally(run, "STR-004") == ("ok", 1, 41, [TOTAL_AT])
    empty = found(run, "STR-003").result
    assert (empty.count, empty.denominator, empty.detail) == (0, 4, {"positions": []})
    assert tally(run, "CMP-001", "remarks") == ("ok", 40, 40, list(range(2, 42)))


def test_a_short_total_record_is_not_counted_as_a_ragged_row(tmp_path: Path) -> None:
    """STR-007 counts records, so it is a row-level count. A total record with fewer
    fields is left out. A loan record with fewer fields is still counted."""
    short_loan = ["LN1041", "202500"]
    run = checked(tmp_path, tape(HEADERS, [*LOANS, short_loan, ["Total", SUM]]), roles=ROLES)
    assert tally(run, "STR-004") == ("ok", 1, 42, [43])
    ragged = found(run, "STR-007").result
    assert (ragged.count, ragged.denominator, ragged.rows) == (1, 41, [42])
    assert (ragged.detail["short"], ragged.detail["long"]) == (1, 0)


def test_the_writer_refuses_a_finding_that_names_a_row_left_out(tmp_path: Path) -> None:
    """A later check that takes its rows from somewhere else could forget the rule. The
    writer holds every finding against the rows left out, so that cannot pass unseen."""
    config = load_config(REPO_CONFIG)
    run = checked(tmp_path, tape(HEADERS, [*LOANS, TOTAL]), roles=ROLES)
    findings_document(run, config)
    missing = found(run, "CMP-001", "product").result
    missing.count, missing.rows = 1, [TOTAL_AT]
    with pytest.raises(EngineError) as refused:
        findings_document(run, config)
    assert refused.value.code is ErrorCode.FINDINGS_SHAPE_INVALID
    missing.count, missing.rows = 0, []
    run.total_rows_left_out = [TOTAL_AT + 1]  # a row past the last data row
    with pytest.raises(EngineError) as outside:
        findings_document(run, config)
    assert outside.value.code is ErrorCode.FINDINGS_SHAPE_INVALID


def test_findings_are_the_same_bytes_on_any_number_of_threads(tmp_path: Path) -> None:
    """Criterion D, on a file with a total row. The block that states it is in the bytes."""
    source = tmp_path / "tape.csv"
    source.write_bytes(tape(HEADERS, [*LOANS, TOTAL]))
    written: dict[str, bytes] = {}
    for label, threads in (("one", "1"), ("two", "2"), ("two-again", "2")):
        out = tmp_path / label
        done = subprocess.run(
            [
                str(CONSOLE_SCRIPT),
                "run",
                *("--input", str(source)),
                *("--out", str(out)),
                *("--config", str(REPO_CONFIG)),
                *("--phase", "inspect", "--workspace", "ws-d29", "--as-of", "2026-10-31"),
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "POLARS_MAX_THREADS": threads},
        )
        assert done.returncode == 0
        written[label] = (out / "findings.json").read_bytes()
    assert written["one"] == written["two"] == written["two-again"]
    document = json.loads(written["one"])
    assert document["total_rows_left_out"] == {"count": 1, "source_rows": [TOTAL_AT]}
    missing = [f for f in document["findings"] if f["check_id"] == "CMP-001"]
    assert missing and {f["denominator"] for f in missing} == {40}
