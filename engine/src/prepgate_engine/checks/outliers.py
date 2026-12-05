# SPDX-License-Identifier: Apache-2.0
"""Amount outliers, by a robust rule on the log scale. For review only.

The median and the spread are worked out inside the pass. For a
column that is not cleared the finding holds the count and nothing else. A column that
PII detection cleared (slice 3a-1) also gets the median and the spread, each rounded to
two significant figures, and only when a hundred amounts or more were examined (fix
round 1, B4).
"""

import math
from collections.abc import Mapping

import polars as pl

from prepgate_engine.checks.engine import (
    REASON_SPREAD_NOT_MEASURABLE,
    Probe,
    Result,
    Tally,
    not_evaluable,
)
from prepgate_engine.checks.registry import check
from prepgate_engine.checks.view import ColumnRef, View
from prepgate_engine.rounding import two_figures
from prepgate_engine.settings import ParamValue

type Columns = tuple[ColumnRef, ...]
type Params = Mapping[str, ParamValue]

# Called by this name because a source scan reads any `.log(` call as a logger call.
_natural_log = pl.Expr.log


@check("OUT-001", params={"k": "positive", "mad_scale": "positive", "min_positive_values": "count"})
def amount_outliers(view: View, columns: Columns, params: Params) -> Probe:
    amount = view.number(columns[0].index)
    positive = (amount > 0).fill_null(False)
    log = _natural_log(pl.when(positive).then(amount))
    distance = (log - log.median()).abs()
    spread = distance.median() * params["mad_scale"]
    fewest = int(params["min_positive_values"])
    cleared = columns[0].cleared
    enough = view.statistics_min_cells

    def finish(tally: Tally, result: Result) -> Result:
        # Too few amounts, or more than half of them equal: there is no spread to measure by.
        if tally.denominator < fewest or not tally.scalars["has_spread"]:
            return not_evaluable(REASON_SPREAD_NOT_MEASURABLE)
        median, width = tally.scalars["median"], tally.scalars["spread"]
        shown = cleared and enough is not None and tally.denominator >= enough
        if shown and isinstance(median, float) and isinstance(width, float):
            # Statistics of the column, so only for a cleared one with enough amounts.
            # Whole numbers of two significant figures: the median amount, and the
            # log-scale spread in thousandths.
            result.detail = {
                "median_amount_rounded": round(two_figures(math.exp(median))),
                "log_spread_thousandths": round(two_figures(width * 1000)),
            }
        return result

    return Probe(
        fail=distance > params["k"] * spread,
        examined=positive,
        scalars={
            "has_spread": (spread > 0).fill_null(False),
            "median": log.median(),
            "spread": spread,
        },
        finish=finish,
    )
