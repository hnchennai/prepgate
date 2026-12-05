# SPDX-License-Identifier: Apache-2.0
"""The two profile tiers, as two fixed key sets.

A value-free column has no key for a range, a quantile or a value. A cleared column
adds exactly one key, `values`. The step checks every column against its tier before
anything is written, so a new field that carries values cannot slip in unnoticed.

`values` itself is coarse (fix round 1, B4): rounded percentiles, months for dates, top
values behind the group size, and nothing at all under a hundred cells. No mean.
"""

from datetime import date, timedelta

import polars as pl

from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.parsing import DateEvidence, parse_date, parse_number
from prepgate_engine.profile.infer import Inferred, values_expr
from prepgate_engine.rounding import two_figures
from prepgate_engine.settings import ParsingSettings, ProfileSettings

TIER_VALUE_FREE = "value_free"
TIER_CLEARED = "cleared"
VALUE_FREE_KEYS = frozenset(
    {
        "name",
        "position",
        "header_shown",
        "tier",
        "rows",
        "missing",
        "missing_rate",
        "null_marker_count",
        "non_missing",
        "distinct_count",
        "inferred_type",
        "parse_share",
        "type_shares",
        "length",
        "shapes",
        "date_formats",
        "date_evidence",
        "xlsx_stored",
        "role_suggestion",
        "outcome",
        "protected",
        "leakage_suspect",
    }
)
CLEARED_KEYS = VALUE_FREE_KEYS | {"values"}
_NUMERIC_TYPES = ("integer", "decimal", "amount")
_TOP_VALUE_TYPES = ("boolean", "category", "code")
STATUS_LISTED = "listed"
STATUS_TOO_FEW_CELLS = "withheld_too_few_cells"


def check_column(entry: dict[str, object]) -> None:
    """Refuse a column whose keys are not exactly its tier's keys."""
    tier = entry.get("tier")
    allowed = {TIER_VALUE_FREE: VALUE_FREE_KEYS, TIER_CLEARED: CLEARED_KEYS}.get(tier)  # type: ignore[arg-type]
    if allowed is None or set(entry) != allowed:
        raise EngineError(ErrorCode.PROFILE_SHAPE_INVALID)


def cleared_values(
    frame: pl.DataFrame,
    name: str,
    inferred: Inferred,
    evidence: DateEvidence | None,
    parsing: ParsingSettings,
    settings: ProfileSettings,
    as_of: date,
    min_cells: int,
) -> dict[str, object]:
    """Value statistics for one column. Call this only for a column that is cleared.

    What is shown is coarse on purpose (fix round 1, B4). Never a minimum, a maximum, a
    single value or a mean. Numbers: the configured percentiles, each rounded to two
    significant figures. Dates: the same percentiles, as year and month.
    Categories and flags: the top values, each behind the minimum group size. A column
    with fewer than `min_cells` cells that hold a value shows none of these.

    A free-text column gets no top values, cleared or not.
    """
    out: dict[str, object] = {
        "status": STATUS_LISTED,
        "numeric": None,
        "dates": None,
        "top_values": None,
        "top_values_withheld": 0,
    }
    column = pl.col(name)
    labels = [f"p{round(q * 100):02d}" for q in settings.quantiles]
    if inferred.type in _NUMERIC_TYPES:
        value = parse_number(column, parsing).value
        row = frame.select(
            value.count().alias("cells"),
            *[
                value.quantile(q, "linear").alias(label)
                for q, label in zip(settings.quantiles, labels, strict=True)
            ],
        ).row(0, named=True)
        if row["cells"] < min_cells:
            out["status"] = STATUS_TOO_FEW_CELLS
        else:
            # No mean (fix round 2, R2). Beside percentiles that are all alike, a mean
            # that differs gives the one large value away.
            out["numeric"] = {"quantiles": {label: two_figures(row[label]) for label in labels}}
    elif inferred.type == "date" and evidence is not None:
        parsed = parse_date(column, parsing, as_of, order_proven=evidence.order_proven).value
        days = parsed.to_physical()
        row = frame.select(
            parsed.count().alias("cells"),
            *[
                days.quantile(q, "lower").alias(label)
                for q, label in zip(settings.quantiles, labels, strict=True)
            ],
        ).row(0, named=True)
        if row["cells"] < min_cells:
            out["status"] = STATUS_TOO_FEW_CELLS
        else:
            out["dates"] = {"quantiles": {label: _year_month(row[label]) for label in labels}}
    elif inferred.type in _TOP_VALUE_TYPES and not inferred.free_text_like:
        counts = (
            frame.select(value=values_expr(name, parsing))
            .filter(pl.col("value").is_not_null())
            .group_by("value")
            .agg(count=pl.len())
            .sort(["count", "value"], descending=[True, False])
        )
        if int(counts["count"].sum()) < min_cells:
            out["status"] = STATUS_TOO_FEW_CELLS
            return out
        shown = counts.filter(pl.col("count") >= settings.min_group_size).head(
            settings.max_top_values
        )
        out["top_values"] = [
            {"value": value, "count": int(count)}
            for value, count in zip(shown["value"].to_list(), shown["count"].to_list(), strict=True)
        ]
        out["top_values_withheld"] = counts.height - shown.height
    return out


def _year_month(days: float) -> str:
    """Days since 1970 as `YYYY-MM`. The day of the month is never written."""
    day = date(1970, 1, 1) + timedelta(days=int(days))
    return f"{day.year:04d}-{day.month:02d}"
