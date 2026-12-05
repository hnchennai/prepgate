# SPDX-License-Identifier: Apache-2.0
"""The engine's findings against the generator's manifest of what was planted.

Constitution section 3 (detection claims are measured), spec AC 5 and scenario 3,
criteria B, C and D of slice 2a-ii (design tests 44 to 47, section 10.2).

How the comparison works:
- The test reads the manifest. The engine never does.
- The manifest's true roles become confirmed roles, through the role map of the role
  tests. The checks then run in memory and hand back every failing row.
- Exact checks: for every finding the manifest expects, the engine reports the same
  count, the same denominator and the same failing rows.
- Heuristic checks (total rows, lost zeros, 16-digit truncation, outliers): recall and
  precision against the planted rows, with the floors of `config/checks/checks.yaml`.
- What the engine reports and the manifest does not list must hold no failure. One
  exception, by the generator's own definition: it lists type conformance (VAL-001) for
  boolean, date and number columns only. For the other columns the count is the engine's.

Definitions are not bent to make numbers meet. Where the engine and the generator
define a check differently, the difference is pinned here with the counts on both sides.
"""

import json
from pathlib import Path

import polars as pl
import pytest

from checks_helpers import checked_against_manifest, manifest_inputs, manifest_rows
from helpers import REPO_CONFIG, config_with, ingest_context, lineage_events, read_manifest
from prepgate_engine.checks import NOT_BUILT, CheckRun, findings_document, run_checks
from prepgate_engine.checks.step import CheckStep
from prepgate_engine.config import load_config
from prepgate_engine.context import RunContext
from prepgate_engine.ingest.step import IngestStep, cell_kinds, ingest_report
from prepgate_engine.parsing import date_parts
from prepgate_engine.pipeline import column_fingerprints
from prepgate_engine.profile.step import ProfileStep
from prepgate_engine.settings import CHECKS_FILE, load_check_catalogue, load_parsing_settings

CATALOGUE = load_check_catalogue(load_config(REPO_CONFIG))
HEURISTIC = tuple(CATALOGUE.heuristic)
EXACT = tuple(
    entry.id
    for entry in CATALOGUE.entries
    if entry.id not in NOT_BUILT and entry.id not in HEURISTIC
)
# Fix round 2, R1. TIM-003 counts empty months inside the p05 to p95 month window of the
# column, so that the list of empty months cannot give away an early row's month. The
# generator's manifest counts over the whole span. The two are no longer the same
# measure, so TIM-003 is not held to the manifest. It is held to the window worked out
# from the data in `window_truth` below, and the difference from the manifest is printed.
WINDOWED = ("TIM-003",)
MANIFEST_EXACT = tuple(check_id for check_id in EXACT if check_id not in WINDOWED)
# The defect tape plants a failure for every exact check but these three, which it
# holds at zero on purpose: no title rows, one sheet, an outcome with two classes.
# Accounts of the defect tape's bank account column that Excel truncated. Planted that
# way from generator 0.1.1 on. Re-measured on 0.1.2, which reseeds every tape: 251 before.
DEFECT_TAPE_TRUNCATED = 248
ZERO_ON_THE_DEFECT_TAPE = {"STR-005", "STR-006", "VAL-030"}
CI_TAPES = ("defects_2k.csv", "messy_layout.xlsx", "clean_small_utf8.csv", "clean_small_cp1252.csv")
# The generator lists VAL-001 for columns of these true types only.
TYPES_WITH_LISTED_CONFORMANCE = ("boolean", "date", "amount", "integer", "decimal")

type Key = tuple[str, tuple[int, ...]]
type Compared = tuple[dict, CheckRun, Path]


def engine_findings(run: CheckRun) -> dict[Key, object]:
    return {
        (finding.entry.id, tuple(column.position for column in finding.columns)): finding
        for finding in run.findings
    }


def exact_differences(compared: Compared, check_ids: tuple[str, ...]) -> list[tuple]:
    """Every way the engine's exact findings differ from the manifest's. Empty when equal."""
    manifest, run, source = compared
    got = engine_findings(run)
    expected = {
        (item["check_id"], tuple(item["positions"])): item
        for item in manifest["expected_findings"]
        if item["check_id"] in check_ids
    }
    differences: list[tuple] = []
    for key, item in expected.items():
        finding = got.get(key)
        if finding is None:
            differences.append(("not reported", key, item["count"], item["denominator"]))
            continue
        result = finding.result  # type: ignore[attr-defined]
        if (result.count, result.denominator) != (item["count"], item["denominator"]):
            differences.append(
                ("count or denominator", key, result.count, result.denominator, item["count"])
            )
        planted = manifest_rows(source, manifest, key[0], list(key[1]))
        # Fix round 1, S4. A check that counts rows or cells and found some must name
        # them, and so must the manifest. Rows missing on either side is a difference.
        row_wise = item["unit"] in ("row", "cell") and bool(item["count"] or result.count)
        if row_wise and result.rows is None:
            differences.append(("no rows from the engine", key, result.count))
        elif row_wise and item["count"] and not planted:
            differences.append(("no rows in the manifest", key, item["count"]))
        elif result.rows is not None and set(result.rows) != planted:
            differences.append(
                ("rows", key, len(set(result.rows) - planted), len(planted - set(result.rows)))
            )
    true_type = {column["position"]: column["type"] for column in manifest["columns"]}
    for key, finding in got.items():
        result = finding.result  # type: ignore[attr-defined]
        if key in expected or key[0] not in check_ids or not result.count:
            continue
        engine_defined = (
            key[0] == "VAL-001" and true_type[key[1][0]] not in TYPES_WITH_LISTED_CONFORMANCE
        )
        if not engine_defined:
            differences.append(("not in the manifest", key, result.count, result.denominator))
    return differences


def recall_and_precision(compared: Compared, check_id: str) -> tuple[int, int, int]:
    """(planted rows the engine flagged, planted rows, flagged rows) over every target."""
    manifest, run, source = compared
    got = engine_findings(run)
    hit = planted = flagged = 0
    for item in manifest["expected_findings"]:
        if item["check_id"] != check_id:
            continue
        key = (check_id, tuple(item["positions"]))
        truth = manifest_rows(source, manifest, check_id, item["positions"])
        finding = got.get(key)
        rows = set(finding.result.rows or []) if finding is not None else set()  # type: ignore[attr-defined]
        hit, planted, flagged = hit + len(rows & truth), planted + len(truth), flagged + len(rows)
    return hit, planted, flagged


def assert_floors(compared: Compared, check_id: str, label: str) -> None:
    hit, planted, flagged = recall_and_precision(compared, check_id)
    floor = CATALOGUE.heuristic[check_id]
    recall = hit / planted if planted else None
    precision = hit / flagged if flagged else None
    print(
        f"MEASURED {check_id} on {label}: planted {planted}, flagged {flagged}, both {hit}, "
        f"recall {recall}, precision {precision}"
    )
    if planted:
        assert hit / planted >= floor.recall_min
    if flagged and floor.precision_min is not None:
        assert hit / flagged >= floor.precision_min


@pytest.fixture(scope="module")
def ci_compared(ci_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Compared]:
    work = tmp_path_factory.mktemp("ci-compared")
    compared: dict[str, Compared] = {}
    for name in CI_TAPES:
        manifest, run, _ = checked_against_manifest(work / name, ci_dir / name)
        compared[name] = (manifest, run, ci_dir / name)
    return compared


@pytest.fixture(scope="module")
def demo_compared(demo_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> Compared:
    source = demo_dir / "nbfc_retail_100k.csv"
    manifest, run, _ = checked_against_manifest(tmp_path_factory.mktemp("demo-compared"), source)
    return manifest, run, source


# --- criterion B: exact checks equal the manifest in count, denominator and rows ---


@pytest.mark.parametrize("check_id", MANIFEST_EXACT)
def test_exact_check_counts_match_manifest_on_the_defect_tape(
    ci_compared: dict[str, Compared], check_id: str
) -> None:
    """One test per check id, in catalogue order (design test 44)."""
    compared = ci_compared["defects_2k.csv"]
    assert exact_differences(compared, (check_id,)) == []
    listed = [e for e in compared[0]["expected_findings"] if e["check_id"] == check_id]
    assert listed, "the manifest lists this check, so the test compared something"
    planted = sum(item["count"] for item in listed)
    assert (planted == 0) == (check_id in ZERO_ON_THE_DEFECT_TAPE)


@pytest.mark.parametrize("name", CI_TAPES)
def test_findings_match_manifest_expected_findings_exactly_for_exact_checks(
    ci_compared: dict[str, Compared], name: str
) -> None:
    compared = ci_compared[name]
    assert exact_differences(compared, MANIFEST_EXACT) == []
    expected = [e for e in compared[0]["expected_findings"] if e["check_id"] in MANIFEST_EXACT]
    rows = sum(
        len(manifest_rows(compared[2], compared[0], e["check_id"], e["positions"]))
        for e in expected
    )
    print(f"MEASURED {name}: {len(expected)} expected findings equal, {rows} failing rows equal")
    assert len(expected) > 150
    if name == "defects_2k.csv":
        assert rows > 10000 and len(EXACT) == 38 and len(MANIFEST_EXACT) == 37


def test_the_comparison_reports_a_count_that_is_off_by_one(
    ci_compared: dict[str, Compared],
) -> None:
    """The harness itself. A comparison that cannot fail proves nothing."""
    manifest, run, source = ci_compared["defects_2k.csv"]
    assert exact_differences((manifest, run, source), ("VAL-012",)) == []
    shifted = {
        **manifest,
        "expected_findings": [
            item | {"count": item["count"] + 1} if item["check_id"] == "VAL-012" else item
            for item in manifest["expected_findings"]
        ],
    }
    assert [d[0] for d in exact_differences((shifted, run, source), ("VAL-012",))] == [
        "count or denominator"
    ]
    fewer_rows = {
        **manifest,
        "defects": [
            item | {"rows": {"kind": "list", "values": item["rows"]["values"][1:]}}
            if item["check_id"] == "VAL-012"
            else item
            for item in manifest["defects"]
        ],
    }
    assert [d[0] for d in exact_differences((fewer_rows, run, source), ("VAL-012",))] == ["rows"]
    # Rows missing on one side, with a count above zero, is a difference (fix round 1, S4).
    rowless = {
        **manifest,
        "defects": [d for d in manifest["defects"] if d["check_id"] != "VAL-012"],
    }
    assert [d[0] for d in exact_differences((rowless, run, source), ("VAL-012",))] == [
        "no rows in the manifest"
    ]
    finding = engine_findings(run)[("VAL-012", (37,))]
    kept, finding.result.rows = finding.result.rows, None  # type: ignore[attr-defined]
    try:
        assert [d[0] for d in exact_differences((manifest, run, source), ("VAL-012",))] == [
            "no rows from the engine"
        ]
    finally:
        finding.result.rows = kept  # type: ignore[attr-defined]
    unlisted = {
        **manifest,
        "expected_findings": [
            e for e in manifest["expected_findings"] if e["check_id"] != "VAL-012"
        ],
    }
    assert exact_differences((unlisted, run, source), ("VAL-012",))[0][0] == "not in the manifest"


def test_type_conformance_on_other_columns_is_the_engines_own_count(
    ci_compared: dict[str, Compared],
) -> None:
    """Decision 9, first of the four definitions the generator asks to have confirmed.

    The generator lists VAL-001 for boolean, date and number columns. The engine reports
    it for every column. On an id column it counts cells that are not written like an id.
    """
    manifest, run, _ = ci_compared["defects_2k.csv"]
    listed = {
        item["positions"][0]
        for item in manifest["expected_findings"]
        if item["check_id"] == "VAL-001"
    }
    own = {
        finding.columns[0].position: (finding.result.count, finding.result.denominator)
        for finding in run.findings
        if finding.entry.id == "VAL-001"
        and finding.columns[0].position not in listed
        and finding.result.count
    }
    print(f"MEASURED VAL-001 on columns the manifest does not list, position: (count, cells) {own}")
    # Re-measured on generator 0.1.2, which reseeds every tape. Column 2 is the loan id.
    # Its one failure was the label of the total row, which is left out now (spec
    # decision D29). On 0.1.2 before that decision: {2: (1, 1996), 19: (6, 1945),
    # 20: (30, 1937), 21: (35, 1995), 24: (12, 2000)}.
    assert own == {19: (6, 1945), 20: (30, 1937), 21: (35, 1995), 24: (12, 2000)}


def window_truth(ctx: RunContext, position: int) -> tuple[int, int, int, int, list[int]]:
    """TIM-003 worked out here from the data: (empty months, months in the window, first
    month, last month, the empty months). The window runs from the month of the 5th
    percentile date to the month of the 95th, each the lower of its two neighbours."""
    assert ctx.frame is not None and ctx.run_inputs.as_of_date is not None
    name = ctx.frame.columns[position - 1]
    parts = date_parts(pl.col(name), load_parsing_settings(ctx.config), ctx.run_inputs.as_of_date)
    read = ctx.frame.select(parts.day_first.alias("day"))["day"].to_list()
    days = sorted(day for day in read if day is not None)
    low, high = (days[int((len(days) - 1) * share)] for share in (0.05, 0.95))
    seen = {day.year * 12 + day.month for day in days}
    window = range(low.year * 12 + low.month, high.year * 12 + high.month + 1)

    def yyyymm(month: int) -> int:
        return (month - 1) // 12 * 100 + (month - 1) % 12 + 1

    empty = [yyyymm(month) for month in window if month not in seen]
    return len(empty), len(window), yyyymm(window[0]), yyyymm(window[-1]), empty


def windowed_gaps(work: Path, source: Path, *, cleared: bool) -> tuple[dict, object, tuple]:
    manifest, run, ctx = checked_against_manifest(work, source, clear_coverage_date=cleared)
    listed = next(e for e in manifest["expected_findings"] if e["check_id"] == "TIM-003")
    result = engine_findings(run)[("TIM-003", tuple(listed["positions"]))].result  # type: ignore[attr-defined]
    return listed, result, window_truth(ctx, listed["positions"][0])


@pytest.mark.parametrize("name", ["defects_2k.csv", "clean_small_utf8.csv", "messy_layout.xlsx"])
def test_empty_months_of_a_cleared_column_equal_the_window_worked_out_from_the_data(
    ci_dir: Path, tmp_path: Path, name: str
) -> None:
    """Fix round 2, R1. The cleared arm, held to the window and not to the manifest."""
    listed, result, (count, span, first, last, empty) = windowed_gaps(
        tmp_path, ci_dir / name, cleared=True
    )
    print(
        f"MEASURED TIM-003 on {name}: manifest, whole span, {listed['count']} of "
        f"{listed['denominator']}. Engine, p05 to p95 window, {result.count} of "  # type: ignore[attr-defined]
        f"{result.denominator}"  # type: ignore[attr-defined]
    )
    assert (result.status, result.reason) == ("ok", None)  # type: ignore[attr-defined]
    assert (result.count, result.denominator) == (count, span)  # type: ignore[attr-defined]
    assert result.detail == {  # type: ignore[attr-defined]
        "window_from_yyyymm": first,
        "window_to_yyyymm": last,
        "empty_months_yyyymm": empty,
    }
    # The window is inside the span, so it can only hold as many empty months or fewer.
    assert span <= listed["denominator"] and count <= listed["count"]


def test_empty_months_of_a_column_that_is_not_cleared_come_without_the_span(
    ci_dir: Path, tmp_path: Path
) -> None:
    """Fix round 1, S3. As Inspect runs today: a count and no denominator. Fix round 2, R1:
    the count is of the window too. This test held it to the manifest's count before."""
    listed, result, (count, _, _, _, _) = windowed_gaps(
        tmp_path, ci_dir / "defects_2k.csv", cleared=False
    )
    assert (listed["count"], listed["denominator"]) == (2, 36)
    assert (result.status, result.reason, result.count, result.denominator) == (  # type: ignore[attr-defined]
        "ok",
        "withheld_not_cleared",
        count,
        None,
    )
    assert result.detail == {}  # type: ignore[attr-defined]


@pytest.mark.slow
def test_demo_tape_empty_months_equal_the_window_worked_out_from_the_data(
    demo_dir: Path, tmp_path: Path
) -> None:
    listed, result, (count, span, first, last, empty) = windowed_gaps(
        tmp_path, demo_dir / "nbfc_retail_100k.csv", cleared=True
    )
    print(
        f"MEASURED TIM-003 on the demo tape: manifest, whole span, {listed['count']} of "
        f"{listed['denominator']}. Engine, p05 to p95 window, {result.count} of "  # type: ignore[attr-defined]
        f"{result.denominator}"  # type: ignore[attr-defined]
    )
    assert (result.count, result.denominator) == (count, span)  # type: ignore[attr-defined]
    assert result.detail["empty_months_yyyymm"] == empty  # type: ignore[attr-defined]
    assert (result.detail["window_from_yyyymm"], result.detail["window_to_yyyymm"]) == (  # type: ignore[attr-defined]
        first,
        last,
    )


# --- criterion C: heuristic checks against the planted rows ---


@pytest.mark.parametrize("check_id", ["STR-004", "EXD-002", "EXD-003", "OUT-001"])
def test_heuristic_checks_meet_recall_and_precision_thresholds(
    ci_compared: dict[str, Compared], check_id: str
) -> None:
    assert set(HEURISTIC) == {"STR-004", "EXD-002", "EXD-003", "OUT-001"}
    _, planted, _ = recall_and_precision(ci_compared["defects_2k.csv"], check_id)
    assert planted > 0, "the defect tape plants every heuristic defect"
    assert_floors(ci_compared["defects_2k.csv"], check_id, "defects_2k.csv")


def test_truncation_is_counted_where_a_whole_column_shows_it_and_not_by_chance(
    ci_dir: Path, tmp_path: Path, ci_compared: dict[str, Compared]
) -> None:
    """Fix round 1, S5. The engine's rule stayed, and generator 0.1.1 plants the damage
    the way Excel does it.

    The rule: a zero tail in a cell of 17 or more digits always counts. A 16-digit cell
    that ends in 0 counts only when at least `length_16_min_share` of the column's
    16-digit cells do, because one real 16-digit number in ten ends in 0.
    """
    # The defect tape: every 16-digit account of the column ends in 0. All are counted.
    manifest, run, source = ci_compared["defects_2k.csv"]
    position = next(
        e["positions"] for e in manifest["expected_findings"] if e["check_id"] == "EXD-003"
    )
    planted = manifest_rows(source, manifest, "EXD-003", position)
    result = engine_findings(run)[("EXD-003", tuple(position))].result  # type: ignore[attr-defined]
    assert set(result.rows) == planted and result.count == len(planted) == DEFECT_TAPE_TRUNCATED
    sixteen = result.detail["one_over_cells"]
    assert result.detail == {
        "one_over_cells": sixteen,
        "one_over_zero_tail": sixteen,
        "one_over_counted": True,
    }
    assert sixteen == DEFECT_TAPE_TRUNCATED - 18, "plus 10 of 17 digits and 8 of 18"

    # A clean tape: some 16-digit accounts end in 0 by chance. Neither side counts them.
    manifest, run, source = ci_compared["messy_layout.xlsx"]
    position = next(
        e["positions"] for e in manifest["expected_findings"] if e["check_id"] == "EXD-003"
    )
    result = engine_findings(run)[("EXD-003", tuple(position))].result  # type: ignore[attr-defined]
    chance = result.detail["one_over_zero_tail"]
    assert (result.count, manifest_rows(source, manifest, "EXD-003", position)) == (0, set())
    assert 0 < chance < 0.3 * result.detail["one_over_cells"]
    assert result.detail["one_over_counted"] is False

    # With the share set to 0 in config the chance zeros would be counted as damage.
    # That is the false alarm the share is there to prevent.
    no_floor = config_with(
        tmp_path, {CHECKS_FILE: [("length_16_min_share: 0.30", "length_16_min_share: 0")]}
    )
    _, _, ctx = checked_against_manifest(tmp_path / "plain", source)
    ctx.config = load_config(no_floor)
    assert ctx.frame is not None
    again = run_checks(
        ctx.frame, ctx.columns, ctx.config, ctx.run_inputs, "inspect",
        report=ingest_report(ctx), kinds=cell_kinds(ctx), all_rows=True,
    )  # fmt: skip
    assert engine_findings(again)[("EXD-003", tuple(position))].result.count == chance  # type: ignore[attr-defined]


def test_an_amount_column_whose_role_no_check_lists_gets_no_outlier_finding(
    ci_compared: dict[str, Compared],
) -> None:
    """A difference of scope, not of counts. The generator lists OUT-001 for every amount
    column. The engine runs it for the roles the catalogue lists. This column's true role
    (the previous outstanding amount) is not in the dictionary, so it is not on that list.
    Its header is also hidden, but that is not the cause: a visible header would not have
    given it a listed role either. The coverage block of `findings.json` names the column
    (fix round 1, S2)."""
    manifest, run, _ = ci_compared["defects_2k.csv"]
    coverage = findings_document(run, load_config(REPO_CONFIG))["coverage"]
    by_none = [item["position"] for item in coverage["columns_examined_by_no_role_bound_check"]]
    assert 36 in by_none and 30 not in by_none
    amounts = {item["position"]: item["role_bound_checks"] for item in coverage["columns"]}
    assert (amounts[30], amounts[36]) == (2, 0)
    hidden = manifest["structure"]["unsafe_headers"]
    listed = [
        e
        for e in manifest["expected_findings"]
        if e["check_id"] == "OUT-001" and e["positions"] == hidden
    ]
    assert hidden == [36] and [e["count"] for e in listed] == [0]
    assert ("OUT-001", (36,)) not in engine_findings(run)


# --- the demo tape, 100,000 rows ---


@pytest.mark.slow
def test_demo_tape_findings_match_the_manifest_for_exact_checks(demo_compared: Compared) -> None:
    manifest = demo_compared[0]
    assert exact_differences(demo_compared, MANIFEST_EXACT) == []
    expected = [e for e in manifest["expected_findings"] if e["check_id"] in MANIFEST_EXACT]
    rows = sum(
        len(manifest_rows(demo_compared[2], manifest, e["check_id"], e["positions"]))
        for e in expected
    )
    print(f"MEASURED demo tape: {len(expected)} expected findings equal, {rows} failing rows equal")
    assert len(expected) > 150 and rows > 100000


@pytest.mark.slow
@pytest.mark.parametrize("check_id", ["EXD-002", "EXD-003", "OUT-001"])
def test_demo_tape_heuristic_checks_meet_the_floors(demo_compared: Compared, check_id: str) -> None:
    assert_floors(demo_compared, check_id, "nbfc_retail_100k.csv")


# --- criterion D: spec scenario 3 ---


@pytest.mark.slow
def test_scenario_3_xlsx_reports_1800_cells_under_exd_001_and_changes_nothing(
    demo_dir: Path, tmp_path: Path
) -> None:
    """Given `psb_mis_extract.xlsx` holds 1,800 Aadhaar cells stored as numbers, when
    Inspect runs, the Excel damage check reports 1,800 cells and nothing is repaired."""
    source = demo_dir / "psb_mis_extract.xlsx"
    manifest = read_manifest(source)
    aadhaar = next(c for c in manifest["columns"] if c["role"] == "aadhaar")
    assert aadhaar["stored"]["number"] == 1800
    ctx = ingest_context(tmp_path, source, inputs=manifest_inputs(manifest))
    IngestStep().run(ctx)
    ProfileStep().run(ctx)
    assert ctx.frame is not None
    name = ctx.frame.columns[aadhaar["position"] - 1]
    before = column_fingerprints(ctx.frame)
    stored_before = cell_kinds(ctx).frame.clone()  # type: ignore[union-attr]
    marks = len(lineage_events(ctx))
    CheckStep().run(ctx)

    findings = json.loads(ctx.storage.read_bytes("findings.json"))["findings"]
    damage = next(f for f in findings if f["check_id"] == "EXD-001" and f["column"] == name)
    listed = [e for e in manifest["expected_findings"] if e["check_id"] == "EXD-001"]
    cells = next(e["denominator"] for e in listed if e["positions"] == [aadhaar["position"]])
    assert (damage["status"], damage["count"], damage["denominator"]) == ("ok", 1800, cells)
    assert damage["detail"] == {"numeric_stored": 1800, "text_scientific": 0}
    assert damage["pass_share"] == round(1 - 1800 / cells, 6) and 19000 < cells < 20000
    assert (damage["role"], damage["role_basis"]) == ("aadhaar", "suggested")
    assert len(damage["sample_rows"]) == 20 and damage["sample_rows_truncated"] is True
    planted = manifest_rows(source, manifest, "EXD-001", [aadhaar["position"]])
    assert set(damage["sample_rows"]) <= planted and len(planted) == 1800
    assert "EXD-001" in ctx.columns[name].quality_flags

    # Nothing is repaired: every cell is the text ingest made, and still stored as it was.
    assert column_fingerprints(ctx.frame) == before
    assert cell_kinds(ctx).frame.equals(stored_before)  # type: ignore[union-attr]
    assert len(lineage_events(ctx)) == marks, "a check changes nothing, so it logs no transform"
    others = [
        f for f in findings if f["check_id"] == "EXD-001" and f["column"] != name and f["count"]
    ]
    assert others == [], "no other column of the workbook is counted"
    assert sum(e["count"] for e in listed) == 1800
