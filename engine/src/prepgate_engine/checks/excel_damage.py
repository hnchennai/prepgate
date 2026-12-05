# SPDX-License-Identifier: Apache-2.0
"""Excel damage: what a spreadsheet did to identifiers and amounts. Nothing is repaired.

The checks count. They never guess the lost digits back, and they never rewrite a cell.
Three of them are heuristics, because the damage cannot be proven from one cell:
- EXD-002 needs a column where nearly every cell has one length.
- EXD-003 counts a 16-digit cell only when enough of the column's 16-digit cells end in
  zero. One in ten does by chance.
"""

from collections.abc import Mapping

import polars as pl

from prepgate_engine.checks.engine import (
    REASON_NO_USUAL_LENGTH,
    Probe,
    Result,
    Tally,
    not_evaluable,
)
from prepgate_engine.checks.registry import check
from prepgate_engine.checks.view import ColumnRef, View
from prepgate_engine.ingest.xlsx_reader import KIND_NUMBER
from prepgate_engine.settings import ParamValue

type Columns = tuple[ColumnRef, ...]
type Params = Mapping[str, ParamValue]

_ALL_DIGITS = r"^\d+$"


def _stored_as_number(view: View, index: int) -> pl.Expr:
    kind = view.stored_kind(index)
    return (kind == KIND_NUMBER).fill_null(False) if kind is not None else pl.lit(False)


@check("EXD-001", params={"scientific_pattern": "pattern", "xlsx_numeric_min_digits": "count"})
def scientific_ids(view: View, columns: Columns, params: Params) -> Probe:
    """Text such as 4.12346E+11 (digits lost), and in XLSX a long id stored as a number
    (digits intact, shown by Excel in scientific notation)."""
    index = columns[0].index
    value = view.value(index)
    as_text = value.str.contains(str(params["scientific_pattern"])).fill_null(False)
    as_number = (
        _stored_as_number(view, index)
        & value.str.contains(_ALL_DIGITS).fill_null(False)
        & (value.str.len_chars() >= params["xlsx_numeric_min_digits"]).fill_null(False)
    )

    def finish(tally: Tally, result: Result) -> Result:
        result.detail["text_scientific"] = int(tally.scalars["text"] or 0)
        result.detail["numeric_stored"] = int(tally.scalars["number"] or 0)
        return result

    return Probe(
        fail=as_text | as_number,
        examined=value.is_not_null(),
        scalars={"text": as_text.sum(), "number": (as_number & ~as_text).sum()},
        finish=finish,
    )


@check("EXD-002", params={"modal_share_min": "share", "max_missing_digits": "count"})
def lost_leading_zeros(view: View, columns: Columns, params: Params) -> Probe:
    index = columns[0].index
    value = view.value(index)
    length = value.str.len_chars()
    usual = length.drop_nulls().mode().max()
    shorter = (length < usual).fill_null(False)
    short_text = (
        value.str.contains(_ALL_DIGITS).fill_null(False)
        & shorter
        & (length >= usual - params["max_missing_digits"]).fill_null(False)
    )
    short_number = _stored_as_number(view, index) & shorter
    share_min = float(params["modal_share_min"])

    def finish(tally: Tally, result: Result) -> Result:
        at_usual = int(tally.scalars["at_usual"] or 0)
        if tally.denominator and at_usual < share_min * tally.denominator:
            # No one length covers the column, so a short cell proves nothing.
            return not_evaluable(REASON_NO_USUAL_LENGTH)
        result.detail["numeric_stored"] = int(tally.scalars["number"] or 0)
        return result

    return Probe(
        fail=short_text | short_number,
        examined=value.is_not_null(),
        scalars={"at_usual": (length == usual).sum(), "number": short_number.sum()},
        finish=finish,
    )


@check("EXD-003", params={"significant_digits": "count", "length_16_min_share": "share"})
def truncated_digits(view: View, columns: Columns, params: Params) -> Probe:
    kept = int(params["significant_digits"])
    value = view.value(columns[0].index)
    long_digits = value.str.contains(rf"^\d{{{kept + 1},}}$").fill_null(False)
    zero_tail = long_digits & value.str.contains(rf"^\d{{{kept}}}0+$").fill_null(False)
    one_over = long_digits & (value.str.len_chars() == kept + 1).fill_null(False)
    # One digit over the limit: the last digit is 0 by chance one time in ten. Such a
    # cell counts only when enough of the column's cells of that length end in zero.
    enough = ((zero_tail & one_over).sum() >= params["length_16_min_share"] * one_over.sum()) & (
        one_over.sum() > 0
    )

    def finish(tally: Tally, result: Result) -> Result:
        result.detail["one_over_cells"] = int(tally.scalars["one_over"] or 0)
        result.detail["one_over_zero_tail"] = int(tally.scalars["one_over_zero"] or 0)
        result.detail["one_over_counted"] = bool(tally.scalars["enough"])
        return result

    return Probe(
        fail=zero_tail & (~one_over | enough),
        examined=long_digits,
        scalars={
            "one_over": one_over.sum(),
            "one_over_zero": (zero_tail & one_over).sum(),
            "enough": enough,
        },
        finish=finish,
    )


@check("EXD-004")
def grouped_amounts(view: View, columns: Columns, params: Params) -> Probe:
    """A number the engine reads, written with grouping commas. It is text, not a number."""
    index = columns[0].index
    value = view.value(index)
    grouped = view.number(index).is_not_null() & value.str.contains(",", literal=True)
    return Probe(fail=grouped, examined=value.is_not_null())
