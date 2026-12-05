# SPDX-License-Identifier: Apache-2.0
"""CSV to an all-text grid. No header is assumed here. Structure analysis finds it.

Order of work: choose the encoding, choose the delimiter, pre-scan with the standard
`csv` module (record count, field counts, the row and column caps), then let Polars
parse every field as text. The two parsers must agree on the number of records, or the
file is refused. No exception text is ever read here: Polars quotes cells in it.
"""

import csv
import io
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass

import polars as pl

from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.sniff import UTF8_BOM, choose_encoding
from prepgate_engine.settings import IngestSettings


@dataclass(frozen=True)
class CsvGrid:
    frame: pl.DataFrame  # columns c001, c002, ... all text, one row per record
    encoding: str
    encoding_basis: str
    bom: bool
    delimiter_name: str
    line_ending: str | None
    mixed_line_endings: bool
    field_counts: list[int]  # fields per record, as the pre-scan counted them


def grid_column_names(width: int) -> list[str]:
    return [f"c{position:03d}" for position in range(1, width + 1)]


def _records(body: bytes, encoding: str, delimiter: str) -> Iterator[list[str]]:
    """Stream records with the standard parser. Memory use does not grow with the file."""
    text = io.TextIOWrapper(io.BytesIO(body), encoding=encoding, errors="strict", newline="")
    return csv.reader(text, delimiter=delimiter, quotechar='"', doublequote=True, strict=False)


def _choose_delimiter(body: bytes, encoding: str, settings: IngestSettings) -> str:
    """The candidate with more than one field, the steadiest field count, then the widest.

    Ties go to the earlier candidate in config. One field under every candidate means a
    one-column file, read with the first candidate.
    """
    best_name = next(iter(settings.delimiters))
    best_score = (0.0, 0)
    for name, char in settings.delimiters.items():
        counts: list[int] = []
        for record in _records(body, encoding, char):
            if record:
                counts.append(len(record))
            if len(counts) >= settings.sniff_records:
                break
        if not counts:
            continue
        width, hits = Counter(counts).most_common(1)[0]
        if width < 2:
            continue
        score = (hits / len(counts), width)
        if score > best_score:
            best_name, best_score = name, score
    return best_name


def _prescan(body: bytes, encoding: str, delimiter: str, settings: IngestSettings) -> list[int]:
    """Field count of every record. Stops with a refusal once a cap is passed.

    The cell cap is on the grid Polars would build: records times the widest record. One
    record of 1,000 fields in a file of 500,000 short ones is a grid of 500 million cells.
    """
    most_records = settings.max_rows + settings.header_scan_rows + 1
    counts: list[int] = []
    widest = 0
    for record in _records(body, encoding, delimiter):
        if len(counts) >= most_records:
            raise EngineError(ErrorCode.ROW_CAP_EXCEEDED, limit=settings.max_rows)
        if len(record) > settings.max_columns:
            raise EngineError(ErrorCode.TOO_MANY_COLUMNS, limit=settings.max_columns)
        counts.append(len(record))
        widest = max(widest, len(record))
        if len(counts) * widest > settings.max_cells_csv:
            raise EngineError(ErrorCode.TOO_MANY_CELLS, limit=settings.max_cells_csv)
    return counts


def _line_ending(body: bytes) -> tuple[str | None, bool]:
    crlf = body.count(b"\r\n")
    lone_lf = body.count(b"\n") - crlf
    if crlf and lone_lf:
        return ("\r\n" if crlf >= lone_lf else "\n"), True
    if crlf:
        return "\r\n", False
    return ("\n" if lone_lf else None), False


def _parse(body: bytes, delimiter: str, width: int) -> pl.DataFrame:
    """Polars reads every field as text under a header line of our own.

    Why our own header: with it, a short record is padded with nulls and a long record
    fits. Without it Polars raises on a long record, or drops the extra fields.
    """
    header = delimiter.join(grid_column_names(width)).encode("ascii") + b"\n"
    frame = pl.read_csv(
        header + body,
        has_header=True,
        separator=delimiter,
        quote_char='"',
        infer_schema=False,
        encoding="utf8",
        truncate_ragged_lines=False,
    )
    # An empty quoted field and an empty field are the same thing to a reader: no value.
    return frame.with_columns(
        pl.when(pl.all().str.len_bytes() == 0).then(None).otherwise(pl.all()).name.keep()
    )


def read_csv_grid(
    data: bytes, settings: IngestSettings, *, delimiter_name: str | None = None
) -> CsvGrid:
    encoding, bom, basis = choose_encoding(data, settings)
    body = data[len(UTF8_BOM) :] if bom else data

    refusal: EngineError | None = None
    grid: CsvGrid | None = None
    try:
        name = delimiter_name or _choose_delimiter(body, encoding, settings)
        delimiter = settings.delimiters[name]
        counts = _prescan(body, encoding, delimiter, settings)
        width = max(counts, default=0)
        line_ending, mixed = _line_ending(body)
        if width == 0:
            frame = pl.DataFrame()
        else:
            if encoding != "utf-8":
                # Polars reads UTF-8 only. The decode was already proven to succeed.
                body = body.decode(encoding, errors="strict").encode("utf-8")
            frame = _parse(body, delimiter, width)
            if frame.height != len(counts) or frame.width != width:
                # The two parsers split the file differently. Rows may be merged or cut.
                raise EngineError(ErrorCode.CSV_UNREADABLE)
        grid = CsvGrid(frame, encoding, basis, bom, name, line_ending, mixed, counts)
    except EngineError as error:
        refusal = error
    except Exception:
        # csv.Error, a Polars error, a decode error: the text of any of them may quote cells.
        refusal = None
    if grid is not None:
        return grid
    # Raised out here, so the error that was caught is not chained to the new one.
    raise refusal if refusal is not None else EngineError(ErrorCode.CSV_UNREADABLE)
