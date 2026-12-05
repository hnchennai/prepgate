# SPDX-License-Identifier: Apache-2.0
"""Timeliness checks against the as-of date the caller gave.

The latest date, its lag and the list of empty months are statistics of the column.
They are worked out inside the pass. For a column that is not cleared the finding holds
a count and nothing else. A column PII detection cleared gets the latest month and the
lag in whole months, and the list of empty months inside the window from the 5th to the
95th percentile. Never a day: the latest day is one row's value (fix round 1, B4). And
nothing at all under a hundred dates.
"""

from collections.abc import Mapping

import polars as pl

from prepgate_engine.checks.engine import (
    REASON_NOTHING_TO_EXAMINE,
    REASON_WITHHELD_NOT_CLEARED,
    REASON_WITHHELD_TOO_FEW_CELLS,
    Probe,
    Result,
    Tally,
    not_evaluable,
)
from prepgate_engine.checks.registry import check
from prepgate_engine.checks.view import ColumnRef, View
from prepgate_engine.settings import QUANTILE_HIGHEST, QUANTILE_LOWEST, ParamValue

MAX_MONTHS_LISTED = 120

type Columns = tuple[ColumnRef, ...]
type Params = Mapping[str, ParamValue]


@check("TIM-001", params={"max_lag_days": "count"}, group=True, dates=True)
def latest_date(view: View, columns: Columns, params: Params) -> Probe:
    """One finding for the freshness columns together: is their latest date stale, or
    after the as-of date."""
    latest = pl.max_horizontal([view.dates(column).value.max() for column in columns])
    lag = (pl.lit(view.as_of) - latest).dt.total_days()

    # The latest month and its lag are statistics of the columns. They are written only
    # when PII detection cleared every one of them, and each holds enough dates.
    cleared = all(column.cleared for column in columns)
    enough = view.statistics_min_cells
    as_of_month = view.as_of.year * 12 + view.as_of.month if view.as_of is not None else None

    def finish(tally: Tally, result: Result) -> Result:
        if not tally.scalars["any"]:
            return not_evaluable(REASON_NOTHING_TO_EXAMINE)
        off = bool(tally.scalars["stale"]) or bool(tally.scalars["future"])
        made = Result(count=int(off), denominator=1, flag=True)
        month, fewest = tally.scalars["latest_month"], tally.scalars["fewest_dates"]
        shown = cleared and enough is not None and isinstance(fewest, int) and fewest >= enough
        if shown and isinstance(month, int) and as_of_month is not None:
            made.detail = {
                "lag_months": as_of_month - month,
                "latest_yyyymm": _yyyymm(month),
            }
        return made

    return Probe(
        scalars={
            "any": latest.is_not_null(),
            "stale": (lag > params["max_lag_days"]).fill_null(False),
            "future": (lag < 0).fill_null(False),
            # The month as one whole number, year times twelve plus month. No day.
            "latest_month": latest.dt.year().cast(pl.Int64, strict=False) * 12
            + latest.dt.month().cast(pl.Int64, strict=False),
            "fewest_dates": pl.min_horizontal(
                [view.dates(column).value.is_not_null().sum() for column in columns]
            ),
        },
        finish=finish,
    )


@check("TIM-002", dates=True)
def dates_after_as_of(view: View, columns: Columns, params: Params) -> Probe:
    value = view.dates(columns[0]).value
    return Probe(fail=value > view.as_of, examined=value.is_not_null())


@check("TIM-003", dates=True)
def monthly_gaps(view: View, columns: Columns, params: Params) -> Probe:
    """Calendar months with no row, inside the month window from the 5th to the 95th
    percentile of the column's dates.

    The window is the point (fix round 2, R1). Counted over the whole span, a few birth
    dates in a loan-date column stretch the span back by decades, and the months that
    are not in the list of empty months are those rows' months. Inside the window a
    month belongs to many rows or to none. The count, the denominator and the list all
    use the same window, for a cleared column and for one that is not.

    The months in the window are a statistic of the column. The denominator, the list
    and the window itself are written only for a cleared column with a hundred dates or
    more. Otherwise the finding holds the count of empty months and no more.
    """
    cleared = columns[0].cleared
    enough = view.statistics_min_cells
    value = view.dates(columns[0]).value
    month = value.dt.year().cast(pl.Int32, strict=False) * 12 + value.dt.month()
    days = value.to_physical()

    def month_at(quantile: float) -> pl.Expr:
        day = days.quantile(quantile, "lower").cast(pl.Int32, strict=False)
        day = day.cast(pl.Date, strict=False)
        return day.dt.year().cast(pl.Int32, strict=False) * 12 + day.dt.month()

    first, last = month_at(QUANTILE_LOWEST), month_at(QUANTILE_HIGHEST)
    inside = month.filter((month >= first) & (month <= last))

    def finish(tally: Tally, result: Result) -> Result:
        low, high, seen = (tally.scalars[key] for key in ("first", "last", "seen"))
        if not (isinstance(low, int) and isinstance(high, int) and isinstance(seen, int)):
            return not_evaluable(REASON_NOTHING_TO_EXAMINE)
        span = high - low + 1
        if span < 1:
            return not_evaluable(REASON_NOTHING_TO_EXAMINE)
        if not cleared:
            return Result(reason=REASON_WITHHELD_NOT_CLEARED, count=span - seen)
        dated = tally.scalars["dated"]
        if enough is None or not isinstance(dated, int) or dated < enough:
            return Result(reason=REASON_WITHHELD_TOO_FEW_CELLS, count=span - seen)
        made = Result(count=span - seen, denominator=span)
        months = tally.scalars["months"]
        have = {int(item) for item in months} if isinstance(months, list) else set()
        empty = [m for m in range(low, high + 1) if m not in have]
        # The window, and which of its months are empty, as whole numbers such as
        # 202603. The first 120.
        made.detail = {
            "window_from_yyyymm": _yyyymm(low),
            "window_to_yyyymm": _yyyymm(high),
            "empty_months_yyyymm": [_yyyymm(m) for m in empty][:MAX_MONTHS_LISTED],
        }
        return made

    return Probe(
        scalars={
            "first": first,
            "last": last,
            "seen": inside.drop_nulls().n_unique(),
            "months": inside.drop_nulls().unique().sort().implode(),
            "dated": value.is_not_null().sum(),
        },
        finish=finish,
    )


def _yyyymm(month: int) -> int:
    """A month counted as year times twelve plus month, as a number such as 202603."""
    return (month - 1) // 12 * 100 + (month - 1) % 12 + 1
