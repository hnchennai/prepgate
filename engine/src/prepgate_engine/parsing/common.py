# SPDX-License-Identifier: Apache-2.0
"""Shared pieces of the parsing builders."""

from dataclasses import dataclass

import polars as pl


@dataclass(frozen=True)
class Parsed:
    """A parsed value and whether the cell parsed. `value` is null where `ok` is false."""

    value: pl.Expr
    ok: pl.Expr


def trimmed(expr: pl.Expr) -> pl.Expr:
    """The cell without white space at either end. The frame itself is not changed."""
    return expr.str.strip_chars()
