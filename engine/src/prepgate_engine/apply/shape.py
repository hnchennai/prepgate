# SPDX-License-Identifier: Apache-2.0
"""The shape guard of Apply (spec AC 10): same rows, same columns, same order.

`standardise` and `mask` each end with it. The runner allows a step to add or drop a
column when an event names it. These two steps may never do so.
"""

import polars as pl

from prepgate_engine.errors import EngineError, ErrorCode


def assert_same_shape(before: pl.DataFrame, after: pl.DataFrame) -> None:
    same = (
        before.height == after.height
        and before.columns == after.columns
        and all(dtype == pl.String for dtype in after.dtypes)
    )
    if not same:
        raise EngineError(ErrorCode.SHAPE_CHANGED)


def cells_changed(before: pl.DataFrame, after: pl.DataFrame, name: str) -> int:
    """How many cells of one column differ, counted from the two columns themselves."""
    return int(before.get_column(name).ne_missing(after.get_column(name)).sum())
