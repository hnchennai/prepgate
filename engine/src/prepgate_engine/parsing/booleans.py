# SPDX-License-Identifier: Apache-2.0
"""Boolean words from config, in any letter case."""

import polars as pl

from prepgate_engine.parsing.common import Parsed, trimmed
from prepgate_engine.settings import ParsingSettings


def boolean_mask(expr: pl.Expr, settings: ParsingSettings) -> pl.Expr:
    tokens = [*settings.truthy, *settings.falsy]
    return trimmed(expr).str.to_lowercase().is_in(tokens).fill_null(False)


def parse_boolean(expr: pl.Expr, settings: ParsingSettings) -> Parsed:
    lowered = trimmed(expr).str.to_lowercase()
    ok = boolean_mask(expr, settings)
    value = pl.when(ok).then(lowered.is_in(list(settings.truthy)))
    return Parsed(value=value, ok=ok)
