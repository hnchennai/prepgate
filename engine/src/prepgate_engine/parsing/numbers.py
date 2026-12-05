# SPDX-License-Identifier: Apache-2.0
"""Numbers written as text: plain, with a decimal point, with grouping commas.

A grouping comma counts only when the whole cell matches a grouping pattern from
config. Stripping commas blindly would read a list of three small numbers as one.
A cell with a leading zero is not a number. It is an identifier, and its zero stays.
"""

import re

import polars as pl

from prepgate_engine.parsing.common import Parsed, trimmed
from prepgate_engine.settings import ParsingSettings

_WHOLE = r"(?:0|[1-9]\d*)"
INTEGER_PATTERN = rf"^[+-]?{_WHOLE}$"
PLAIN_NUMBER_PATTERN = rf"^[+-]?{_WHOLE}(?:\.\d+)?$"


def _amount_body(settings: ParsingSettings) -> str:
    bodies = "|".join([_WHOLE, *(f"(?:{pattern})" for pattern in settings.grouping_patterns)])
    currency = "|".join(re.escape(prefix) for prefix in settings.currency_prefixes)
    prefix = rf"(?:(?:{currency})\s*)?" if currency else ""
    return rf"[+-]?{prefix}[+-]?(?:{bodies})(?:\.\d+)?"


def amount_pattern(settings: ParsingSettings) -> str:
    """Any number the engine reads: plain or grouped, with an optional currency mark."""
    return "(?i)^" + _amount_body(settings) + "$"


def _strip_pattern(settings: ParsingSettings) -> str:
    parts = [re.escape(prefix) for prefix in settings.currency_prefixes]
    return "(?i)" + "|".join([*parts, ",", r"\s", r"\+"])


def integer_mask(expr: pl.Expr) -> pl.Expr:
    return trimmed(expr).str.contains(INTEGER_PATTERN).fill_null(False)


def plain_number_mask(expr: pl.Expr) -> pl.Expr:
    return trimmed(expr).str.contains(PLAIN_NUMBER_PATTERN).fill_null(False)


def amount_mask(expr: pl.Expr, settings: ParsingSettings) -> pl.Expr:
    return trimmed(expr).str.contains(amount_pattern(settings)).fill_null(False)


def parse_number(expr: pl.Expr, settings: ParsingSettings) -> Parsed:
    """The cell as a 64-bit float, where the whole cell is a number the engine reads."""
    ok = amount_mask(expr, settings)
    digits = trimmed(expr).str.replace_all(_strip_pattern(settings), "")
    value = pl.when(ok).then(digits.cast(pl.Float64, strict=False))
    return Parsed(value=value, ok=ok & value.is_not_null())


def looks_like_number(text: str, settings: ParsingSettings) -> bool:
    """For one header cell, in plain Python. Scientific notation counts here too."""
    stripped = text.strip()
    if re.fullmatch(_amount_body(settings), stripped, flags=re.IGNORECASE):
        return True
    return re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", stripped) is not None
