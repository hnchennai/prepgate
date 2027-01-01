# SPDX-License-Identifier: Apache-2.0
"""Dates written as text, day first, in the formats listed in config.

Three rules, each from a measured trap in Polars:
- A cell is parsed only by the format whose gate pattern it matches. `%Y` alone would
  read a two-digit year as the year 26.
- The century of a two-digit year comes from a window around the as-of date, not from
  the library, and the cell is flagged so a check can count it.
- A numeric date whose day and month are both 12 or less can be read two ways. It is
  parsed only when the column itself proves day first. Otherwise it is recorded as
  ambiguous and left alone. The engine never guesses.
"""

import re
from dataclasses import dataclass
from datetime import date

import polars as pl

from prepgate_engine.parsing.common import trimmed
from prepgate_engine.parsing.distinct import CELL, distinct_cells, rows_where
from prepgate_engine.settings import DateFormat, ParsingSettings

_BATCH_COLUMNS = 8
_FIRST_NUMBER = r"^(\d{1,2})\D"
_SECOND_NUMBER = r"^\d{1,2}\D(\d{1,2})\D"


@dataclass(frozen=True)
class DateParts:
    """What each cell says, before the column's proof of order is applied."""

    day_first: pl.Expr  # Date under the day-first reading, null when it is not a real day
    fits: pl.Expr  # matches one format and names a real day, read day first
    format_index: pl.Expr  # index into the configured formats, null when none fits
    two_digit_year: pl.Expr
    day_proof: pl.Expr  # numeric date whose first number is above 12
    month_first: pl.Expr  # numeric shape that is a real day only when read month first
    order_open: pl.Expr  # numeric date that is a real day both ways, and not the same day


@dataclass(frozen=True)
class ParsedDate:
    value: pl.Expr
    ok: pl.Expr
    ambiguous: pl.Expr
    two_digit_year: pl.Expr
    format_index: pl.Expr


@dataclass(frozen=True)
class DateEvidence:
    """Counts for one column. No value is kept."""

    fits: int
    format_counts: dict[str, int]
    two_digit_year: int
    day_proof: int
    month_first: int
    order_open: int

    @property
    def day_first_proven(self) -> bool:
        return self.day_proof > 0

    @property
    def order_proven(self) -> bool:
        """Day first is proven, and nothing in the column says month first."""
        return self.day_proof > 0 and self.month_first == 0

    @property
    def ambiguous(self) -> int:
        return 0 if self.order_proven else self.order_open


def any_date_gate(expr: pl.Expr, settings: ParsingSettings) -> pl.Expr:
    """A cheap first look: does the cell have the shape of any configured format."""
    pattern = "|".join(f"(?:{fmt.gate})" for fmt in settings.date_formats)
    return trimmed(expr).str.contains(pattern).fill_null(False)


def _window_start(as_of: date, settings: ParsingSettings) -> int:
    return as_of.year - settings.window_past_years


def _parse_one(text: pl.Expr, fmt: DateFormat, as_of: date, settings: ParsingSettings) -> pl.Expr:
    gate = text.str.contains(fmt.gate).fill_null(False)
    if fmt.two_digit_year:
        start = _window_start(as_of, settings)
        two = text.str.slice(-2).cast(pl.Int32, strict=False)
        year = start + (two + 100 - start % 100) % 100
        full = pl.concat_str([text.str.head(-2), year.cast(pl.String, strict=False)])
        parsed = full.str.to_date(fmt.parse[:-2] + "%Y", strict=False)
    elif fmt.has_time:
        parsed = text.str.to_datetime(fmt.parse, strict=False).dt.date()
    else:
        parsed = text.str.to_date(fmt.parse, strict=False)
    return pl.when(gate).then(parsed)


def date_parts(
    expr: pl.Expr, settings: ParsingSettings, as_of: date, *, never_future: bool = False
) -> DateParts:
    text = trimmed(expr)
    formats = settings.date_formats
    per_format = [_parse_one(text, fmt, as_of, settings) for fmt in formats]
    day_first = pl.coalesce(per_format)
    fits = day_first.is_not_null()

    index = pl.lit(None, dtype=pl.Int8)
    two_digit = pl.lit(False)
    numeric_gate = pl.lit(False)
    for position in range(len(formats) - 1, -1, -1):
        hit = per_format[position].is_not_null()
        index = pl.when(hit).then(pl.lit(position, dtype=pl.Int8)).otherwise(index)
        if formats[position].two_digit_year:
            two_digit = two_digit | hit
        if formats[position].numeric:
            numeric_gate = numeric_gate | text.str.contains(formats[position].gate).fill_null(False)

    if never_future:
        # A date of birth is never after the as-of date. A two-digit year that the window
        # put there is a century late. A four-digit year is what the file says: it stays.
        late = two_digit & (day_first > as_of).fill_null(False)
        day_first = pl.when(late).then(day_first.dt.offset_by("-100y")).otherwise(day_first)

    first = text.str.extract(_FIRST_NUMBER, 1).cast(pl.Int32, strict=False)
    second = text.str.extract(_SECOND_NUMBER, 1).cast(pl.Int32, strict=False)
    low_first = first.is_between(1, 12).fill_null(False)
    low_second = second.is_between(1, 12).fill_null(False)
    return DateParts(
        day_first=day_first,
        fits=fits,
        format_index=index,
        two_digit_year=two_digit,
        day_proof=numeric_gate & fits & (first > 12).fill_null(False),
        month_first=numeric_gate & low_first & second.is_between(13, 31).fill_null(False),
        order_open=numeric_gate
        & fits
        & low_first
        & low_second
        & (first != second).fill_null(False),
    )


def parse_date(
    expr: pl.Expr,
    settings: ParsingSettings,
    as_of: date,
    *,
    order_proven: bool,
    never_future: bool = False,
) -> ParsedDate:
    """Read a column as dates. `order_proven` comes from `date_evidence` for that column."""
    parts = date_parts(expr, settings, as_of, never_future=never_future)
    ambiguous = parts.order_open if not order_proven else pl.lit(False)
    value = pl.when(ambiguous).then(None).otherwise(parts.day_first)
    return ParsedDate(
        value=value,
        ok=value.is_not_null(),
        ambiguous=ambiguous,
        two_digit_year=parts.two_digit_year,
        format_index=parts.format_index,
    )


def _date_evidence_query(
    frame: pl.DataFrame, column: str, settings: ParsingSettings, as_of: date
) -> pl.LazyFrame:
    """One row of counts for one column. Each different cell is read once."""
    parts = date_parts(pl.col(CELL), settings, as_of)
    exprs = [
        rows_where(parts.fits).alias("fits"),
        rows_where(parts.two_digit_year).alias("two_digit_year"),
        rows_where(parts.day_proof).alias("day_proof"),
        rows_where(parts.month_first).alias("month_first"),
        rows_where(parts.order_open).alias("order_open"),
    ]
    exprs.extend(
        rows_where(parts.format_index == position).alias(f"format|{position}")
        for position in range(len(settings.date_formats))
    )
    return distinct_cells(frame, column).select(exprs)


def _read_date_evidence(row: dict[str, object], settings: ParsingSettings) -> DateEvidence:
    def count(key: str) -> int:
        value = row[key]
        return int(value) if isinstance(value, int) else 0

    counts = {
        fmt.label: count(f"format|{position}") for position, fmt in enumerate(settings.date_formats)
    }
    return DateEvidence(
        fits=count("fits"),
        format_counts={label: number for label, number in counts.items() if number},
        two_digit_year=count("two_digit_year"),
        day_proof=count("day_proof"),
        month_first=count("month_first"),
        order_open=count("order_open"),
    )


def date_evidence(
    frame: pl.DataFrame, column: str, settings: ParsingSettings, as_of: date
) -> DateEvidence:
    return date_evidences(frame, [column], settings, as_of)[0]


def date_evidences(
    frame: pl.DataFrame, columns: list[str], settings: ParsingSettings, as_of: date
) -> list[DateEvidence]:
    """The evidence of several columns, in the order given. They are read side by side, a
    few at a time: a file of hundreds of date columns must not be held parsed all at once."""
    queries = [_date_evidence_query(frame, column, settings, as_of) for column in columns]
    return [
        _read_date_evidence(found.row(0, named=True), settings)
        for start in range(0, len(queries), _BATCH_COLUMNS)
        for found in pl.collect_all(queries[start : start + _BATCH_COLUMNS])
    ]


def looks_like_date(text: str, settings: ParsingSettings) -> bool:
    """For one header cell, in plain Python: the shape of any configured date format."""
    stripped = text.strip()
    return any(re.search(fmt.gate, stripped) for fmt in settings.date_formats)
