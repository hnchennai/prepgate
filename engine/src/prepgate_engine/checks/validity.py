# SPDX-License-Identifier: Apache-2.0
"""Validity checks: type conformance, parsing, domain ranges, the outcome's classes.

Denominators: a validity check counts over non-missing cells, so a missing cell is not
punished twice. A domain check counts over cells that parsed. A cell that does not parse
belongs to VAL-002 or VAL-003.
"""

from collections.abc import Mapping

import polars as pl

from prepgate_engine.checks.engine import (
    REASON_AS_OF_MISSING,
    REASON_TYPE_NOT_SETTLED,
    Probe,
    Result,
    Tally,
    not_evaluable,
    not_run,
)
from prepgate_engine.checks.registry import check
from prepgate_engine.checks.view import NUMBER_KINDS, ColumnRef, View
from prepgate_engine.parsing import boolean_mask
from prepgate_engine.profile.infer import DIGIT_ID_PATTERN, TOKEN_ID_PATTERN
from prepgate_engine.settings import ParamValue

type Columns = tuple[ColumnRef, ...]
type Params = Mapping[str, ParamValue]

# Types with no test a single cell could fail. Every cell of such a column fits.
_NO_CELL_TEST = ("category", "text", "free_text")


@check("VAL-001")
def type_conformance(view: View, columns: Columns, params: Params) -> Probe:
    column = columns[0]
    index = column.index
    value = view.value(index)
    present = value.is_not_null()
    kind = column.kind
    if kind == "boolean":
        fits = boolean_mask(view.text(index), view.parsing)
    elif kind == "date":
        if view.as_of is None:
            return Probe(result=not_run(REASON_AS_OF_MISSING))
        fits = view.dates(column).value.is_not_null()
    elif kind in NUMBER_KINDS:
        fits = view.number(index).is_not_null()
    elif kind == "id":
        fits = (
            value.str.contains(TOKEN_ID_PATTERN) & value.str.contains(r"\d")
        ) | value.str.contains(DIGIT_ID_PATTERN)
    elif kind == "code":
        fits = value.str.contains(rf"^\S{{1,{view.parsing.code_max_chars}}}$")
    elif kind in _NO_CELL_TEST:
        fits = pl.lit(True)
    elif kind == "empty":
        fits = pl.lit(True)  # no cell to examine: the runner reports that
    else:
        # A mixed column has no one type to hold its cells against.
        return Probe(result=not_evaluable(REASON_TYPE_NOT_SETTLED))
    return Probe(fail=~fits.fill_null(False), examined=present)


@check("VAL-002", dates=True)
def date_parsing(view: View, columns: Columns, params: Params) -> Probe:
    present = view.value(columns[0].index).is_not_null()
    return Probe(fail=view.dates(columns[0]).value.is_null(), examined=present)


@check("VAL-003")
def number_parsing(view: View, columns: Columns, params: Params) -> Probe:
    index = columns[0].index
    return Probe(fail=view.number(index).is_null(), examined=view.value(index).is_not_null())


@check("VAL-004", dates=True)
def mixed_date_formats(view: View, columns: Columns, params: Params) -> Probe:
    dates = view.dates(columns[0])
    usual = dates.format_index.drop_nulls().mode().min()
    return Probe(fail=dates.format_index != usual, examined=dates.value.is_not_null())


@check("VAL-005", dates=True)
def ambiguous_dates(view: View, columns: Columns, params: Params) -> Probe:
    """Two-digit years, and numeric dates in a column whose day and month order is in doubt."""
    dates = view.dates(columns[0])
    two_digit = dates.format_index.is_in(view.format_indexes(two_digit_year=True))
    numeric = dates.format_index.is_in(view.format_indexes(numeric=True))
    in_doubt = (dates.month_first.sum() > 0) | (dates.day_proof.sum() == 0)
    return Probe(
        fail=two_digit.fill_null(False) | (numeric.fill_null(False) & in_doubt),
        examined=dates.value.is_not_null(),
    )


@check("VAL-010", params={"min": "number", "max": "number", "fraction_max": "number"})
def interest_rate_in_range(view: View, columns: Columns, params: Params) -> Probe:
    rate = view.number(columns[0].index)

    def finish(tally: Tally, result: Result) -> Result:
        # One yes or no, by the owner's decision (spec row A13). The rates themselves stay out.
        result.detail["possible_fraction"] = bool(tally.scalars["fraction"]) and bool(
            tally.denominator
        )
        return result

    return Probe(
        fail=(rate < params["min"]) | (rate > params["max"]),
        examined=rate.is_not_null(),
        scalars={"fraction": (rate.max() <= params["fraction_max"]).fill_null(False)},
        finish=finish,
    )


@check("VAL-011", params={"min_exclusive": "number"})
def tenure_above_zero(view: View, columns: Columns, params: Params) -> Probe:
    tenure = view.number(columns[0].index)
    return Probe(fail=tenure <= params["min_exclusive"], examined=tenure.is_not_null())


def _not_below(view: View, columns: Columns, params: Params) -> Probe:
    value = view.number(columns[0].index)
    return Probe(fail=value < params["min"], examined=value.is_not_null())


@check("VAL-012", params={"min": "number"})
def dpd_not_negative(view: View, columns: Columns, params: Params) -> Probe:
    return _not_below(view, columns, params)


@check("VAL-013", params={"min": "number"})
def outstanding_not_negative(view: View, columns: Columns, params: Params) -> Probe:
    return _not_below(view, columns, params)


@check("VAL-030", params={"classes_required": "count"})
def outcome_classes(view: View, columns: Columns, params: Params) -> Probe:
    required = int(params["classes_required"])
    classes = view.value(columns[0].index).str.to_lowercase().drop_nulls().n_unique()

    def finish(tally: Tally, result: Result) -> Result:
        found = int(tally.scalars["classes"] or 0)
        return Result(
            count=0 if found == required else 1,
            denominator=1,
            # Fewer, as many, or more than required. The number of classes beyond that
            # is a statistic of the column, and it stays out.
            detail={"distinct_classes": min(found, required + 1)},
            flag=True,
        )

    return Probe(scalars={"classes": classes}, finish=finish)
