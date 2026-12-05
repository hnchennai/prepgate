# SPDX-License-Identifier: Apache-2.0
"""Value shapes, with the guards that stop a shape from being a value in disguise.

A shape maps letters to `A` or `a` and digits to `9`. Four ways a shape can leak, and
the guard for each:
- A shape that stands for one or a few values (a gender column) is a value in disguise.
  A shape is listed only if it covers at least `min_group_size` rows and at least
  `min_group_size` distinct values.
- A rare shape points at one row. The same row minimum folds it into a count.
- A free-text column gets no shapes at all. Word lengths can give a phrase away.
- Odd characters could carry meaning. The alphabet is fixed: everything outside it
  becomes `?`. A value longer than `max_shape_chars` gets no shape.
"""

import polars as pl

from prepgate_engine.settings import ProfileSettings

STATUS_LISTED = "listed"
STATUS_FREE_TEXT = "withheld_free_text"
STATUS_SMALL_FILE = "withheld_small_file"
STATUS_EMPTY = "no_values"
_CLASS_SPECIAL = set("\\]^[-&~")


def _keep_class(keep: str) -> str:
    return "".join("\\" + char if char in _CLASS_SPECIAL else char for char in keep)


def shape_expr(values: pl.Expr, settings: ProfileSettings) -> pl.Expr:
    """The shape of each value, or null for a value too long to have one."""
    shape = (
        values.str.replace_all(r"\p{Lu}", "A")
        .str.replace_all(r"[\p{Ll}\p{Lo}\p{Lm}\p{Lt}\p{M}]", "a")
        .str.replace_all(r"\p{Nd}", "9")
        .str.replace_all(f"[^Aa9{_keep_class(settings.shape_alphabet_keep)}]", "?")
    )
    return pl.when(values.str.len_chars() <= settings.max_shape_chars).then(shape)


def withheld(status: str) -> dict[str, object]:
    return {"status": status, "top": [], "withheld_shapes": 0, "withheld_rows": 0}


def shape_query(frame: pl.DataFrame, values: pl.Expr, settings: ProfileSettings) -> pl.LazyFrame:
    """Rows and distinct values behind each shape of one column."""
    return (
        frame.lazy()
        .select(value=values)
        .filter(pl.col("value").is_not_null())
        .with_columns(shape=shape_expr(pl.col("value"), settings))
        .group_by("shape")
        .agg(count=pl.len(), distinct=pl.col("value").n_unique())
    )


def read_shapes(groups: pl.DataFrame, settings: ProfileSettings) -> dict[str, object]:
    """Apply the guards to one column's groups. Withheld shapes are counted, never listed."""
    total_rows = int(groups["count"].sum())
    safe = groups.filter(
        pl.col("shape").is_not_null()
        & (pl.col("count") >= settings.min_group_size)
        & (pl.col("distinct") >= settings.min_group_size)
    ).sort(["count", "shape"], descending=[True, False])
    listed = safe.head(settings.max_shapes_listed)
    top = [
        {"shape": shape, "count": int(count)}
        for shape, count in zip(listed["shape"].to_list(), listed["count"].to_list(), strict=True)
    ]
    return {
        "status": STATUS_LISTED,
        "top": top,
        "withheld_shapes": groups.height - len(top),
        "withheld_rows": total_rows - sum(item["count"] for item in top),  # type: ignore[misc]
    }
