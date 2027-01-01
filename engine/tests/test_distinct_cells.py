# SPDX-License-Identifier: Apache-2.0
"""Inspect reads each different cell of a column once (speed slice, 1 Jan 2027).

A cell that repeats gives the same answer every time, so the pattern scans and the date
reading run on the different cells of a column, and each count is the sum of the rows
that hold them. Two things are held here: the work is done once per different cell, and
the answers are the ones a row-by-row reading gives. Every value is made up.
"""

import random
from datetime import date

import polars as pl
import pytest

from helpers import REPO_CONFIG
from prepgate_engine.config import load_config
from prepgate_engine.parsing import date_evidence, date_evidences
from prepgate_engine.pii.column_classifier import Features, collect_features
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.pii.step import scan_column
from prepgate_engine.pii.text_scanner import NativeScanner, Span
from prepgate_engine.profile.infer import ColumnStats, collect_stats, infer
from prepgate_engine.settings import load_parsing_settings

CONFIG = load_config(REPO_CONFIG)
RECOGNISERS = load_recognisers(CONFIG)
PARSING = load_parsing_settings(CONFIG)
AS_OF = date(2026, 10, 31)
COPIES = 7

TEXTS: list[str | None] = [
    None,
    "",
    "   ",
    "NA",
    "paid on time",
    "call 9876543210 today",
    "call  9876543210 today",
    "mail asha@example.com or 9876543210",
    "98765.43210 is the number",
    "ring \uff19\uff18\uff17\uff16\uff15\uff14\uff13\uff12\uff11\uff10",
    "pan ABCPK1234F on file",
    "PAN abcpk1234f",
    "x@" * (RECOGNISERS.max_at_signs + 1),
    "a" * (RECOGNISERS.max_cell_chars + 1),
    "9876543210",
    " 9876543210 ",
    "+91 98765 43210",
    "234567890124",
    "600042",
    "Male",
    "male",
    "12 Gandhi Street 600042",
]
DATES: list[str | None] = [
    None,
    "",
    "NA",
    "2026-03-31",
    "31/03/2026",
    "03/04/2026",
    "03/31/2026",
    "31-03-26",
    "31-Mar-2026",
    "05/05/2026",
    "31/02/2026",
    "not a date",
    "12/08/1961",
]


def shuffled(cells: list[str | None], copies: int = COPIES) -> list[str | None]:
    """Each cell a different number of times, in no order: `copies` times its place."""
    many = [cell for place, cell in enumerate(cells, start=1) for _ in range(place * copies)]
    random.Random(7).shuffle(many)
    return many


def column(cells: list[str | None], name: str = "c") -> pl.DataFrame:
    return pl.DataFrame({name: pl.Series(cells, dtype=pl.String)})


class CountingScanner(NativeScanner):
    def __init__(self) -> None:
        super().__init__(RECOGNISERS)
        self.calls = 0

    def scan(self, text: str) -> list[Span]:
        self.calls += 1
        return super().scan(text)


def test_a_cell_that_repeats_is_scanned_once() -> None:
    frame = column(["call 9876543210 today", TEXTS[9], "paid"] * 2000)
    scanner = CountingScanner()
    made = scan_column(frame, "c", RECOGNISERS, scanner)
    assert len(made.spans) == 2000 and len(made.odd) == 2000
    # The first cell is read as written. The second, in full-width digits, is read as
    # written and as its scan copy. Row by row that is 6,000 calls.
    assert scanner.calls == 3


def test_the_scan_of_a_column_is_the_scan_of_each_row() -> None:
    cells = shuffled(TEXTS, copies=1)
    made = scan_column(column(cells), "c", RECOGNISERS, NativeScanner(RECOGNISERS))
    spans, odd, too_long = {}, [], 0
    for row, cell in enumerate(cells):
        one = scan_column(column([cell]), "c", RECOGNISERS, NativeScanner(RECOGNISERS))
        too_long += one.too_long
        if one.spans:
            spans[row] = one.spans[0]
        if one.odd:
            odd.append(row)
    assert made.spans == spans and made.odd == odd and made.too_long == too_long
    assert list(made.spans) == sorted(made.spans), "rows come back in order"
    assert spans and odd and too_long, "the cells above give all three answers"


def test_cells_that_differ_only_in_case_or_spaces_are_different_cells() -> None:
    """Fixed answers, not a comparison of the code with itself."""
    cells = ["pan abcpk1234f", "PAN ABCPK1234F on file", "x", " PAN ABCPK1234F on file", "paid"]
    made = scan_column(column(cells * 2), "c", RECOGNISERS, NativeScanner(RECOGNISERS))
    found = {
        row: [(s.start, s.end, s.pii_class) for s in spans] for row, spans in made.spans.items()
    }
    lower, upper, moved = [(4, 14, "pan")], [(4, 14, "pan")], [(5, 15, "pan")]
    assert found == {0: lower, 1: upper, 3: moved, 5: lower, 6: upper, 8: moved}
    assert (made.odd, made.too_long) == ([], 0)


def test_a_cell_over_the_cap_is_counted_and_never_read() -> None:
    """Counted as too long, and not as an odd spelling too: it would count twice."""
    long = "9876543210 " * (RECOGNISERS.max_cell_chars // 11 + 1)
    scanner = CountingScanner()
    made = scan_column(column([long, "paid", long]), "c", RECOGNISERS, scanner)
    assert (made.spans, made.odd, made.too_long, scanner.calls) == ({}, [], 2, 0)


def test_a_mobile_only_its_scan_copy_shows_makes_a_candidate() -> None:
    """Full-width digits: no pattern reads the cell as written. With no candidate the
    column would not be scanned at all."""
    hidden = str(TEXTS[9])
    _, made = features_of([hidden] * 50 + ["paid on time"] * 30)
    assert made.in_text["mobile"] == 0 and made.candidates == 50


def test_rows_that_repeat_do_not_share_one_list_of_spans() -> None:
    made = scan_column(
        column(["call 9876543210 today"] * 2), "c", RECOGNISERS, NativeScanner(RECOGNISERS)
    )
    made.spans[0].clear()
    assert made.spans[1], "a change to one row must not reach another"


@pytest.mark.parametrize("name", ["cell", "rows", "copy", "~n", "a b"])
def test_a_column_may_have_any_name(name: str) -> None:
    frame = pl.DataFrame({"other": ["x"] * 6, name: ["call 9876543210 today", "31/03/2026"] * 3})
    made = scan_column(frame, name, RECOGNISERS, NativeScanner(RECOGNISERS))
    assert list(made.spans) == [0, 2, 4]
    assert date_evidence(frame, name, PARSING, AS_OF).fits == 3


def features_of(cells: list[str | None]) -> tuple[ColumnStats, Features]:
    frame = column(cells)
    stats = collect_stats(frame, PARSING, AS_OF)
    inferred = [infer(item, PARSING) for item in stats]
    made = collect_features(frame, PARSING, RECOGNISERS, None, inferred, AS_OF)
    return stats[0], made[0]


def added(parts: list[Features]) -> Features:
    def total(key: str) -> dict[str, int]:
        return {c: sum(getattr(part, key)[c] for part in parts) for c in getattr(parts[0], key)}

    plain = [
        key
        for key, value in vars(parts[0]).items()
        if isinstance(value, int) and key not in ("name_shape", "old_dates", "dated")
    ]
    return Features(
        shape=total("shape"),
        damaged=total("damaged"),
        in_text=total("in_text"),
        **{key: sum(getattr(part, key) for part in parts) for key in plain},
    )


def test_the_features_of_a_column_are_the_sum_of_its_rows() -> None:
    cells = shuffled(TEXTS, copies=1)
    _, made = features_of(cells)
    rows = {cell: features_of([cell])[1] for cell in TEXTS}
    summed = added([rows[cell] for cell in cells])
    for key in ("non_null", "shape", "damaged", "in_text", "candidates", "tokens"):
        assert getattr(made, key) == getattr(summed, key), key
    for key in ("digit_cells", "keyword_or_pin", "pin_cells", "gender_cells"):
        assert getattr(made, key) == getattr(summed, key) > 0, key


def test_the_second_counts_are_the_rows_too() -> None:
    """Leading digits, the checksum and the name shape are asked of some columns only."""
    mobiles = ["9876543210"] * 5 + ["8876543210"] * 3 + ["7876543210"] * 2 + ["6876543210"]
    _, made = features_of(list(mobiles))
    assert made.leading == (1, 2, 3, 5)
    _, made = features_of(["Asha Rao"] * 40 + ["Vikram Iyer"] * 25 + ["x1"] * 5)
    assert made.name_shape == 65
    sound = [f"{body}{digit}" for body in ("23456789012", "34567890123") for digit in range(10)]
    _, made = features_of(sound * 4)
    assert made.shape["aadhaar"] == 80 and made.valid["aadhaar"] == 8


def test_the_old_dates_of_a_column_are_counted_by_row() -> None:
    _, made = features_of(["12/08/1961"] * 30 + ["31/03/2026"] * 12)
    assert (made.old_dates, made.dated) == (30, 42)


def test_the_date_evidence_of_a_column_is_the_sum_of_its_rows() -> None:
    cells = shuffled(DATES)
    made = date_evidence(column(cells), "c", PARSING, AS_OF)
    rows = {cell: date_evidence(column([cell]), "c", PARSING, AS_OF) for cell in DATES}
    for key in ("fits", "two_digit_year", "day_proof", "month_first", "order_open"):
        assert getattr(made, key) == sum(getattr(rows[cell], key) for cell in cells) > 0, key
    labels = {label for item in rows.values() for label in item.format_counts}
    assert made.format_counts == {
        label: sum(rows[cell].format_counts.get(label, 0) for cell in cells) for label in labels
    }
    # The profile reads the same evidence, when most of the column is dates.
    only = [cell for cell in cells if cell and cell[0].isdigit()]
    stats, _ = features_of(only)
    assert stats.dates == date_evidence(column(only), "c", PARSING, AS_OF)


def test_many_date_columns_each_get_their_own_evidence() -> None:
    """More columns than one batch holds, each with its own number of dates."""
    days = [f"{n:02d}" for n in range(20)]
    frame = pl.DataFrame({day: ["31/03/2026"] * n + ["x"] * (20 - n) for n, day in enumerate(days)})
    found = date_evidences(frame, days, PARSING, AS_OF)
    assert [item.fits for item in found] == list(range(20))


def test_an_empty_column_has_no_evidence_and_no_hits() -> None:
    frame = column([])
    assert date_evidence(frame, "c", PARSING, AS_OF).fits == 0
    made = scan_column(frame, "c", RECOGNISERS, NativeScanner(RECOGNISERS))
    assert (made.spans, made.odd, made.too_long) == ({}, [], 0)
