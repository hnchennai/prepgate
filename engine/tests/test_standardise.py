# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-2: the safe fixes of the standardise step (spec decision D6), one by one.

Each test runs the real Apply pipeline up to `standardise` on a small made-up tape and
reads the frame and the lineage events. Roles are confirmed where a fix needs one.
"""

from pathlib import Path

import polars as pl
import pytest

from helpers import REPO_CONFIG, config_with, ingest_context, lineage_events
from prepgate_engine.apply.review import ReviewStep
from prepgate_engine.apply.standardise import SAFE_FIXES_FILE, StandardiseStep, load_safe_fixes
from prepgate_engine.config import load_config
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.step import IngestStep
from prepgate_engine.pii.step import DetectPiiStep
from prepgate_engine.pipeline import Pipeline
from prepgate_engine.roles.reviewed import ApplyReview, ReviewedColumns

ROWS = 40


def tape(columns: dict[str, list[str]]) -> bytes:
    names = list(columns)
    lines = [",".join(names)]
    for row in range(ROWS):
        cells = [columns[name][row % len(columns[name])] for name in names]
        lines.append(",".join('"' + cell.replace('"', '""') + '"' for cell in cells))
    return ("\n".join(lines) + "\n").encode("utf-8")


def standardised(
    tmp_path: Path,
    columns: dict[str, list[str]],
    roles: dict[str, str] | None = None,
    config: Path = REPO_CONFIG,
) -> tuple[RunContext, dict[tuple[str, str], dict]]:
    ctx = ingest_context(tmp_path, tape(columns), phase=Phase.APPLY, config_dir=config)
    ctx.apply_review = ApplyReview(
        reviewed=ReviewedColumns(names=frozenset(roles or {}), roles=dict(roles or {})),
        inspect_classes={},
    )
    steps = [IngestStep(Phase.APPLY), DetectPiiStep(phase=Phase.APPLY), StandardiseStep()]

    class Review(ReviewStep):
        """The review step without the comparison with Inspect: there was no Inspect."""

        def run(self, ctx: RunContext) -> RunContext:
            review, ctx.apply_review = ctx.apply_review, None
            assert review is not None
            ctx.apply_review = ApplyReview(
                review.reviewed, {n: m.pii_class for n, m in ctx.columns.items()}
            )
            return super().run(ctx)

    steps.insert(2, Review())
    Pipeline(steps).run(ctx)
    events = {
        (event["column"], event["operation"]): event
        for event in lineage_events(ctx)
        if event["step"] == "standardise"
    }
    return ctx, events


def cells(ctx: RunContext, name: str, count: int) -> list[str | None]:
    assert ctx.frame is not None
    return ctx.frame.get_column(name).head(count).to_list()


BASE = {"loan_id": [f"L-{n:03d}" for n in range(ROWS)]}


def test_trim_removes_white_space_at_the_ends_only(tmp_path: Path) -> None:
    ctx, events = standardised(tmp_path, {**BASE, "product": ["  PL", "HL \t", "Home  Loan", "PL"]})
    assert cells(ctx, "product", 4) == ["PL", "HL", "Home  Loan", "PL"]
    assert events[("product", "std_trim")]["rows_affected"] == 20
    assert ("loan_id", "std_trim") not in events, "no event for a column no cell of which changed"


def test_null_markers_and_blank_cells_become_empty_and_nothing_else_does(tmp_path: Path) -> None:
    ctx, events = standardised(
        tmp_path, {**BASE, "product": ["NA", "na", "-", "NULL", "  ", "", "N", "0", "none", "PL"]}
    )
    assert cells(ctx, "product", 10) == [None] * 6 + ["N", "0", "none", "PL"]
    event = events[("product", "std_null")]
    assert event["rows_affected"] == 20, "an empty cell was empty already and is not counted"
    assert event["parameters"]["markers"] == ["na", "-", "null"]
    assert (event["parameters"]["marker_cells"], event["parameters"]["blank_cells"]) == (16, 4)
    assert ctx.frame is not None and ctx.frame.height == ROWS, "no row dropped"
    assert ctx.frame.get_column("loan_id").null_count() == 0, "no null filled, none made"


DATES = ["25/03/2026", "03/04/2026", "14-Aug-2026", "2026-01-31", "31.12.2025", "05/05/2026"]


def test_day_first_proof_parses_the_column(tmp_path: Path) -> None:
    ctx, events = standardised(
        tmp_path, {**BASE, "disbursal_date": DATES}, {"disbursal_date": "disbursal_date"}
    )
    assert cells(ctx, "disbursal_date", 6) == [
        "2026-03-25",
        "2026-04-03",  # the column proves day first, so this is the third of April
        "2026-08-14",
        "2026-01-31",
        "2025-12-31",
        "2026-05-05",
    ]
    parameters = events[("disbursal_date", "std_date")]["parameters"]
    assert parameters["order"] == "day_first" and parameters["order_basis"] == "column_evidence"
    assert parameters["cells_proving_month_first"] == 0 and parameters["cells_left_untouched"] == 0
    assert ctx.columns["disbursal_date"].fixes == ["std_date"]


def test_ambiguous_date_is_left_untouched(tmp_path: Path) -> None:
    """`03/04/2026` with nothing in the column to prove the order stays as it is. A month
    name beside it is no proof for it. The cell with the month name is still rewritten."""
    ctx, events = standardised(
        tmp_path,
        {**BASE, "disbursal_date": ["03/04/2026", "05/06/2026", "03-Apr-2026", "2026-01-31"]},
        {"disbursal_date": "disbursal_date"},
    )
    assert cells(ctx, "disbursal_date", 4) == [
        "03/04/2026",
        "05/06/2026",
        "2026-04-03",
        "2026-01-31",
    ]
    parameters = events[("disbursal_date", "std_date")]["parameters"]
    assert parameters["order"] == "unproven" and parameters["cells_left_untouched"] == 20


def test_conflicting_proof_leaves_every_numeric_date(tmp_path: Path) -> None:
    ctx, events = standardised(
        tmp_path,
        {**BASE, "disbursal_date": ["25/03/2026", "03/25/2026", "03/04/2026", "04/03/2026"]},
        {"disbursal_date": "disbursal_date"},
    )
    assert cells(ctx, "disbursal_date", 4) == [
        "25/03/2026",
        "03/25/2026",
        "03/04/2026",
        "04/03/2026",
    ]
    event = events[("disbursal_date", "std_date_skipped")]
    assert event["rows_affected"] == 0 and event["parameters"]["order"] == "conflict"


def test_two_digit_years_and_times_are_left(tmp_path: Path) -> None:
    ctx, _ = standardised(
        tmp_path,
        {**BASE, "disbursal_date": ["25/03/26", "2026-03-25T10:30:00", "25/03/2026", "26-Mar-26"]},
        {"disbursal_date": "disbursal_date"},
    )
    assert cells(ctx, "disbursal_date", 4) == [
        "25/03/26",
        "2026-03-25T10:30:00",
        "2026-03-25",
        "26-Mar-26",
    ]


AMOUNTS = [
    "1,25,000",
    "Rs. 90,000",
    "₹ 1,250,000.50",
    "75000.50",
    "12,5000",
    "-1,000",
    "0012",
    "1.5E5",
]


def test_numbers_lose_grouping_commas_and_currency_marks_and_keep_every_digit(
    tmp_path: Path,
) -> None:
    ctx, events = standardised(tmp_path, {**BASE, "sanctioned_amount": AMOUNTS})
    assert cells(ctx, "sanctioned_amount", 8) == [
        "125000",
        "90000",
        "1250000.50",  # digits and decimals as written: no float, so nothing is rounded
        "75000.50",
        "12,5000",  # not a valid grouping: left alone
        "-1000",
        "0012",  # a leading zero is never removed
        "1.5E5",
    ]
    event = events[("sanctioned_amount", "std_number")]
    assert event["rows_affected"] == 20 and event["parameters"]["cells_with_currency_mark"] == 10
    # Changed in slice 3a-2 fix round 1 (S5): the unit is set only when at least the
    # configured share (0.5) of the column's numbers carries a mark. Here 10 of 25 do.
    assert event["parameters"]["number_cells"] == 25 and event["parameters"]["unit"] is None
    assert ctx.columns["sanctioned_amount"].unit is None


def test_identifier_and_pii_columns_are_never_number_or_date_parsed(tmp_path: Path) -> None:
    """Never repair or reformat an ID: a PAN, an account, a loan number, a mobile."""
    accounts = [f"{9000000000 + 7919 * n:,}" for n in range(ROWS)]
    ctx, events = standardised(
        tmp_path,
        {
            "loan_id": [f"{100000 + n:,}" for n in range(ROWS)],
            "bank_account_no": accounts,
            "mobile": [f"9,00,00,{10000 + n:05d}"[:14] for n in range(ROWS)],
            "sanctioned_amount": ["1,25,000"],
        },
        {"loan_id": "loan_id"},
    )
    assert cells(ctx, "loan_id", 2) == ["100,000", "100,001"], "a role that expects an id"
    assert cells(ctx, "bank_account_no", 1) == [accounts[0]]
    assert cells(ctx, "sanctioned_amount", 1) == ["125000"]
    fixed = {column for column, operation in events if operation in ("std_number", "std_date")}
    assert fixed == {"sanctioned_amount"}


def test_codes_are_tidied_only_for_a_confirmed_code_role(tmp_path: Path) -> None:
    """No role of today's dictionary expects a code and is not a PII class, so this test
    gives the branch role that type in a copy of the config."""
    config = config_with(tmp_path, {})
    path = config / "dictionary" / "loan_tape.yaml"
    text = path.read_text(encoding="utf-8")
    start = text.index("  - id: branch\n")
    end = text.index("expected_type:", start)
    line_end = text.index("\n", end)
    path.write_text(text[:end] + "expected_type: code" + text[line_end:], encoding="utf-8")
    columns = {**BASE, "branch": ["chn  01", "Mum 02", "DEL03", "blr\t04"], "product": ["pl", "hl"]}
    ctx, events = standardised(tmp_path / "a", columns, {"branch": "branch"}, config)
    assert cells(ctx, "branch", 4) == ["CHN 01", "MUM 02", "DEL03", "BLR 04"]
    assert events[("branch", "std_code")]["rows_affected"] == 30
    assert cells(ctx, "product", 2) == ["pl", "hl"], "a category is not a code: no recoding"
    # Not confirmed: the same column is left alone.
    other, events = standardised(tmp_path / "b", columns, None, config)
    assert cells(other, "branch", 2) == ["chn  01", "Mum 02"]
    assert not [key for key in events if key[1] == "std_code"]


def test_a_fix_that_is_switched_off_does_nothing(tmp_path: Path) -> None:
    config = config_with(
        tmp_path,
        {SAFE_FIXES_FILE: [("trim: true", "trim: false"), ("numbers: true", "numbers: false")]},
    )
    ctx, events = standardised(
        tmp_path / "a", {**BASE, "sanctioned_amount": [" 1,25,000", "NA"]}, None, config
    )
    assert cells(ctx, "sanctioned_amount", 2) == [" 1,25,000", None]
    assert {operation for _, operation in events} == {"std_null", "std_summary"}
    assert events[(None, "std_summary")]["parameters"]["fixes_enabled"] == [
        "nulls",
        "dates",
        "codes",
    ]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("  trim: true\n", ""),
        ("trim: true", "trim: yes please"),
        ("currency_unit: INR", "currency_unit: rupees"),
        ("  codes: true", "  codes: true\n  fill_missing: true"),
    ],
)
def test_a_safe_fixes_file_with_a_missing_or_unknown_switch_is_refused(
    tmp_path: Path, old: str, new: str
) -> None:
    config = load_config(config_with(tmp_path, {SAFE_FIXES_FILE: [(old, new)]}))
    with pytest.raises(EngineError) as caught:
        load_safe_fixes(config)
    assert caught.value.code is ErrorCode.CONFIG_VALUE_INVALID


def test_standardise_changes_nothing_it_has_no_event_for(tmp_path: Path) -> None:
    ctx, events = standardised(
        tmp_path, {**BASE, "product": [" PL"], "sanctioned_amount": ["1,000"], "tenure": ["12"]}
    )
    assert ctx.frame is not None and ctx.frame.dtypes == [pl.String] * 4
    named = {column for column, _ in events if column is not None}
    assert named == {"product", "sanctioned_amount"}
    assert cells(ctx, "tenure", 1) == ["12"] and cells(ctx, "loan_id", 1) == ["L-000"]
