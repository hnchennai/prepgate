# SPDX-License-Identifier: Apache-2.0
"""Uniqueness checks. The later of two equal rows is the one that is counted."""

from collections.abc import Mapping

import polars as pl

from prepgate_engine.checks.engine import Probe, Tally
from prepgate_engine.checks.registry import check
from prepgate_engine.checks.view import ColumnRef, View
from prepgate_engine.parsing import is_missing, trimmed
from prepgate_engine.settings import ParamValue, ParsingSettings

type Columns = tuple[ColumnRef, ...]
type Params = Mapping[str, ParamValue]

# Columns hashed together in one step. More is faster and holds more in memory.
_HASH_BATCH = 8


def _cells(view: View, columns: list[ColumnRef]) -> list[pl.Expr]:
    """Whole cells as text, trimmed. An empty cell and a blank one are the same cell."""
    return [
        view.text(column.index).str.strip_chars().fill_null("").alias(str(column.index))
        for column in columns
    ]


def later_copies(base: pl.DataFrame, cells: list[pl.Expr], shared: pl.Series) -> pl.Series:
    """Frame rows, among the rows marked in `shared`, that equal an earlier marked row.

    This is the exact comparison. `shared` only says where to look: a row marked by
    mistake is compared and found different.
    """
    later = (
        base.lazy()
        .filter(shared)
        .select((~pl.struct(cells).is_first_distinct()).alias("later"))
        .collect()["later"]
    )
    return shared.arg_true().filter(later)


@check("UNQ-001")
def duplicate_rows(view: View, columns: Columns, params: Params) -> Probe:
    """Rows equal to an earlier row in every column, compared after trimming.

    Comparing whole rows in one step holds a second copy of the file in memory. So the
    rows are first reduced to a hash each, a few columns at a time. Only rows whose hash
    is shared are then compared cell by cell, by Polars, in file order. Two different
    rows with one hash are compared and found different, so the count is exact.
    """

    def count(keep: int | None) -> Tally:
        base = view.base
        folded = pl.Series("h", [0] * base.height, dtype=pl.UInt64)
        for start in range(0, len(view.columns), _HASH_BATCH):
            batch = _cells(view, view.columns[start : start + _HASH_BATCH])
            part = base.lazy().select(pl.struct(batch).hash(seed=start).alias("p")).collect()
            folded = part.with_columns(folded).select(pl.struct(["h", "p"]).hash().alias("h"))["h"]
        shared = folded.is_duplicated()
        if view.counted_mask is not None:
            # A total row is not counted: it is no copy, and no row is a copy of it.
            shared = shared & view.counted_mask
        counted = view.counted_rows
        if not shared.any():
            return Tally(count=0, denominator=counted, frame_rows=[], scalars={})
        copies = later_copies(base, _cells(view, view.columns), shared)
        # Only the rows a finding will show are turned into a Python list.
        kept = copies if keep is None else copies.head(keep)
        return Tally(count=copies.len(), denominator=counted, frame_rows=kept.to_list(), scalars={})

    return Probe(count=count)


@check("UNQ-002")
def duplicate_loan_keys(view: View, columns: Columns, params: Params) -> Probe:
    key = view.value(columns[0].index).str.to_uppercase()
    return Probe(fail=~key.is_first_distinct(), examined=key.is_not_null())


def repeated_keys(
    frame: pl.DataFrame, name: str, parsing: ParsingSettings, left_out: list[int]
) -> pl.Series:
    """Frame rows whose cell in `name` repeats an earlier counted row's cell, the way
    UNQ-002 compares loan ids: trimmed, upper-cased, missing cells and total rows left
    out. The readiness slice needs it where the mask step redacts a key cell by cell
    (fix round 1 of slice 4a, M3): a row both repeated and redacted is one lost row."""
    text = pl.col(name)
    if frame.schema[name] != pl.String:
        text = text.cast(pl.String, strict=False)
    counted = ~pl.int_range(pl.len()).is_in(left_out)
    key = pl.when(~is_missing(text, parsing) & counted).then(trimmed(text).str.to_uppercase())
    return frame.select((key.is_not_null() & ~key.is_first_distinct()).alias("r")).to_series()
