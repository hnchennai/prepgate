# SPDX-License-Identifier: Apache-2.0
"""Missing cells: empty, blank after trimming, or a null marker from config."""

import polars as pl

from prepgate_engine.parsing.common import trimmed
from prepgate_engine.settings import ParsingSettings


def is_null_marker(expr: pl.Expr, settings: ParsingSettings) -> pl.Expr:
    """True where the trimmed, lower-cased cell is one of the configured markers."""
    marker = trimmed(expr).str.to_lowercase().is_in(list(settings.null_markers))
    return marker.fill_null(False)


def is_missing(expr: pl.Expr, settings: ParsingSettings) -> pl.Expr:
    blank = trimmed(expr).str.len_chars() == 0
    return expr.is_null() | blank.fill_null(True) | is_null_marker(expr, settings)
