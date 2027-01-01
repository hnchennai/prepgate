# SPDX-License-Identifier: Apache-2.0
"""Structure analysis of the raw grid: where the header is, what sits above and below.

It looks at cells only to classify them (empty, label-like, number-like). It reports
counts, positions and row numbers. It never reports cell text.

Row numbers are `source_row`: 1-based, as a spreadsheet shows them, title rows and the
header row included. Column numbers are `position`: 1-based, left to right.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

import polars as pl

from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.report import RaggedRows, TotalRow
from prepgate_engine.ingest.safety import is_safe_label, one_line, reads_as_pattern
from prepgate_engine.parsing import is_missing, parse_number
from prepgate_engine.roles import HeaderVocabulary
from prepgate_engine.settings import IngestSettings, ParsingSettings

RAGGED_LIST_MAX = 1000
RENAMED_BLANK, RENAMED_DUPLICATE, RENAMED_UNSAFE, RENAMED_OVERFLOW = (
    "blank",
    "duplicate",
    "unsafe",
    "overflow",
)
RENAMED_PII = "pii_pattern"


@dataclass(frozen=True)
class _RowLook:
    filled: int
    labels: int
    distinct: int
    words: int  # safe labels made of words of the role dictionary and nothing else
    counted: int  # filled cells that are not placeholder headers such as `col_12`

    @property
    def label_share(self) -> float:
        return self.labels / self.filled if self.filled else 0.0

    @property
    def word_share(self) -> float:
        """Placeholder headers are on neither side of this share. A row of nothing but
        placeholders shows nothing a person typed, and passes."""
        return self.words / self.counted if self.counted else 1.0


@dataclass
class Layout:
    """Everything structure analysis found. Positions and counts only."""

    header_index: int  # 0-based grid row of the header
    band_rows: int
    names: list[str]
    renamed: dict[int, str]  # position -> why the header text was not used
    blank_headers: list[int] = field(default_factory=list)
    duplicate_headers: list[int] = field(default_factory=list)
    unsafe_headers: list[int] = field(default_factory=list)
    # Among the unsafe ones: hidden because the PII scanner found an ID in the cell.
    pii_headers: list[int] = field(default_factory=list)
    overflow_columns: list[int] = field(default_factory=list)

    @property
    def header_row(self) -> int:
        return self.header_index + 1

    @property
    def preamble_rows(self) -> int:
        return self.header_index


def _look(
    row: tuple[object, ...],
    settings: IngestSettings,
    parsing: ParsingSettings,
    vocabulary: HeaderVocabulary,
) -> _RowLook:
    cells = [one_line(cell) for cell in row if isinstance(cell, str) and cell.strip()]
    labels = [cell for cell in cells if is_safe_label(cell, settings, parsing)]
    # `Field28` is a placeholder first: it is not a header word because `field` is one.
    named = [cell for cell in labels if settings.placeholder_header.fullmatch(cell) is None]
    words = sum(vocabulary.is_header_phrase(cell) for cell in named)
    placeholders = len(labels) - len(named)
    return _RowLook(
        filled=len(cells),
        labels=len(labels),
        distinct=len({cell.casefold() for cell in labels}),
        words=words,
        counted=len(cells) - placeholders,
    )


def is_header_row(
    row: tuple[object, ...],
    settings: IngestSettings,
    parsing: ParsingSettings,
    vocabulary: HeaderVocabulary,
    *,
    data_rows: int | None = None,
) -> bool:
    """May this row be shown as column names? `data_rows` is how many rows sit under it.

    Two tests, both needed. Enough of its cells look like labels, and enough of its
    cells are made of words of the role dictionary and nothing else. The second is what
    tells a header from a record made of plain words: a name, a city, a state and an
    occupation look like labels, and none of them is a header word. A third test needs
    the rows under the header and runs in `find_layout`: see `_check_recurrence`.

    A file with only a few rows under its header gives that third test nothing to find,
    so its header needs a higher share of dictionary cells. Without `data_rows` the
    usual share is used.
    """
    return _header_like(_look(row, settings, parsing, vocabulary), settings, data_rows)


def header_word_share(
    row: tuple[object, ...],
    settings: IngestSettings,
    parsing: ParsingSettings,
    vocabulary: HeaderVocabulary,
) -> float:
    """The share `header_word_share_min` is compared with. A number only, for measuring."""
    return _look(row, settings, parsing, vocabulary).word_share


def _header_like(look: _RowLook, settings: IngestSettings, data_rows: int | None = None) -> bool:
    small = data_rows is not None and data_rows < settings.small_file_data_rows
    needed = max(
        settings.header_word_share_min,
        settings.small_file_header_word_share_min if small else 0.0,
    )
    return (
        look.filled > 0
        and look.label_share >= settings.label_share_min
        and look.word_share >= needed
    )


def _find_header(
    grid: pl.DataFrame,
    settings: IngestSettings,
    parsing: ParsingSettings,
    vocabulary: HeaderVocabulary,
    forced_row: int | None,
) -> tuple[int, int]:
    """(0-based index of the header row, number of band rows right above it).

    The header is the first full row, and it must pass `is_header_row`. Sparse rows
    above it are titles. If the first full row looks like data, or holds too few header
    words, the file has no header row and is refused: its first record must never be
    shown as column names.
    """
    if forced_row is not None:
        if forced_row > grid.height:
            raise EngineError(ErrorCode.HEADER_NOT_FOUND)
        # A row the caller names must pass the same rule. Off by one, it would be a
        # data row, and its cells would be shown as column names.
        forced = _look(grid.row(forced_row - 1), settings, parsing, vocabulary)
        if not _header_like(forced, settings, grid.height - forced_row):
            raise EngineError(ErrorCode.HEADER_NOT_FOUND)
        return forced_row - 1, 0

    head = grid.head(settings.header_scan_rows + 2).rows()
    looks = [_look(row, settings, parsing, vocabulary) for row in head]
    widest = max((look.filled for look in looks), default=0)
    if widest == 0:
        raise EngineError(ErrorCode.HEADER_NOT_FOUND)

    def full(look: _RowLook) -> bool:
        return look.filled / widest >= settings.header_fill_min

    def label_like(look: _RowLook) -> bool:
        return look.label_share >= settings.label_share_min

    scanned = looks[: settings.header_scan_rows]
    first_full = next((i for i, look in enumerate(scanned) if full(look)), None)
    if first_full is None or not label_like(looks[first_full]):
        raise EngineError(ErrorCode.HEADER_NOT_FOUND)

    # A full row of repeated group labels, with another full label row under it: the
    # lower row is the header and the upper one is a band. Repetition is required,
    # because an all-text first data row also looks like labels.
    upper = looks[first_full]
    below = next((i for i in range(first_full + 1, len(looks)) if looks[i].filled), None)
    repeats = upper.distinct / upper.labels <= settings.band_distinct_share_max
    if (
        below is not None
        and repeats
        and full(looks[below])
        and _header_like(looks[below], settings, grid.height - below - 1)
    ):
        return below, below - first_full
    # Whichever row is shown as the header must also hold header words. A band row is
    # never shown, so only the row under it is tested.
    if not _header_like(upper, settings, grid.height - first_full - 1):
        raise EngineError(ErrorCode.HEADER_NOT_FOUND)
    return first_full, 0


def _name_columns(
    header: tuple[object, ...],
    header_fields: int,
    settings: IngestSettings,
    parsing: ParsingSettings,
    carries_pii: Callable[[str], bool] | None = None,
) -> Layout:
    names: list[str] = []
    layout = Layout(header_index=0, band_rows=0, names=names, renamed={})
    seen: set[str] = set()
    for position, cell in enumerate(header, start=1):
        text = one_line(cell) if isinstance(cell, str) else ""
        reason: str | None = None
        if position > header_fields:
            reason = RENAMED_OVERFLOW
            layout.overflow_columns.append(position)
        elif not text:
            reason = RENAMED_BLANK
            layout.blank_headers.append(position)
        elif reads_as_pattern(text) or not is_safe_label(text, settings, parsing):
            reason = RENAMED_UNSAFE
            layout.unsafe_headers.append(position)
        elif carries_pii is not None and carries_pii(text):
            # The cell rule let it through and the PII scanner finds an ID inside it.
            reason = RENAMED_PII
            layout.unsafe_headers.append(position)
            layout.pii_headers.append(position)
        if reason is not None:
            name = f"column_{position:03d}"
        elif text.casefold() in seen:
            reason = RENAMED_DUPLICATE
            layout.duplicate_headers.append(position)
            copy = 2
            while f"{text}__{copy}".casefold() in seen:
                copy += 1
            name = f"{text}__{copy}"
        else:
            name = text
        while name.casefold() in seen:  # a header that already reads like one of our names
            name += "_"
        seen.add(name.casefold())
        names.append(name)
        if reason is not None:
            layout.renamed[position] = reason
    return layout


def find_layout(
    grid: pl.DataFrame,
    settings: IngestSettings,
    parsing: ParsingSettings,
    vocabulary: HeaderVocabulary,
    *,
    field_counts: list[int] | None = None,
    forced_header_row: int | None = None,
    carries_pii: Callable[[str], bool] | None = None,
) -> Layout:
    if grid.width == 0 or grid.height == 0:
        raise EngineError(ErrorCode.HEADER_NOT_FOUND)
    header_index, band_rows = _find_header(grid, settings, parsing, vocabulary, forced_header_row)
    _check_recurrence(grid, header_index, settings)
    header_fields = field_counts[header_index] if field_counts is not None else grid.width
    layout = _name_columns(grid.row(header_index), header_fields, settings, parsing, carries_pii)
    layout.header_index = header_index
    layout.band_rows = band_rows
    return layout


def _check_recurrence(grid: pl.DataFrame, header_index: int, settings: IngestSettings) -> None:
    """Refuse a "header" whose cells come back as values in their own columns.

    A real header cell names its column and does not repeat down it. A data row taken
    for a header does: `Home Loan`, `Closed` and `Male` are in the next records too.
    Each header cell, trimmed and case folded, is compared with the first data rows of
    its own column. Two cells that recur, or a fifth of the filled cells, make the row
    data. Both numbers are config. The comparison is in memory and nothing of it is
    written anywhere: the file is refused with the same code as any missing header.
    """
    data = grid.slice(header_index + 1, settings.header_recurrence_scan_rows)
    if data.height == 0:
        return
    filled = recurring = 0
    for name, cell in zip(grid.columns, grid.row(header_index), strict=True):
        text = one_line(cell).casefold() if isinstance(cell, str) else ""
        if not text:
            continue
        filled += 1
        values = data.get_column(name).drop_nulls().unique().to_list()
        recurring += any(one_line(value).casefold() == text for value in values)
    if filled == 0:
        return
    if (
        recurring >= settings.header_recurrence_cells_min
        or recurring / filled >= settings.header_recurrence_share_min
    ):
        raise EngineError(ErrorCode.HEADER_NOT_FOUND)


def _blank(name: str) -> pl.Expr:
    return pl.col(name).is_null() | (pl.col(name).str.strip_chars().str.len_chars() == 0)


def _ragged(field_counts: list[int] | None, header_index: int) -> RaggedRows:
    """CSV records under the header with more or fewer fields than the header has."""
    rows: list[int] = []
    long = short = 0
    if field_counts is not None:
        expected = field_counts[header_index]
        for index in range(header_index + 1, len(field_counts)):
            count = field_counts[index]
            if count in (expected, 0):  # a blank line is a blank row, not a ragged one
                continue
            long += count > expected
            short += count < expected
            if len(rows) < RAGGED_LIST_MAX:
                rows.append(index + 1)
    total = long + short
    return RaggedRows(
        count=total, long=long, short=short, source_rows=rows, truncated=total > len(rows)
    )


def _ragged_totals(
    totals: list[TotalRow], field_counts: list[int] | None, header_index: int
) -> RaggedRows:
    """The total rows that are ragged records, counted the way `_ragged` counts them.

    The list of ragged rows is cut at a maximum, so a total row at the foot of a long
    list could not be told from it. Its field count can.
    """
    if field_counts is None:
        return RaggedRows(count=0, long=0, short=0, source_rows=[], truncated=False)
    expected = field_counts[header_index]
    counts = {row.source_row: field_counts[row.source_row - 1] for row in totals}
    long = sorted(row for row, count in counts.items() if count > expected)
    short = sorted(row for row, count in counts.items() if 0 < count < expected)
    return RaggedRows(
        count=len(long) + len(short),
        long=len(long),
        short=len(short),
        source_rows=sorted((*long, *short)),
        truncated=False,
    )


def _total_rows(
    data: pl.DataFrame,
    filled: pl.Series,
    usual: float,
    data_start_row: int,
    settings: IngestSettings,
    parsing: ParsingSettings,
) -> list[TotalRow]:
    """Rows among the last non-blank rows that look like totals. They are not removed."""
    indices = (
        pl.DataFrame({"index": pl.int_range(filled.len(), eager=True), "filled": filled})
        .filter(pl.col("filled") > 0)
        .tail(settings.foot_scan_rows)["index"]
        .to_list()
    )
    found: list[TotalRow] = []
    for index in indices:
        row = data.row(index)
        cells = [
            (name, cell.strip())
            for name, cell in zip(data.columns, row, strict=True)
            if isinstance(cell, str) and cell.strip()
        ]
        lowered = [text.lower() for _, text in cells]
        if any(text in settings.total_keywords or text.startswith("total") for text in lowered):
            found.append(TotalRow(data_start_row + index, "keyword"))
            continue
        if index < 2 or len(cells) > settings.sparse_fill_max * usual:
            continue
        exprs = []
        for name, _ in cells:
            value = parse_number(pl.col(name), parsing).value
            exprs.append(
                (value.slice(index, 1).first() - value.head(index).sum()).abs().alias(name)
            )
            exprs.append(value.head(index).count().alias(name + "|n"))
        result = data.lazy().select(exprs).collect().row(0, named=True)
        matches = any(
            result[name] is not None
            and result[name] <= settings.sum_tolerance
            and result[name + "|n"] >= 2
            for name, _ in cells
        )
        if matches:
            found.append(TotalRow(data_start_row + index, "sum_row"))
    return found


def describe_data(
    data: pl.DataFrame,
    layout: Layout,
    settings: IngestSettings,
    parsing: ParsingSettings,
    *,
    field_counts: list[int] | None = None,
    merged_ranges: list[tuple[int, int]] | None = None,
) -> dict[str, object]:
    """Value-free facts about the data rows: empty columns, blank rows, totals, ragged rows."""
    data_start_row = layout.header_row + 1
    empties = data.lazy().select(
        [is_missing(pl.col(name), parsing).all().alias(name) for name in data.columns]
    )
    empty_flags = empties.collect().row(0)
    filled = data.select(
        pl.sum_horizontal([(~_blank(name)).cast(pl.UInt32, strict=False) for name in data.columns])
    ).to_series()
    used = filled.filter(filled > 0)
    usual = float(used.median() or 0.0) if used.len() else 0.0
    overflow = set(layout.overflow_columns)
    merged = merged_ranges or []
    totals = _total_rows(data, filled, usual, data_start_row, settings, parsing)
    return {
        "empty_columns": [
            position
            for position, flag in enumerate(empty_flags, start=1)
            if flag and position not in overflow
        ],
        "blank_rows": int((filled == 0).sum()),
        "total_rows": totals,
        "ragged_rows": _ragged(field_counts, layout.header_index),
        "ragged_total_rows": _ragged_totals(totals, field_counts, layout.header_index),
        "merged_ranges_header": sum(first <= layout.header_index for first, _ in merged),
        "merged_ranges_data": sum(first > layout.header_index for first, _ in merged),
    }
