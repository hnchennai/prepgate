# SPDX-License-Identifier: Apache-2.0
"""The checks, one behaviour at a time, on small files written here.

Spec section 5 and AC 5, criteria A, E, F and I of slice 2a-ii (design tests 42 to 44
and 48 to 54). Counts against the generator's manifest are in `test_checks_manifest.py`.
Row numbers are source rows: the header is row 1 and the first data row is row 2.
"""

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import polars as pl
import pytest

from checks_helpers import checked, found, profiled, tally, tape
from helpers import REPO_CONFIG, config_with, read_manifest
from prepgate_engine import cli
from prepgate_engine.checks import (
    FAMILIES,
    NOT_BUILT,
    findings_bytes,
    findings_document,
    quality_flags,
    run_checks,
)
from prepgate_engine.checks.findings import FINDING_KEYS, check_finding, finding_json
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.step import cell_kinds, ingest_report
from prepgate_engine.pipeline import column_fingerprints
from prepgate_engine.settings import CHECKS_FILE, load_check_catalogue, load_dictionary
from test_parsing import PER_CELL_CALLS, per_cell_problems

CONSOLE_SCRIPT = Path(sys.executable).parent / "prepgate-engine"
LOAN_ROLES = {
    "loan_id": "loan_id",
    "sanction_date": "sanction_date",
    "disbursal_date": "disbursal_date",
    "maturity_date": "maturity_date",
    "sanctioned_amount": "sanctioned_amount",
    "disbursed_amount": "disbursed_amount",
}
LOANS = tape(
    list(LOAN_ROLES),
    [
        ["L001", "15-01-2026", "15-01-2026", "15-01-2029", "100000", "100000"],
        ["L002", "20-01-2026", "18-01-2026", "18-01-2029", "200000", "250000"],
        ["L003", "21-01-2026", "25-01-2026", "25-01-2026", "300000", "300000"],
        ["L004", "22-01-2026", "26-01-2026", "20-01-2026", "50000", "40000"],
        ["L005", "", "27-01-2026", "27-01-2030", "150000", "NA"],
        ["l002 ", "23-01-2026", "28-01-2026", "28-01-2031", "75000", "75000"],
    ],
)


def inspect_args(source: Path, out: Path, config: Path = REPO_CONFIG, *extra: str) -> list[str]:
    facts = read_manifest(source)["file"]
    return [
        "run",
        *("--input", str(source)),
        *("--out", str(out)),
        *("--config", str(config)),
        *("--phase", "inspect", "--workspace", "ws-checks"),
        *("--as-of", facts["as_of_date"]),
        *("--outcome", facts["outcome"]["column"]),
        *("--outcome-meaning", facts["outcome"]["meaning"]),
        *extra,
    ]


@pytest.fixture(scope="module")
def defects_bundle(ci_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, bytes]:
    """A real Inspect of the defect tape through the CLI. The bundle, file by file."""
    out = tmp_path_factory.mktemp("defects-inspect") / "out"
    assert cli.main(inspect_args(ci_dir / "defects_2k.csv", out)) == 0
    return {path.name: path.read_bytes() for path in sorted(out.iterdir())}


# --- criterion A: every check in the catalogue runs or says why it did not ---


def test_every_check_in_config_reports_id_column_count_denominator_pass_share(
    defects_bundle: dict[str, bytes],
) -> None:
    document = json.loads(defects_bundle["findings.json"])
    catalogue = load_check_catalogue(load_config(REPO_CONFIG))
    findings = document["findings"]
    assert {item["check_id"] for item in findings} == {entry.id for entry in catalogue.entries}
    assert [item["check_id"] for item in findings] == sorted(
        (item["check_id"] for item in findings),
        key=[entry.id for entry in catalogue.entries].index,
    ), "catalogue order"
    for item in findings:
        assert set(item) == FINDING_KEYS
        if item["reason"] == "withheld_not_cleared":
            # The one finding with no denominator: empty months of a column not yet cleared.
            assert (item["check_id"], item["status"]) == ("TIM-003", "ok")
            assert type(item["count"]) is int
            assert (item["denominator"], item["pass_share"]) == (None, None)
        elif item["status"] == "ok":
            count, denominator, share = item["count"], item["denominator"], item["pass_share"]
            assert type(count) is int and type(denominator) is int and denominator > 0
            assert item["reason"] is None and 0 <= share <= 1
            ratio = round(max(0.0, 1 - count / denominator), 6)
            assert share in (ratio, 1.0 if count == 0 else 0.0)
        else:
            assert item["reason"] and item["pass_share"] is None
        if item["status"] == "not_run":
            assert (item["count"], item["denominator"], item["column"]) == (None, None, None)
    # Slice 3a-1 built the eight checks that waited for the PII patterns. Nothing is
    # left that reports `not_built`.
    not_built = [item for item in findings if item["reason"] == "not_built"]
    assert not_built == [] and frozenset() == NOT_BUILT
    summary = document["summary"]
    assert summary["checks_in_config"] == 42 and summary["findings"] == len(findings)
    assert summary["checks_ran"] == 42 and summary["checks_not_run"] == 0
    assert summary["findings_ok"] + summary["findings_not_run"] + summary[
        "findings_not_evaluable"
    ] == len(findings)
    assert document["stage"] == "inspect" and "run_id" not in document
    assert document["rows"] == {
        "data_rows": 2001,
        "data_start_row": 2,
        "row_number": "source_row",
        "sample_rows_max": 20,
    }
    # 0.1.1: rows flagged as totals are left out of row and cell counts (spec D29).
    # 0.2.0: every check gains its "why it matters" line (spec D49).
    # 0.2.1: STR-008 renamed and three reasons reworded.
    assert document["config"]["checks"]["version"] == "0.2.1"
    # Rows that come from the ingest report are capped like the rest.
    ragged = next(item for item in findings if item["check_id"] == "STR-007")
    assert (ragged["count"], len(ragged["sample_rows"]), ragged["sample_rows_truncated"]) == (
        26,
        20,
        True,
    )


def test_quality_flags_in_columns_json_name_the_checks_that_found_a_failure(
    defects_bundle: dict[str, bytes],
) -> None:
    findings = json.loads(defects_bundle["findings.json"])["findings"]
    columns = json.loads(defects_bundle["columns.json"])
    # Spec decision D29. The only missing cell of this column was the total row's, so
    # CMP-001 flagged it before the total row was left out of the counts.
    assert columns["ROI %"]["quality_flags"] == ["VAL-001", "VAL-003", "VAL-010"]
    for name, meta in columns.items():
        expected = {
            item["check_id"]
            for item in findings
            if name in item["columns"] and item["status"] == "ok" and item["count"]
        }
        assert set(meta["quality_flags"]) == expected, meta["position"]
    assert columns["Disbursal Date"]["quality_flags"].count("CON-001") == 1


def test_unmapped_role_gives_not_run_with_reason_not_a_missing_finding(tmp_path: Path) -> None:
    run = checked(tmp_path, tape(["loan_id", "sanctioned_amount"], [["L1", "100"], ["L2", "200"]]))
    order = found(run, "CON-001")
    assert (order.result.status, order.result.reason) == ("not_run", "role_not_mapped")
    assert order.result.detail == {"missing_roles": ["sanction_date", "disbursal_date"]}
    assert order.columns == () and order.result.count is None
    assert found(run, "TIM-001").result.reason == "role_not_mapped"
    assert found(run, "CMP-003").result.reason == "outcome_not_named"
    assert found(run, "VAL-030").result.reason == "outcome_not_named"
    assert tally(run, "CMP-001", "loan_id") == ("ok", 0, 2, [])


def test_coverage_says_how_many_role_bound_checks_looked_at_each_column(tmp_path: Path) -> None:
    """Fix round 1, S2. A column no role-bound check examined is named, not left out."""
    data = tape(
        [*LOAN_ROLES, "udf_1"],
        [[*row.split(","), f"U{n}"] for n, row in enumerate(LOANS.decode().splitlines()[1:])],
    )
    run = checked(tmp_path, data, roles=LOAN_ROLES)
    coverage = findings_document(run, load_config(REPO_CONFIG))["coverage"]
    assert coverage["role_bound_checks"] == 22
    assert coverage["columns"] == [
        {"column": "loan_id", "position": 1, "role_bound_checks": 1},
        {"column": "sanction_date", "position": 2, "role_bound_checks": 3},
        {"column": "disbursal_date", "position": 3, "role_bound_checks": 5},
        {"column": "maturity_date", "position": 4, "role_bound_checks": 1},
        {"column": "sanctioned_amount", "position": 5, "role_bound_checks": 2},
        {"column": "disbursed_amount", "position": 6, "role_bound_checks": 2},
        {"column": "udf_1", "position": 7, "role_bound_checks": 0},
    ]
    assert coverage["columns_examined_by_no_role_bound_check"] == [
        {"column": "udf_1", "position": 7}
    ]
    # A role that no check lists is the same to the checks as no role.
    lone = checked(tmp_path / "lone", data, roles={**LOAN_ROLES, "udf_1": "occupation"})
    none = findings_document(lone, load_config(REPO_CONFIG))["coverage"]
    assert none["columns_examined_by_no_role_bound_check"] == [{"column": "udf_1", "position": 7}]


def test_a_finding_that_names_a_column_the_frame_does_not_have_is_refused(tmp_path: Path) -> None:
    """Fix round 1, N1. The names a finding may hold come from the frame, which ingest
    named. They were taken from the findings themselves, so the test was always true."""
    import dataclasses

    run = checked(tmp_path, LOANS, roles=LOAN_ROLES)
    findings_document(run, load_config(REPO_CONFIG))
    keys = found(run, "UNQ-002")
    keys.columns = (dataclasses.replace(keys.columns[0], name="L002"),)
    with pytest.raises(EngineError) as caught:
        findings_document(run, load_config(REPO_CONFIG))
    assert caught.value.code is ErrorCode.FINDINGS_SHAPE_INVALID


def test_without_an_as_of_date_the_date_checks_say_so(tmp_path: Path) -> None:
    run = checked(tmp_path, LOANS, roles=LOAN_ROLES, as_of=None)
    for check_id in ("VAL-002", "VAL-004", "VAL-005", "CON-001", "CON-002", "TIM-001", "TIM-002"):
        assert found(run, check_id).result.reason == "as_of_missing", check_id
    assert found(run, "VAL-001", "sanction_date").result.reason == "as_of_missing"
    assert tally(run, "CON-003")[:3] == ("ok", 1, 5)


def test_a_stage_that_is_not_one_of_the_three_is_refused(tmp_path: Path) -> None:
    with pytest.raises(EngineError) as caught:
        checked(tmp_path, LOANS, stage="later")
    assert caught.value.code is ErrorCode.CHECK_STAGE_INVALID


# --- row checks between columns, and the starting values the owner accepted ---


def test_date_and_amount_order_count_only_rows_where_both_sides_parse(tmp_path: Path) -> None:
    run = checked(tmp_path, LOANS, roles=LOAN_ROLES)
    # Same-day sanction and disbursal passes. Disbursal must be strictly before maturity.
    assert tally(run, "CON-001") == ("ok", 1, 5, [3])
    assert tally(run, "CON-002") == ("ok", 2, 6, [4, 5])
    assert tally(run, "CON-003") == ("ok", 1, 5, [3])
    order = found(run, "CON-001")
    assert [column.name for column in order.columns] == ["sanction_date", "disbursal_date"]
    assert order.role_basis == "confirmed"
    # One role confirmed and one only suggested: the finding rests on the weaker basis.
    partly = checked(tmp_path / "partly", LOANS, roles={"sanction_date": "sanction_date"})
    assert found(partly, "CON-001").role_basis == "suggested"
    assert found(partly, "TIM-001").role_basis == "suggested"
    assert found(partly, "TIM-002", "sanction_date").role_basis == "confirmed"
    # The loan key is compared after trimming and upper-casing. The later row is counted.
    assert tally(run, "UNQ-002") == ("ok", 1, 6, [7])
    assert tally(run, "UNQ-001") == ("ok", 0, 6, [])
    assert tally(run, "CMP-001", "sanction_date") == ("ok", 1, 6, [6])
    assert tally(run, "CMP-002", "disbursed_amount") == ("ok", 1, 6, [6])


def test_changing_a_param_in_checks_yaml_changes_counts_with_no_code_change(
    tmp_path: Path,
) -> None:
    strict = config_with(
        tmp_path,
        {
            CHECKS_FILE: [
                # CON-002's first. The second pair then finds CON-001's, the first in the file.
                ("allow_equal: false ", "allow_equal: true  "),
                ("allow_equal: true ", "allow_equal: false "),
                ("      tolerance: 0 ", "      tolerance: 60000 "),
            ]
        },
    )
    run = checked(tmp_path / "strict", LOANS, roles=LOAN_ROLES, config_dir=strict)
    assert tally(run, "CON-001") == ("ok", 2, 5, [2, 3])
    assert tally(run, "CON-002") == ("ok", 1, 6, [5])
    assert tally(run, "CON-003") == ("ok", 0, 5, [])


def test_a_threshold_change_shows_in_the_finding_and_in_the_manifest_hash(
    ci_dir: Path, tmp_path: Path, defects_bundle: dict[str, bytes]
) -> None:
    """Criterion E, spec AC 16 at check level: the config file changes, the code does not."""
    edited = config_with(tmp_path, {CHECKS_FILE: [("      max: 60 ", "      max: 20 ")]})
    assert cli.main(inspect_args(ci_dir / "defects_2k.csv", tmp_path / "out", edited)) == 0

    def rate(findings: bytes) -> dict:
        return next(f for f in json.loads(findings)["findings"] if f["check_id"] == "VAL-010")

    before, after = (
        rate(defects_bundle["findings.json"]),
        rate((tmp_path / "out" / "findings.json").read_bytes()),
    )
    assert (before["count"], before["denominator"]) == (24, 1988)
    assert after["count"] > before["count"] and after["denominator"] == 1988
    old = json.loads(defects_bundle["manifest.json"])["config_hashes"]
    new = json.loads((tmp_path / "out" / "manifest.json").read_text())["config_hashes"]
    assert old[CHECKS_FILE] != new[CHECKS_FILE]
    assert {key: value for key, value in old.items() if key != CHECKS_FILE} == {
        key: value for key, value in new.items() if key != CHECKS_FILE
    }
    document = json.loads((tmp_path / "out" / "findings.json").read_text())
    assert document["config"]["checks"]["sha256"] == new[CHECKS_FILE]


# --- validity ---


def dated(cells: list[str], header: str = "sanction_date") -> bytes:
    return tape(["loan_id", header], [[f"L{n:03d}", cell] for n, cell in enumerate(cells)])


def test_numeric_dates_count_as_ambiguous_only_when_the_column_order_is_in_doubt(
    tmp_path: Path,
) -> None:
    roles = {"sanction_date": "sanction_date"}
    low = ["05-06-2026", "03-04-2026", "07-08-2026"]
    no_proof = checked(tmp_path / "a", dated(low), roles=roles)
    assert tally(no_proof, "VAL-005")[:3] == ("ok", 3, 3)
    proven = checked(tmp_path / "b", dated([*low, "15-06-2026"]), roles=roles)
    assert tally(proven, "VAL-005")[:3] == ("ok", 0, 4)
    both_ways = checked(tmp_path / "c", dated([*low, "15-06-2026", "06-15-2026"]), roles=roles)
    assert tally(both_ways, "VAL-002") == ("ok", 1, 5, [6]), "month first is not read"
    assert tally(both_ways, "VAL-005")[:3] == ("ok", 4, 4)
    short_year = checked(tmp_path / "d", dated([*low, "15-06-2026", "16-06-26"]), roles=roles)
    assert tally(short_year, "VAL-005") == ("ok", 1, 5, [6])
    assert tally(short_year, "VAL-004") == ("ok", 1, 5, [6]), "one cell off the usual format"


def test_a_two_digit_birth_year_is_never_read_into_the_future(tmp_path: Path) -> None:
    cells = ["15/06/65", "15/06/2030", "15/06/1990"]
    run = checked(tmp_path, dated(cells, "date_of_birth"), roles={"date_of_birth": "date_of_birth"})
    # The two-digit year is read as 1965. The four-digit year is what the file says.
    assert tally(run, "TIM-002") == ("ok", 1, 3, [3])
    assert tally(run, "VAL-005")[:2] == ("ok", 1)


def test_a_rate_column_at_one_or_below_is_flagged_as_a_possible_fraction(tmp_path: Path) -> None:
    def rates(work: str, cells: list[str]) -> tuple:
        data = tape(["loan_id", "interest_rate"], [[f"L{n}", c] for n, c in enumerate(cells)])
        finding = found(checked(tmp_path / work, data, roles={"interest_rate": "interest_rate"}),
                        "VAL-010")  # fmt: skip
        return finding.result.count, finding.result.denominator, finding.result.detail

    assert rates("a", ["0.12", "0.18", "0.09", "1"]) == (0, 4, {"possible_fraction": True})
    assert rates("b", ["12.5", "75", "-1", "about ten"]) == (2, 3, {"possible_fraction": False})


def test_domain_checks_count_over_cells_that_parsed(tmp_path: Path) -> None:
    rows = [["L1", "12", "0", "5000"], ["L2", "0", "-3", "-1"]]
    rows += [["L3", "x", "30", ""], ["L4", "-6", "", "0"]]
    data = tape(["loan_id", "tenure", "dpd", "outstanding_principal"], rows)
    roles = {"tenure": "tenure", "dpd": "dpd", "outstanding_principal": "outstanding_principal"}
    run = checked(tmp_path, data, roles=roles)
    assert tally(run, "VAL-011") == ("ok", 2, 3, [3, 5])
    assert tally(run, "VAL-012") == ("ok", 1, 3, [3])
    assert tally(run, "VAL-013") == ("ok", 1, 3, [3])
    assert tally(run, "VAL-003", "tenure") == ("ok", 1, 4, [4])


def test_a_defect_in_the_last_data_row_is_counted(tmp_path: Path) -> None:
    """Fix round 1, S4. The generator's tapes end in a total row or in a clean record, so
    a check that skipped the last row would pass them. Here the last row is a real
    record and the only one that is wrong, in every number column."""
    headers = ["loan_id", "interest_rate", "tenure", "dpd", "outstanding_principal"]
    headers += ["sanctioned_amount", "disbursed_amount", "emi_amount"]
    good = [
        [f"L{n}", "12.5", "24", "0", "5000", "100000", "90000", str(4000 + n)] for n in range(4)
    ]
    last = ["L9", "75", "0", "-1", "-5", "100000", "200000", "four thousand"]
    run = checked(tmp_path, tape(headers, [*good, last]), roles={name: name for name in headers})
    for check_id in ("VAL-010", "VAL-011", "VAL-012", "VAL-013", "CON-003"):
        assert tally(run, check_id)[1:] == (1, 5, [6]), check_id
    assert tally(run, "VAL-003", "emi_amount") == ("ok", 1, 5, [6])
    assert tally(run, "VAL-001", "emi_amount") == ("ok", 1, 5, [6])
    assert tally(run, "CMP-001", "emi_amount") == ("ok", 0, 5, [])


def test_the_outcome_must_hold_exactly_two_classes(tmp_path: Path) -> None:
    def classes(work: str, cells: list[str]) -> tuple:
        data = tape(["loan_id", "converted_flag"], [[f"L{n}", c] for n, c in enumerate(cells)])
        run = checked(tmp_path / work, data, outcome="converted_flag")
        finding = found(run, "VAL-030")
        assert finding.role_basis == "run_input" and finding.result.rows is None
        return finding.result.count, finding.result.denominator, finding.result.detail

    assert classes("a", ["Y", "N", "y ", ""]) == (0, 1, {"distinct_classes": 2})
    assert classes("b", ["Y", "Y", "Y"]) == (1, 1, {"distinct_classes": 1})
    # More than two: the finding says "more", not how many.
    assert classes("c", ["Y", "N", "M", "P", "Q"]) == (1, 1, {"distinct_classes": 3})
    run = checked(tmp_path / "d", dated(["Y", "", "NA", "N"], "converted_flag"),
                  outcome="converted_flag")  # fmt: skip
    assert tally(run, "CMP-003") == ("ok", 2, 4, [3, 4])


def test_type_conformance_goes_by_the_role_then_by_the_inferred_type(tmp_path: Path) -> None:
    data = tape(
        ["loan_id", "settlement_flag", "udf_1", "pin_code", "udf_2"],
        [
            [f"L{n:03d}", flag, mixed, pin, pin]
            for n, (flag, mixed, pin) in enumerate(
                zip(
                    ["Y", "N", "maybe", "Y"] * 5,
                    ["100", "to be confirmed"] * 10,
                    # Five PIN codes shared by nineteen rows: values that repeat, so the
                    # one leading zero does not make the column an id.
                    ["012345", *(str(560001 + n % 5) for n in range(19))],
                    strict=True,
                )
            )
        ],
    )
    run = checked(
        tmp_path, data, roles={"settlement_flag": "settlement_flag", "pin_code": "pin_code"}
    )
    assert tally(run, "VAL-001", "settlement_flag")[:3] == ("ok", 5, 20)
    unsettled = found(run, "VAL-001", "udf_1")
    assert (unsettled.result.status, unsettled.result.reason) == (
        "not_evaluable",
        "type_not_settled",
    )
    # A PIN code is inferred as a whole number. Its role says code, so no number check
    # is run on it. The same cells with no role are checked as numbers.
    assert found(run, "VAL-001", "udf_2").columns[0].kind == "integer"
    assert tally(run, "VAL-003", "udf_2") == ("ok", 1, 20, [2])
    number_checks = [f for f in run.findings if f.entry.id in ("VAL-003", "EXD-004")]
    assert "pin_code" not in [c.name for f in number_checks for c in f.columns]
    assert tally(run, "VAL-001", "pin_code")[:3] == ("ok", 0, 20)


def test_boundaries_of_three_checks_are_pinned_on_both_sides(tmp_path: Path) -> None:
    """Fix round 1, S1. Each case fails under one mutant the first suite let through."""
    # VAL-004: the odd format out has a lower place in the format list than the usual one.
    slashed = ["15/06/2026", "16/06/2026", "17/06/2026", "18/06/2026", "19-06-2026"]
    run = checked(tmp_path / "a", dated(slashed), roles={"sanction_date": "sanction_date"})
    assert tally(run, "VAL-004") == ("ok", 1, 5, [6])
    # VAL-010: the maximum itself passes, the minimum itself passes, a hair outside fails.
    rates = ["60", "60.01", "0", "-0.01", "59.99"]
    data = tape(["loan_id", "interest_rate"], [[f"L{n}", c] for n, c in enumerate(rates)])
    run = checked(tmp_path / "b", data, roles={"interest_rate": "interest_rate"})
    assert tally(run, "VAL-010") == ("ok", 2, 5, [3, 5])
    # EXD-002: three digits short is the most that counts. Four short does not.
    pins = [*(str(560001 + n) for n in range(40)), "123", "12", "12345"]
    data = tape(["loan_id", "pin_code"], [[f"L{n:03d}", c] for n, c in enumerate(pins)])
    run = checked(tmp_path / "c", data, roles={"pin_code": "pin_code"})
    assert tally(run, "EXD-002", "pin_code") == ("ok", 2, 43, [42, 44])


# --- Excel damage ---


def accounts(cells: list[str]) -> bytes:
    rows = [[f"L{n:03d}", cell] for n, cell in enumerate(cells)]
    return tape(["loan_id", "bank_account_number"], rows)


def test_a_16_digit_zero_tail_counts_only_above_the_share_in_config(tmp_path: Path) -> None:
    role = {"bank_account_number": "bank_account_number"}
    sixteen = [f"12345678901234{n}" for n in range(11, 19)]
    seventeen = ["12345678901234567", "12345678901234500", "12345678901234512"]
    few = [*sixteen, "1234567890123450", "1234567890123460", *seventeen]
    finding = found(
        checked(tmp_path / "a", accounts(few), roles=role), "EXD-003", "bank_account_number"
    )
    assert (finding.result.count, finding.result.denominator) == (1, 13)
    assert finding.result.rows == [13], "the 17-digit cell. A longer zero tail always counts"
    assert finding.result.detail == {
        "one_over_cells": 10,
        "one_over_zero_tail": 2,
        "one_over_counted": False,
    }
    many = [*sixteen[:6], *(f"12345678901234{n}0" for n in range(1, 5)), *seventeen]
    finding = found(
        checked(tmp_path / "b", accounts(many), roles=role), "EXD-003", "bank_account_number"
    )
    assert (finding.result.count, finding.result.denominator) == (5, 13)
    assert finding.result.detail["one_over_counted"] is True

    edit = ("length_16_min_share: 0.30", "length_16_min_share: 0")
    no_floor = config_with(tmp_path, {CHECKS_FILE: [edit]})
    finding = found(
        checked(tmp_path / "c", accounts(few), roles=role, config_dir=no_floor),
        "EXD-003",
        "bank_account_number",
    )
    assert (finding.result.count, finding.result.denominator) == (3, 13)


def test_lost_zeros_need_a_usual_length_and_count_the_short_all_digit_cells(
    tmp_path: Path,
) -> None:
    def pins(work: str, cells: list[str]) -> tuple:
        data = tape(["loan_id", "pin_code"], [[f"L{n:03d}", c] for n, c in enumerate(cells)])
        result = found(
            checked(tmp_path / work, data, roles={"pin_code": "pin_code"}), "EXD-002", "pin_code"
        ).result
        return result.status, result.reason, result.count, result.denominator, result.rows

    usual = [str(560001 + n) for n in range(30)]
    # Two cells one digit short, one four digits short (too short to be this), one with a letter.
    assert pins("a", [*usual, "60001", "12", "5600A1", "70002"]) == ("ok", None, 2, 34, [32, 35])
    assert pins("b", [*usual[:10], *(str(56001 + n) for n in range(10))]) == (
        "not_evaluable",
        "no_usual_length",
        None,
        None,
        None,
    )


def test_scientific_text_in_an_id_column_is_counted_and_split_by_form(tmp_path: Path) -> None:
    cells = ["412345678901", "4.12346E+11", "4.1E+11", "512345678902", "1E+11", "E+11", "3E10"]
    data = tape(["loan_id", "aadhaar_no"], [[f"L{n:03d}", c] for n, c in enumerate(cells)])
    finding = found(
        checked(tmp_path, data, roles={"aadhaar_no": "aadhaar"}), "EXD-001", "aadhaar_no"
    )
    assert (finding.result.count, finding.result.denominator) == (3, 7)
    assert finding.result.rows == [3, 4, 6]
    assert finding.result.detail == {"text_scientific": 3, "numeric_stored": 0}


def test_grouped_amounts_are_counted_as_text_that_standardise_will_parse(tmp_path: Path) -> None:
    lines = 'loan_id,sanctioned_amount\nL1,"1,00,000"\nL2,250000\nL3,"100,000"\nL4,"1,2,3"\n'
    run = checked(tmp_path, lines.encode(), roles={"sanctioned_amount": "sanctioned_amount"})
    assert tally(run, "EXD-004") == ("ok", 2, 4, [2, 4])
    assert tally(run, "VAL-003", "sanctioned_amount") == ("ok", 1, 4, [5])


# --- outliers and timeliness: counts only, for a column that is not cleared ---


def amounts(cells: list[str]) -> bytes:
    return tape(["loan_id", "emi_amount"], [[f"L{n:03d}", cell] for n, cell in enumerate(cells)])


def test_outliers_are_far_from_the_median_on_the_log_scale(tmp_path: Path) -> None:
    role = {"emi_amount": "emi_amount"}
    usual = [str(5000 + 10 * n) for n in range(40)]
    run = checked(tmp_path / "a", amounts([*usual, "9000000", "2", "0", "-5"]), roles=role)
    assert tally(run, "OUT-001") == ("ok", 2, 42, [42, 43]), "zero and negatives are not examined"
    assert found(run, "OUT-001").result.detail == {}, "no median, no spread, no fence"
    for work, cells in (("few", usual[:20]), ("flat", [*["5000"] * 40, "9000000"])):
        result = found(checked(tmp_path / work, amounts(cells), roles=role), "OUT-001").result
        assert (result.status, result.reason) == ("not_evaluable", "spread_not_measurable")
        assert (result.count, result.rows, result.detail) == (None, None, {})


def test_changing_the_outlier_strength_changes_the_count(tmp_path: Path) -> None:
    cells = [str(5000 + 10 * n) for n in range(40)] + ["5600"]
    loose = found(
        checked(tmp_path / "a", amounts(cells), roles={"emi_amount": "emi_amount"}), "OUT-001"
    )
    tight = config_with(tmp_path, {CHECKS_FILE: [("      k: 3.5 ", "      k: 0.5 ")]})
    strict = found(
        checked(
            tmp_path / "b", amounts(cells), roles={"emi_amount": "emi_amount"}, config_dir=tight
        ),
        "OUT-001",
    )
    assert loose.result.count == 0 and strict.result.count > 0


@pytest.mark.parametrize(
    ("latest", "count", "future_cells"),
    [("16-09-2026", 0, 0), ("15-09-2026", 1, 0), ("15-11-2026", 1, 1)],
    ids=["45_days_before", "46_days_before", "after_the_as_of_date"],
)
def test_the_latest_date_is_held_against_the_as_of_date(
    tmp_path: Path, latest: str, count: int, future_cells: int
) -> None:
    rows = [["L1", "14-03-2026", "20-01-2026"], ["L2", latest, "25-02-2026"]]
    data = tape(
        ["loan_id", "last_payment_date", "disbursal_date"], [*rows, ["L3", "", "13-05-2026"]]
    )
    roles = {"last_payment_date": "last_payment_date", "disbursal_date": "disbursal_date"}
    run = checked(tmp_path, data, roles=roles)
    fresh = found(run, "TIM-001")
    assert [column.name for column in fresh.columns] == ["last_payment_date", "disbursal_date"]
    assert (fresh.result.count, fresh.result.denominator) == (count, 1)
    # Test 50 of the design: no lag in days, no latest date, no list of months.
    assert fresh.result.detail == {} and fresh.result.rows is None
    assert tally(run, "TIM-002", "last_payment_date")[1] == future_cells
    # Fix round 1, S3. The months in the span are a range statistic of the column. For a
    # column that is not cleared the finding holds the count of empty months and no more.
    gaps = found(run, "TIM-003")
    assert (gaps.result.status, gaps.result.reason) == ("ok", "withheld_not_cleared")
    # Fix round 2, R1: empty months are counted inside the p05 to p95 window. Of three
    # dates that window is January to February, so the count is 0. This test held the
    # count over the whole span (2: March and April) before. A window with gaps in it
    # is in `test_id_checks.py` and `test_fix_round_2.py`.
    assert (gaps.result.count, gaps.result.denominator) == (0, None)
    assert gaps.result.detail == {} and gaps.result.rows is None
    written = finding_json(gaps, run)
    assert (written["count"], written["denominator"], written["pass_share"]) == (0, None, None)
    check_finding(written, run, frozenset(roles))
    # Fix round 1, B4: three dates are too few to show a range of, cleared or not. This
    # test pinned the span of a three-row cleared column before. The full finding of a
    # cleared column with enough dates is held in `test_fix_round_1.py`.
    cleared = checked(tmp_path / "cleared", data, roles=roles, cleared=("disbursal_date",))
    full = found(cleared, "TIM-003")
    assert (full.result.status, full.result.reason) == ("ok", "withheld_too_few_cells")
    assert (full.result.count, full.result.denominator) == (0, None)
    assert finding_json(full, cleared)["pass_share"] is None
    check_finding(finding_json(full, cleared), cleared, frozenset(roles))
    assert finding_json(fresh, run)["pass_share"] == (1.0 if count == 0 else 0.0)


# --- structure ---


def test_structure_checks_report_what_ingest_found(tmp_path: Path) -> None:
    lines = [
        "loan_id,,sanction_date,LOAN_ID ,sanctioned_amount",
        "L1,,15-01-2026,A1,100",
        "L2,,16-01-2026,A2,200,EXTRA",
        "L3,,17-01-2026,A3",
        "L4,,18-01-2026,A4,400",
        "Total,,,,700",
    ]
    run = checked(tmp_path, ("\n".join(lines) + "\n").encode())
    assert tally(run, "STR-001")[:3] == ("ok", 1, 5) and tally(run, "STR-002")[:3] == ("ok", 1, 5)
    assert found(run, "STR-001").result.detail == {"positions": [2]}
    assert found(run, "STR-002").result.detail == {"positions": [4]}
    assert tally(run, "STR-003")[:3] == ("ok", 1, 5)
    assert found(run, "STR-003").result.detail == {"positions": [2]}
    assert tally(run, "STR-004") == ("ok", 1, 5, [6])
    assert found(run, "STR-004").result.detail == {"keyword": 1, "sum_row": 0}
    ragged = found(run, "STR-007")
    # Spec decision D29: the total row of row 6 is left out of the row counts. STR-004
    # above still counts over all 5 data rows. It was (2, 5, [3, 4]) before.
    assert (ragged.result.count, ragged.result.denominator, ragged.result.rows) == (2, 4, [3, 4])
    assert ragged.result.detail == {"long": 1, "short": 1, "overflow_columns": 1}
    assert tally(run, "STR-005")[:3] == ("ok", 0, 1) and tally(run, "STR-006")[:3] == ("ok", 0, 1)
    assert tally(run, "STR-008")[:3] == ("ok", 0, 1)
    # The extra field of the long record sits in a sixth, unnamed column. The per-column
    # checks cover the five columns the header names.
    per_column = [f for f in run.findings if f.entry.id == "CMP-001"]
    assert [f.columns[0].position for f in per_column] == [1, 2, 3, 4, 5]
    # Four loans are counted, the total row is not (D29). It was 5 before.
    assert tally(run, "UNQ-001") == ("ok", 0, 4, [])
    assert {f.result.denominator for f in per_column} == {4}


def test_exact_duplicate_rows_are_compared_after_trimming(tmp_path: Path) -> None:
    data = tape(
        ["loan_id", "sanctioned_amount"],
        [["L1", "100"], ["L2", "200"], [" L1 ", "100 "], ["L1", "101"], ["L2", "200"]],
    )
    assert tally(checked(tmp_path, data), "UNQ-001") == ("ok", 2, 5, [4, 6])


def test_duplicate_rows_are_capped_when_they_are_collected(tmp_path: Path) -> None:
    """Fix round 1, N3. The count is whole. The row list is cut where it is made."""
    rows = [["L1", "100"]] * 31 + [["L2", "200"]]
    ctx = profiled(tmp_path, tape(["loan_id", "sanctioned_amount"], rows))
    assert ctx.frame is not None
    run = run_checks(
        ctx.frame, ctx.columns, ctx.config, ctx.run_inputs, "inspect", report=ingest_report(ctx)
    )
    copies = found(run, "UNQ-001").result
    assert (copies.count, copies.denominator) == (30, 32)
    assert copies.rows == list(range(3, 23)), "the 20 lowest source rows, and no more in memory"


def test_rows_that_only_share_a_hash_are_compared_and_found_different() -> None:
    """UNQ-001 looks only at rows whose hash is shared. A shared hash is not yet a copy."""
    from prepgate_engine.checks.uniqueness import later_copies

    base = pl.DataFrame({"c0": ["L1", "L2", " L1", "L3", "L2"], "c1": ["a", "b", "a ", "c", "x"]})
    cells = [pl.col(name).str.strip_chars().fill_null("") for name in ("c0", "c1")]
    # As if every row had the same hash: the exact comparison still counts only the copy.
    assert later_copies(base, cells, pl.Series([True] * 5)).to_list() == [2]
    # Only the rows that were marked are compared.
    marked = pl.Series([True, False, True, False, False])
    assert later_copies(base, cells, marked).to_list() == [2]
    assert later_copies(base, cells, pl.Series([True, True, False, True, True])).to_list() == []


# --- what a finding may hold ---


def test_sample_rows_are_source_rows_capped_sorted_and_flagged_truncated(tmp_path: Path) -> None:
    cells = ["" if n % 4 else f"B{n}" for n in range(40)]
    data = tape(["loan_id", "branch"], [[f"L{n:03d}", cell] for n, cell in enumerate(cells)])

    def written(config_dir: Path) -> dict:
        capped = profiled(tmp_path / config_dir.parent.name / "run", data, config_dir=config_dir)
        assert capped.frame is not None
        run = run_checks(
            capped.frame, capped.columns, capped.config, capped.run_inputs, "inspect",
            report=ingest_report(capped), kinds=cell_kinds(capped),
        )  # fmt: skip
        document = findings_document(run, capped.config)
        return next(
            f
            for f in document["findings"]
            if f["check_id"] == "CMP-001" and f["column"] == "branch"
        )  # type: ignore[union-attr]

    missing = written(REPO_CONFIG)
    assert (missing["count"], missing["denominator"]) == (30, 40)
    expected = [n + 2 for n in range(40) if n % 4][:20]
    assert missing["sample_rows"] == expected and missing["sample_rows_truncated"] is True
    off = config_with(
        tmp_path / "off", {CHECKS_FILE: [("  sample_rows: 20 ", "  sample_rows: 0 ")]}
    )
    silent = written(off)
    assert (silent["count"], silent["sample_rows"], silent["sample_rows_truncated"]) == (
        30,
        [],
        True,
    )


def test_findings_detail_holds_no_string_outside_the_fixed_list(
    defects_bundle: dict[str, bytes], tmp_path: Path
) -> None:
    """Design test 49. First the written file, then the writer's own refusal as a control."""
    findings = json.loads(defects_bundle["findings.json"])["findings"]
    role_ids = {role.id for role in load_dictionary(load_config(REPO_CONFIG)).roles}
    for item in findings:
        for value in item["detail"].values():
            items = value if isinstance(value, list) else [value]
            assert all(
                type(part) in (int, bool) or (isinstance(part, str) and part in role_ids)
                for part in items
            ), item["check_id"]

    run = checked(tmp_path, LOANS, roles=LOAN_ROLES)
    names = frozenset(LOAN_ROLES)
    good = finding_json(found(run, "CON-001"), run)
    check_finding(good, run, names)
    for bad in (
        good | {"detail": {"latest": "2026-10-31"}},
        good | {"detail": {"median": 11.25}},
        good | {"detail": {"values": ["L002"]}},
        good | {"column": "L002", "columns": ["L002"]},
        good | {"reason": "sanction date 20-01-2026 is late"},
        good | {"sample_rows": [3, 99]},
        good | {"top_value": 1},
        {key: value for key, value in good.items() if key != "detail"},
    ):
        with pytest.raises(EngineError) as caught:
            check_finding(bad, run, names)
        assert caught.value.code is ErrorCode.FINDINGS_SHAPE_INVALID


def test_checks_do_not_change_the_frame(tmp_path: Path) -> None:
    ctx = profiled(tmp_path, LOANS)
    assert ctx.frame is not None
    before = column_fingerprints(ctx.frame)
    run = run_checks(
        ctx.frame, ctx.columns, ctx.config, ctx.run_inputs, "inspect", report=ingest_report(ctx)
    )
    assert column_fingerprints(ctx.frame) == before and ctx.frame.columns == list(LOAN_ROLES)
    assert all(dtype == pl.String for dtype in ctx.frame.dtypes)
    assert quality_flags(run), "the run found something, so the test looked at a real pass"


def test_checks_read_a_frame_that_standardise_has_typed(tmp_path: Path) -> None:
    """Decision 1: the same function runs after standardise, on typed columns."""
    ctx = profiled(tmp_path, LOANS)
    assert ctx.frame is not None
    for name, role in LOAN_ROLES.items():
        ctx.columns[name].role = role
    typed = ctx.frame.with_columns(
        *(pl.col(name).str.to_date("%d-%m-%Y", strict=False) for name in list(LOAN_ROLES)[1:4]),
        *(pl.col(name).cast(pl.Float64, strict=False) for name in list(LOAN_ROLES)[4:]),
    )
    run = run_checks(
        typed, ctx.columns, ctx.config, ctx.run_inputs, "after",
        report=ingest_report(ctx), all_rows=True,
    )  # fmt: skip
    assert run.stage == "after"
    assert tally(run, "CON-001") == ("ok", 1, 5, [3])
    assert tally(run, "CON-002") == ("ok", 2, 6, [4, 5])
    assert tally(run, "CON-003") == ("ok", 1, 5, [3])
    assert tally(run, "CMP-001", "disbursed_amount") == ("ok", 1, 6, [6])
    assert tally(run, "VAL-005", "sanction_date")[:2] == ("ok", 0)
    assert json.loads(findings_bytes(run, ctx.config))["stage"] == "after"


# --- criterion I: no Python per cell ---


def test_no_python_per_cell_calls_in_checks_or_profile() -> None:
    assert len(FAMILIES) == 9
    assert per_cell_problems("checks") == []
    assert per_cell_problems("profile") == []
    assert per_cell_problems("roles") == []
    flagged = [
        node.func.attr  # type: ignore[union-attr]
        for node in ast.walk(ast.parse("f.map_elements(g)\nfor r in f.iter_rows(): pass\nf.rows()"))
        if isinstance(node, ast.Call)
    ]
    assert set(flagged) <= PER_CELL_CALLS and len(flagged) == 3, "the scan knows these calls"
    source = "".join(
        path.read_text(encoding="utf-8")
        for path in sorted((Path(cli.__file__).parent / "checks").glob("*.py"))
    )
    assert "pandera" not in source


# --- criterion F: the same file and config give the same bytes ---


def test_findings_json_is_byte_identical_on_two_runs_and_across_thread_counts(
    ci_dir: Path, tmp_path: Path, defects_bundle: dict[str, bytes]
) -> None:
    source = ci_dir / "defects_2k.csv"
    assert cli.main(inspect_args(source, tmp_path / "again")) == 0
    assert (tmp_path / "again" / "findings.json").read_bytes() == defects_bundle["findings.json"]
    for threads in ("1", "2"):
        out = tmp_path / f"threads-{threads}"
        done = subprocess.run(
            [str(CONSOLE_SCRIPT), *inspect_args(source, out)],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "POLARS_MAX_THREADS": threads},
        )
        assert done.returncode == 0, done.stderr
        assert (out / "findings.json").read_bytes() == defects_bundle["findings.json"], threads
        assert (out / "columns.json").read_bytes() == defects_bundle["columns.json"], threads
