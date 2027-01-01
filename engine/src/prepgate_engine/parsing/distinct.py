# SPDX-License-Identifier: Apache-2.0
"""Each different cell of a column once, with the number of rows that hold it.

A pattern, a date format or a scanner says the same thing about a cell every time it
sees it. Lender files repeat themselves: dates, flags, codes, branches. So the costly
readings run on the different cells, and a count is the sum of the rows that hold the
cells it is true for. The answers are the ones a row-by-row reading gives.
"""

import polars as pl

CELL = "cell"
ROWS = "rows"


def distinct_cells(frame: pl.DataFrame, name: str) -> pl.LazyFrame:
    """Two columns: `cell`, as written, and `rows`. A null cell is one of them. The order
    is not fixed. The names are this module's own, whatever the file calls its column."""
    return (
        frame.get_column(name)
        .alias(CELL)
        .to_frame()
        .lazy()
        .group_by(CELL)
        .agg(pl.len().alias(ROWS))
    )


def rows_where(mask: pl.Expr) -> pl.Expr:
    """How many rows hold a cell the mask is true for. A null in the mask counts as no."""
    return pl.col(ROWS).filter(mask).sum()
