# SPDX-License-Identifier: Apache-2.0
"""What ingest found, as typed records. The check engine and the PII steps read them.

Both live in memory only, in the working notes of the phase (`ctx.scratch`). They are
never written out as they are, and they are gone when the phase ends. Read them through
`ingest_report` and `cell_kinds`, never through the notes themselves.

The report holds counts, positions, row numbers and names written in code. It never
holds header text or cell text. One exception: the name of the chosen worksheet, and only
when it passed the header cell rule, so the masked workbook can keep it.
"""

from dataclasses import dataclass, field

import polars as pl

from prepgate_engine.context import RunContext
from prepgate_engine.errors import EngineError, ErrorCode

INGEST_REPORT = "ingest_report"  # key in ctx.scratch. Use `ingest_report(ctx)` to read
CELL_KIND = "cell_kind"  # key in ctx.scratch. Use `cell_kinds(ctx)` to read


@dataclass(frozen=True)
class TotalRow:
    source_row: int
    basis: str  # "keyword" or "sum_row"


@dataclass(frozen=True)
class RaggedRows:
    """CSV records under the header with more or fewer fields than the header has."""

    count: int
    long: int
    short: int
    source_rows: list[int]
    truncated: bool


@dataclass(frozen=True)
class IngestReport:
    """Value-free facts about the file. Positions are 1-based. Rows are source rows."""

    format: str
    encoding: str | None
    encoding_basis: str | None
    bom: bool
    delimiter: str | None  # a delimiter name from config
    line_ending: str | None
    mixed_line_endings: bool
    sheet_index: int | None
    sheet_count: int
    other_sheets: int
    header_row: int
    data_start_row: int
    data_rows: int
    columns: int
    preamble_rows: int
    band_rows: int
    blank_headers: list[int]
    duplicate_headers: list[int]
    unsafe_headers: list[int]
    overflow_columns: list[int]
    raw_bytes: int
    raw_sha256: str
    empty_columns: list[int]
    blank_rows: int
    total_rows: list[TotalRow]
    ragged_rows: RaggedRows
    merged_ranges_header: int
    merged_ranges_data: int
    # Among `unsafe_headers`: hidden because the PII scanner found an ID in the cell.
    pii_headers: list[int] = field(default_factory=list)
    # XLSX only: the chosen sheet's name when it passed the header cell rule, else None.
    sheet_name: str | None = field(default=None, repr=False)
    # Among `ragged_rows`: the records that are also total rows. The row count of the
    # ragged records leaves them out (spec decision D29). Not written to the profile.
    ragged_total_rows: RaggedRows = field(default_factory=lambda: RaggedRows(0, 0, 0, [], False))

    @property
    def renamed_positions(self) -> frozenset[int]:
        """Columns whose header text is not shown: they carry a position name."""
        return frozenset((*self.blank_headers, *self.unsafe_headers, *self.overflow_columns))


@dataclass(frozen=True)
class CellKinds:
    """XLSX only: the stored kind of every data cell, as the codes of `KIND_NAMES`.

    Same shape and column names as the data frame. repr=False: a frame prints its cells.
    """

    frame: pl.DataFrame = field(repr=False)


def store_ingest_report(ctx: RunContext, report: IngestReport) -> None:
    ctx.scratch[INGEST_REPORT] = report


def store_cell_kinds(ctx: RunContext, kinds: CellKinds) -> None:
    ctx.scratch[CELL_KIND] = kinds


def ingest_report(ctx: RunContext) -> IngestReport:
    """The report of this phase's ingest. An engine error when ingest has not run."""
    report = ctx.scratch.get(INGEST_REPORT)
    if not isinstance(report, IngestReport):
        raise EngineError(ErrorCode.RAW_FILE_MISSING)
    return report


def cell_kinds(ctx: RunContext) -> CellKinds | None:
    """The stored kinds of this phase's XLSX cells. None for a CSV file."""
    kinds = ctx.scratch.get(CELL_KIND)
    return kinds if isinstance(kinds, CellKinds) else None
