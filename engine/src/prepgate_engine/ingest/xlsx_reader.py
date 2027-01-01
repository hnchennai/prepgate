# SPDX-License-Identifier: Apache-2.0
"""XLSX to an all-text grid, with the stored kind of every cell kept beside it.

The reader is python-calamine. It tells us whether a cell was stored as text, a number,
a boolean or a date, which is the evidence of Excel damage: an Aadhaar number stored as
a number has lost its text form. Number formats are not read.

How a stored cell becomes text (deterministic, documented in the engine README):
- text: the string, untouched. An empty string is no value.
- number: the stored value written out in full, never in scientific notation. A whole
  number has no decimal point. This is not a repair: digits Excel dropped stay dropped.
- boolean: `TRUE` or `FALSE`.
- date, date and time, time: ISO text.
- a formula: its cached value. An error cell (`#N/A`) comes back from the reader as empty.

No exception text is read here. A reader error can quote sheet names and cells.
"""

import datetime
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal

import polars as pl
import python_calamine as calamine

from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.csv_reader import grid_column_names
from prepgate_engine.ingest.safety import is_safe_label
from prepgate_engine.ingest.xlsx_guard import WorkbookGuard, guard_workbook
from prepgate_engine.settings import IngestSettings, ParsingSettings

KIND_BLANK, KIND_TEXT, KIND_NUMBER, KIND_BOOLEAN, KIND_DATE = 0, 1, 2, 3, 4
KIND_NAMES = {
    KIND_BLANK: "blank",
    KIND_TEXT: "text",
    KIND_NUMBER: "number",
    KIND_BOOLEAN: "boolean",
    KIND_DATE: "date",
}
_MB = 1024 * 1024
_EXACT_WHOLE = 2.0**53
_HINT_BYTES = 2048
_PART_BYTES = 1024 * 1024
_SHEET_TAG = re.compile(rb"<(?:\w+:)?sheet\b[^>]*>")
_REL_TAG = re.compile(rb"<(?:\w+:)?Relationship\b[^>]*>")
_REL_ID = re.compile(rb'\b\w+:id="([^"]+)"')
_ID_ATTR = re.compile(rb'\bId="([^"]+)"')
_TARGET_ATTR = re.compile(rb'\bTarget="([^"]+)"')
_DIMENSION = re.compile(rb'<dimension\b[^>]*\bref="[A-Z]+\d+(?::[A-Z]+(\d+))?"')


@dataclass(frozen=True)
class SheetInfo:
    index: int  # 1-based, among worksheets, in workbook order
    name: str  # the sheet's own name, or `sheet_N` when that name is not safe to show
    name_shown: bool
    visible: bool


@dataclass(frozen=True)
class XlsxGrid:
    frame: pl.DataFrame  # columns c001, c002, ... all text
    kinds: pl.DataFrame  # same shape, UInt8 kind codes. Lives in memory only
    sheet_index: int
    sheet_count: int
    merged_ranges: list[tuple[int, int]]  # (first row, last row) of each range, 0-based
    # The chosen sheet's own name. File content: shown only after the header cell rule.
    sheet_name: str = field(default="", repr=False)


@dataclass(frozen=True)
class _Sheet:
    position: int  # place among all sheets of the workbook, 0-based
    name: str
    visible: bool


def _open(data: bytes, guard: WorkbookGuard) -> tuple[calamine.CalamineWorkbook, list[_Sheet]]:
    """Open the workbook with the reader. Only a workbook that passed `guard_workbook`
    gets here: opening loads every shared string, the styles and the list of sheets."""
    workbook: calamine.CalamineWorkbook | None = None
    sheets: list[_Sheet] = []
    encrypted = False
    try:
        workbook = calamine.CalamineWorkbook.from_filelike(io.BytesIO(data))
        if len(workbook.sheets_metadata) != len(guard.sheet_parts):
            # The guard and the reader disagree on what the sheets are. Read nothing.
            workbook = None
            raise ValueError
        sheets = [
            _Sheet(position, meta.name, meta.visible == calamine.SheetVisibleEnum.Visible)
            for position, meta in enumerate(workbook.sheets_metadata)
            if meta.typ == calamine.SheetTypeEnum.WorkSheet
        ]
    except calamine.PasswordError:
        encrypted = True
    except Exception:
        workbook = None
    if encrypted:
        raise EngineError(ErrorCode.WORKBOOK_ENCRYPTED)
    if workbook is None or not sheets:
        raise EngineError(ErrorCode.WORKBOOK_UNREADABLE)
    return workbook, sheets


# Control, format (bidi among them), line and paragraph separator characters.
_UNSHOWN_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})


def has_unshown_character(text: str) -> bool:
    """True when `text` holds a character no shown name may hold: a control or format
    character (U+0085, the bidi controls) or a line or paragraph separator."""
    return any(unicodedata.category(char) in _UNSHOWN_CATEGORIES for char in text)


def list_sheets(data: bytes, settings: IngestSettings, parsing: ParsingSettings) -> list[SheetInfo]:
    """Worksheets in workbook order. Chart sheets are skipped. No cell is read.

    A sheet name is file content too, and it passes the same test as a header cell. One
    that fails is listed as `sheet_N`, its number in this list. A name is printed exactly
    as the workbook holds it, so that `--sheet` can take it back. That is why a name with
    a Unicode format character in it is not shown at all, where a header has it stripped.
    """
    _, sheets = _open(data, guard_workbook(data, settings))
    listed = []
    for index, sheet in enumerate(sheets, start=1):
        name = " ".join(sheet.name.split())
        # The name printed is the one the workbook holds, so it is the one judged for
        # characters that break a line or turn text around (2b-1 fix round 1, N2).
        safe = (
            bool(name)
            and is_safe_label(name, settings, parsing)
            and not has_unshown_character(sheet.name)
        )
        listed.append(
            SheetInfo(index, sheet.name if safe else f"sheet_{index}", safe, sheet.visible)
        )
    return listed


def _dimension_rows(data: bytes, position: int) -> int | None:
    """The row count the sheet declares in its first 2 KB, or None. Regular expressions
    on a bounded read only: an XML parser can be made to expand a small file hugely."""
    rows: int | None = None
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            with archive.open("xl/workbook.xml") as part:
                tags = _SHEET_TAG.findall(part.read(_PART_BYTES))
            with archive.open("xl/_rels/workbook.xml.rels") as part:
                rels = part.read(_PART_BYTES)
            wanted = _REL_ID.search(tags[position])
            target: bytes | None = None
            for tag in _REL_TAG.findall(rels):
                found_id, found_target = _ID_ATTR.search(tag), _TARGET_ATTR.search(tag)
                if wanted and found_id and found_target and found_id.group(1) == wanted.group(1):
                    target = found_target.group(1)
            if target is not None:
                path = target.decode("utf-8").lstrip("/")
                path = path if path.startswith("xl/") else "xl/" + path
                with archive.open(path) as part:
                    hint = _DIMENSION.search(part.read(_HINT_BYTES))
                if hint and hint.group(1):
                    rows = int(hint.group(1))
    except Exception:
        rows = None
    return rows


def _number_text(value: float) -> str:
    """The stored number in full: its shortest round-trip decimal, never with an exponent.

    A whole number has no decimal point. Above 2**53 a float no longer holds every whole
    number, so the shortest decimal that reads back as the same float is written, with
    zeros for the digits the float does not hold.
    """
    if value.is_integer() and abs(value) < _EXACT_WHOLE:
        return str(int(value))
    text = repr(value)
    if "e" in text or "E" in text or text.endswith(".0"):
        return format(Decimal(text), "f").removesuffix(".0")
    return text


def _cell(value: object) -> tuple[str | None, int]:
    kind = type(value)
    if kind is str:
        return (value, KIND_TEXT) if value else (None, KIND_BLANK)  # type: ignore[return-value]
    if kind is float:
        return _number_text(value), KIND_NUMBER  # type: ignore[arg-type]
    if kind is bool:
        return ("TRUE" if value else "FALSE"), KIND_BOOLEAN
    if kind is int:
        return str(value), KIND_NUMBER
    if kind is datetime.datetime:
        return value.isoformat(timespec="seconds"), KIND_DATE  # type: ignore[attr-defined]
    if kind in (datetime.date, datetime.time):
        return value.isoformat(), KIND_DATE  # type: ignore[attr-defined]
    if kind is datetime.timedelta:
        return str(value.total_seconds()), KIND_DATE  # type: ignore[attr-defined]
    return None, KIND_BLANK


def _chunk_frames(
    texts: list[list[str | None]], kinds: list[list[int]], names: list[str]
) -> tuple[pl.DataFrame, pl.DataFrame]:
    text_frame = pl.DataFrame(
        {
            name: pl.Series(column, dtype=pl.String)
            for name, column in zip(names, texts, strict=True)
        }
    )
    kind_frame = pl.DataFrame(
        {name: pl.Series(column, dtype=pl.UInt8) for name, column in zip(names, kinds, strict=True)}
    )
    return text_frame, kind_frame


def _convert(
    sheet: calamine.CalamineSheet, settings: IngestSettings
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Rows to text and kind codes, in chunks, so no second full copy of the sheet exists.

    A chunk is bounded in cells, not only in rows: 20,000 rows of a 1,000 column sheet
    would be 20 million cells in Python lists at once. The text written out is counted as
    it is made, and the sheet is refused when it passes the text cap. A number such as
    `1e300` is 301 characters written out in full, so the cap cannot be checked sooner.
    """
    if sheet.end is None or sheet.start is None:
        return pl.DataFrame(), pl.DataFrame()
    left = sheet.start[1]
    width = sheet.end[1] + 1
    names = grid_column_names(width)
    chunk_rows = max(1, min(settings.chunk_rows, settings.chunk_cells // width))
    text_cap = settings.max_text_mb * _MB
    written = 0
    text_parts: list[pl.DataFrame] = []
    kind_parts: list[pl.DataFrame] = []
    texts: list[list[str | None]] = [[] for _ in range(width)]
    kinds: list[list[int]] = [[] for _ in range(width)]
    in_chunk = 0
    seen = 0
    for row in sheet.iter_rows():
        seen += 1
        for position in range(left):
            texts[position].append(None)
            kinds[position].append(KIND_BLANK)
        for offset, value in enumerate(row):
            text, kind = _cell(value)
            if text is not None:
                written += len(text)
            texts[left + offset].append(text)
            kinds[left + offset].append(kind)
        if written > text_cap:
            raise EngineError(ErrorCode.WORKBOOK_TEXT_TOO_LARGE, limit_mb=settings.max_text_mb)
        for position in range(left + len(row), width):
            texts[position].append(None)
            kinds[position].append(KIND_BLANK)
        in_chunk += 1
        if in_chunk >= chunk_rows:
            text_frame, kind_frame = _chunk_frames(texts, kinds, names)
            text_parts.append(text_frame)
            kind_parts.append(kind_frame)
            texts = [[] for _ in range(width)]
            kinds = [[] for _ in range(width)]
            in_chunk = 0
    if in_chunk:
        text_frame, kind_frame = _chunk_frames(texts, kinds, names)
        text_parts.append(text_frame)
        kind_parts.append(kind_frame)
    # The reader starts at the first used row on some sheets. Rows above it are empty,
    # and they still count, because a source row is the row number a person sees.
    missing_top = sheet.end[0] + 1 - seen
    if missing_top > 0:
        text_frame, kind_frame = _chunk_frames(
            [[None] * missing_top for _ in range(width)],
            [[KIND_BLANK] * missing_top for _ in range(width)],
            names,
        )
        text_parts.insert(0, text_frame)
        kind_parts.insert(0, kind_frame)
    if not text_parts:
        return pl.DataFrame(), pl.DataFrame()
    return pl.concat(text_parts, rechunk=True), pl.concat(kind_parts, rechunk=True)


def _choose(
    sheets: list[_Sheet], sheet_name: str | None, sheet_index: int | None
) -> tuple[int, _Sheet]:
    """(1-based worksheet index, sheet). More than one worksheet needs an explicit choice."""
    if sheet_index is not None:
        if not 1 <= sheet_index <= len(sheets):
            raise EngineError(ErrorCode.SHEET_NOT_FOUND)
        return sheet_index, sheets[sheet_index - 1]
    if sheet_name is not None:
        for index, sheet in enumerate(sheets, start=1):
            if sheet.name == sheet_name:
                return index, sheet
        raise EngineError(ErrorCode.SHEET_NOT_FOUND)
    if len(sheets) > 1:
        raise EngineError(ErrorCode.SHEET_CHOICE_REQUIRED, sheets=len(sheets))
    return 1, sheets[0]


def read_xlsx_grid(
    data: bytes,
    settings: IngestSettings,
    *,
    sheet_name: str | None = None,
    sheet_index: int | None = None,
) -> XlsxGrid:
    # Order matters. The zip file and the parts the reader loads on opening are checked
    # first. Then the reader opens the workbook, which tells us the sheets. Then the
    # chosen sheet is scanned, and only then does the reader build its grid.
    guard = guard_workbook(data, settings)
    workbook, sheets = _open(data, guard)
    index, chosen = _choose(sheets, sheet_name, sheet_index)
    most_rows = settings.max_rows + settings.header_scan_rows + 1

    # The row cap, from the size the sheet declares. It costs 2 KB of reading.
    declared = _dimension_rows(data, chosen.position)
    if declared is not None and declared > most_rows:
        raise EngineError(ErrorCode.ROW_CAP_EXCEEDED, limit=settings.max_rows)
    # The declared size can be absent or wrong. The scan reads the cells themselves:
    # highest row, highest column, cell count, merged ranges, text taken from shared
    # strings. It refuses with the code of the first cap that is passed.
    guard.scan_sheet(chosen.position, settings)

    refusal: EngineError | None = None
    grid: XlsxGrid | None = None
    try:
        sheet = workbook.get_sheet_by_index(chosen.position)
        # The scan and the reader should agree. The reader's own grid is checked as well.
        if sheet.end is not None and sheet.end[0] + 1 > most_rows:
            raise EngineError(ErrorCode.ROW_CAP_EXCEEDED, limit=settings.max_rows)
        if sheet.end is not None and sheet.end[1] + 1 > settings.max_columns:
            raise EngineError(ErrorCode.TOO_MANY_COLUMNS, limit=settings.max_columns)
        if sheet.end is not None:
            grid_cells = (sheet.end[0] + 1) * (sheet.end[1] + 1)
            if grid_cells > settings.max_cells_xlsx:
                raise EngineError(ErrorCode.TOO_MANY_CELLS, limit=settings.max_cells_xlsx)
        frame, kinds = _convert(sheet, settings)
        merged = [(first[0], last[0]) for first, last in (sheet.merged_cell_ranges or [])]
        grid = XlsxGrid(frame, kinds, index, len(sheets), merged, chosen.name)
    except EngineError as error:
        refusal = error
    except Exception:
        refusal = None
    if grid is not None:
        return grid
    raise refusal if refusal is not None else EngineError(ErrorCode.WORKBOOK_UNREADABLE)
