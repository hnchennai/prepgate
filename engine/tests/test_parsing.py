# SPDX-License-Identifier: Apache-2.0
"""Parsing builders: Polars expressions that give a parsed value and a success mask.

Spec section 5 (validity) and acceptance criterion H of slice 2a-i. Test names hold no
cell value. The values below are made up for these tests.
"""

import ast
from datetime import date
from pathlib import Path

import polars as pl
import pytest

from helpers import REPO_CONFIG
from prepgate_engine.config import load_config
from prepgate_engine.parsing import (
    date_evidence,
    date_parts,
    is_missing,
    is_null_marker,
    parse_boolean,
    parse_date,
    parse_number,
)
from prepgate_engine.settings import ParsingSettings, load_parsing_settings

SRC = Path(__file__).parents[1] / "src" / "prepgate_engine"
AS_OF = date(2026, 10, 31)


@pytest.fixture(scope="module")
def settings() -> ParsingSettings:
    return load_parsing_settings(load_config(REPO_CONFIG))


def dates(
    cells: list[str | None], settings: ParsingSettings, *, never_future: bool = False
) -> pl.DataFrame:
    frame = pl.DataFrame({"d": pl.Series(cells, dtype=pl.String)})
    proven = date_evidence(frame, "d", settings, AS_OF).order_proven
    parsed = parse_date(
        pl.col("d"), settings, AS_OF, order_proven=proven, never_future=never_future
    )
    return frame.select(
        value=parsed.value,
        ok=parsed.ok,
        ambiguous=parsed.ambiguous,
        two_digit_year=parsed.two_digit_year,
        label=parsed.format_index,
    )


# --- dates ---


def test_the_four_common_indian_formats_parse_to_the_same_day(settings: ParsingSettings) -> None:
    out = dates(["27-11-2026", "27/11/26", "2026-11-27", "27-Nov-2026", "27-NOV-2026"], settings)
    assert out["value"].to_list() == [date(2026, 11, 27)] * 5
    assert out["ok"].to_list() == [True] * 5
    assert out["ambiguous"].to_list() == [False] * 5
    assert out["two_digit_year"].to_list() == [False, True, False, False, False]
    labels = [settings.date_formats[i].label for i in out["label"].to_list()]
    assert labels == ["dmy_dash", "dmy_slash_yy", "iso", "dmy_mon", "dmy_mon"]


def test_a_numeric_date_with_no_proof_of_order_is_recorded_ambiguous_and_not_parsed(
    settings: ParsingSettings,
) -> None:
    out = dates(["03/04/2026", "05/06/2026", None], settings)
    assert out["value"].to_list() == [None, None, None]
    assert out["ambiguous"].to_list() == [True, True, False]
    assert out["ok"].to_list() == [False, False, False]


def test_a_day_above_twelve_in_the_column_proves_day_first(settings: ParsingSettings) -> None:
    out = dates(["03/04/2026", "27/11/2026"], settings)
    assert out["value"].to_list() == [date(2026, 4, 3), date(2026, 11, 27)]
    assert out["ambiguous"].to_list() == [False, False]


def test_proof_both_ways_leaves_the_doubtful_cells_unparsed(settings: ParsingSettings) -> None:
    out = dates(["03/04/2026", "27/11/2026", "11/27/2026"], settings)
    assert out["value"].to_list() == [None, date(2026, 11, 27), None]
    assert out["ambiguous"].to_list() == [True, False, False]
    assert out["ok"].to_list() == [False, True, False]


def test_same_day_and_month_is_not_in_doubt(settings: ParsingSettings) -> None:
    out = dates(["05/05/2026"], settings)
    assert out["value"].to_list() == [date(2026, 5, 5)]
    assert out["ambiguous"].to_list() == [False]


def test_date_gate_stops_two_digit_year_being_read_as_year_26(settings: ParsingSettings) -> None:
    """Polars reads a two-digit year with %Y as the year 26. The gates stop that."""
    trap = pl.DataFrame({"d": ["27/11/26"]}).select(
        pl.col("d").str.to_date("%d/%m/%Y", strict=False)
    )
    assert trap["d"].to_list() == [date(26, 11, 27)], "the trap this test guards against"
    out = dates(["27/11/26", "27-11-26"], settings)
    assert out["value"].to_list() == [date(2026, 11, 27)] * 2
    assert out["two_digit_year"].to_list() == [True, True]


def test_two_digit_years_use_a_window_around_the_as_of_date(settings: ParsingSettings) -> None:
    """60 years back, 39 forward. The library's own rule would put 66 in 2066."""
    out = dates(["27/11/66", "27/11/65", "27-Nov-99", "27/11/00"], settings)
    assert [value.year for value in out["value"].to_list()] == [1966, 2065, 1999, 2000]
    born = dates(["27/11/65", "27/11/30"], settings, never_future=True)
    assert [value.year for value in born["value"].to_list()] == [1965, 1930]


def test_never_future_moves_two_digit_years_only(settings: ParsingSettings) -> None:
    """Fix round 1 of slice 2a-ii, S7. A four-digit year is what the file says, so a
    future one stays where it is, and the check for future dates can count it."""
    born = dates(
        ["27/11/65", "27/11/2065", "27-Nov-2030", "2031-01-15"], settings, never_future=True
    )
    assert [value.year for value in born["value"].to_list()] == [1965, 2065, 2030, 2031]
    assert born["ok"].to_list() == [True] * 4


def test_days_that_do_not_exist_and_month_first_dates_do_not_parse(
    settings: ParsingSettings,
) -> None:
    out = dates(["31-02-2026", "11/27/2026", "2026-13-01", "27 Nov 2026", "tomorrow"], settings)
    assert out["value"].to_list() == [None] * 5
    assert out["ok"].to_list() == [False] * 5
    assert out["ambiguous"].to_list() == [False] * 5


def test_date_evidence_counts_formats_two_digit_years_and_doubt(settings: ParsingSettings) -> None:
    frame = pl.DataFrame({"d": ["03/04/2026", "27/11/26", "11/27/2026", " 2026-11-27 ", "x"]})
    evidence = date_evidence(frame, "d", settings, AS_OF)
    assert evidence.fits == 3
    assert evidence.format_counts == {"dmy_slash": 1, "dmy_slash_yy": 1, "iso": 1}
    assert (evidence.two_digit_year, evidence.month_first, evidence.order_open) == (1, 1, 1)
    assert evidence.day_first_proven and not evidence.order_proven
    assert evidence.ambiguous == 1


def test_excel_date_time_text_parses_to_its_day(settings: ParsingSettings) -> None:
    out = dates(["2026-10-31T09:30:00"], settings)
    assert out["value"].to_list() == [date(2026, 10, 31)]
    parts = pl.DataFrame({"d": ["2026-10-31T09:30:00"]}).select(
        fits=date_parts(pl.col("d"), settings, AS_OF).fits
    )
    assert parts["fits"].to_list() == [True]


# --- numbers ---


def numbers(cells: list[str | None], settings: ParsingSettings) -> pl.DataFrame:
    frame = pl.DataFrame({"n": pl.Series(cells, dtype=pl.String)})
    parsed = parse_number(pl.col("n"), settings)
    return frame.select(value=parsed.value, ok=parsed.ok)


def test_grouped_amounts_parse_and_loose_commas_do_not(settings: ParsingSettings) -> None:
    good = numbers(
        ["1,00,000", "100,000", "12,34,567.50", "Rs. 1,25,000", "INR 5000", " 250000 ", "-12.5"],
        settings,
    )
    assert good["value"].to_list() == [
        100000.0,
        100000.0,
        1234567.5,
        125000.0,
        5000.0,
        250000.0,
        -12.5,
    ]
    assert good["ok"].to_list() == [True] * 7
    bad = numbers(["1,2,3", "1,00", "10,00,00", ",100", "1,000,00", "12..5", "abc", None], settings)
    assert bad["value"].to_list() == [None] * 8
    assert bad["ok"].to_list() == [False] * 8


def test_leading_zeros_and_scientific_text_are_not_numbers(settings: ParsingSettings) -> None:
    out = numbers(["007", "0012.5", "4.12346E+11", "1e5", "0", "0.5"], settings)
    assert out["ok"].to_list() == [False, False, False, False, True, True]


# --- nulls and booleans ---


def test_missing_is_empty_blank_or_a_marker_in_any_case(settings: ParsingSettings) -> None:
    frame = pl.DataFrame({"v": [None, "", "   ", "NA", " na ", "-", "NULL", "N/A", "0", "x"]})
    out = frame.select(
        missing=is_missing(pl.col("v"), settings), marker=is_null_marker(pl.col("v"), settings)
    )
    assert out["missing"].to_list() == [True] * 7 + [False] * 3
    assert out["marker"].to_list() == [False, False, False, True, True, True, True] + [False] * 3


def test_boolean_words_parse_in_any_case(settings: ParsingSettings) -> None:
    frame = pl.DataFrame({"v": ["Y", "n", "Yes", "NO", "TRUE", "false", "1", "0", "maybe", None]})
    parsed = parse_boolean(pl.col("v"), settings)
    out = frame.select(value=parsed.value, ok=parsed.ok)
    assert out["value"].to_list() == [
        True,
        False,
        True,
        False,
        True,
        False,
        True,
        False,
        None,
        None,
    ]
    assert out["ok"].to_list() == [True] * 8 + [False, False]


# --- guard rails on the source ---

PARSE_CALLS = {"cast", "to_date", "to_datetime", "to_time", "strptime", "to_decimal", "to_integer"}
PER_CELL_CALLS = {"map_elements", "map_batches", "map_rows", "apply", "iter_rows", "rows"}


def strict_problems(source: str) -> list[int]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in PARSE_CALLS:
            continue
        lenient = any(
            keyword.arg == "strict"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value is False
            for keyword in node.keywords
        )
        if not lenient:
            found.append(node.lineno)
    return found


def test_the_strict_scan_flags_a_strict_cast_and_passes_a_lenient_one() -> None:
    assert strict_problems("x.cast(pl.Int64)") == [1]
    assert strict_problems("x.str.to_date('%Y', strict=True)") == [1]
    assert strict_problems("x.cast(pl.Int64, strict=False)") == []


def test_engine_source_never_parses_strictly() -> None:
    """A strict cast raises with the failing cell in its message. Nothing in the engine may."""
    files = sorted(SRC.rglob("*.py"))
    assert len(files) >= 15
    problems = {
        str(path.relative_to(SRC)): lines
        for path in files
        if (lines := strict_problems(path.read_text(encoding="utf-8")))
    }
    assert problems == {}


def per_cell_problems(folder: str) -> list[tuple[str, int]]:
    files = sorted((SRC / folder).rglob("*.py"))
    assert files, folder
    return [
        (path.name, node.lineno)
        for path in files
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in PER_CELL_CALLS
    ]


def test_no_python_per_cell_calls_in_parsing() -> None:
    assert per_cell_problems("parsing") == []
