# SPDX-License-Identifier: Apache-2.0
"""The ingest step: raw file in, one all-text frame out, a lineage event per column.

Order of work: the size cap from the adapter, a bounded read, sniff the container,
parse to a raw grid, find the header and the layout, name the columns safely, cut the
grid into header and data. Nothing is written to disk. The raw bytes are dropped as
soon as the frame exists.

Rows that are not loan records (the one place this policy lives):
- Title and band rows above the header are layout. With `preamble_policy: leave_out`
  they are not loaded, and a lineage event records how many. With `refuse` the file
  is refused.
- Total rows at the foot stay in the dataset. They are flagged in the ingest report
  for the structure check of a later slice.
"""

import hashlib
import logging

import polars as pl

from prepgate_engine.context import ColumnMeta, Phase, RawFile, RunContext, inspect_fingerprint
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.csv_reader import read_csv_grid
from prepgate_engine.ingest.report import (
    CELL_KIND,
    INGEST_REPORT,
    CellKinds,
    IngestReport,
    cell_kinds,
    ingest_report,
    store_cell_kinds,
    store_ingest_report,
)
from prepgate_engine.ingest.safety import is_safe_label
from prepgate_engine.ingest.sniff import Container, sniff
from prepgate_engine.ingest.structure import Layout, describe_data, find_layout
from prepgate_engine.ingest.xlsx_reader import read_xlsx_grid
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.pii.headers import header_scan
from prepgate_engine.pii.text_scanner import NativeScanner
from prepgate_engine.roles import header_vocabulary
from prepgate_engine.settings import (
    IngestSettings,
    load_dictionary,
    load_ingest_settings,
    load_parsing_settings,
)

STEP_NAME = "ingest"
FILE_LOADED = "file_loaded"
COLUMN_LOADED = "column_loaded"
PREAMBLE_LEFT_OUT = "preamble_rows_left_out"
__all__ = [
    "CELL_KIND",
    "COLUMN_LOADED",
    "FILE_LOADED",
    "INGEST_REPORT",
    "PREAMBLE_LEFT_OUT",
    "STEP_NAME",
    "CellKinds",
    "IngestReport",
    "IngestStep",
    "cell_kinds",
    "ingest_report",
    "read_raw",
]
_MB = 1024 * 1024
_READ_CHUNK = 1024 * 1024


def read_raw(raw: RawFile, settings: IngestSettings) -> tuple[bytes, str]:
    """The raw bytes and their SHA-256. At most the cap plus one byte is ever read."""
    storage, key = raw.storage, raw.key
    limit_mb = max(1, settings.max_bytes // _MB)
    size = storage.size(key)
    if size > settings.max_bytes:
        raise EngineError(ErrorCode.FILE_TOO_LARGE, size_mb=-(-size // _MB), limit_mb=limit_mb)
    digest = hashlib.sha256()
    parts: list[bytes] = []
    total = 0
    with storage.open_read(key) as handle:
        while total <= settings.max_bytes:
            chunk = handle.read(min(_READ_CHUNK, settings.max_bytes + 1 - total))
            if not chunk:
                break
            parts.append(chunk)
            digest.update(chunk)
            total += len(chunk)
    if total > settings.max_bytes:
        # The adapter's size was wrong, or the file grew. The cap still holds.
        raise EngineError(ErrorCode.FILE_TOO_LARGE, size_mb=-(-total // _MB), limit_mb=limit_mb)
    if total == 0:
        raise EngineError(ErrorCode.FILE_EMPTY)
    return b"".join(parts), digest.hexdigest()


class IngestStep:
    """Runs first in Inspect, and first again in Apply. The engine keeps no working copy
    of raw values between phases, so Apply reads the raw file itself."""

    name = STEP_NAME

    def __init__(self, phase: Phase = Phase.INSPECT) -> None:
        self.phase = phase

    def run(self, ctx: RunContext) -> RunContext:
        if ctx.raw is None:
            raise EngineError(ErrorCode.RAW_FILE_MISSING)
        settings = load_ingest_settings(ctx.config)
        parsing = load_parsing_settings(ctx.config)
        inputs = ctx.run_inputs

        data, sha256 = read_raw(ctx.raw, settings)
        ctx.fingerprint = inspect_fingerprint(sha256, ctx.config.config_hashes)
        size_bytes = len(data)
        container = sniff(data, max_zip_entries=settings.max_zip_entries)
        facts: dict[str, object] = {
            "format": container.value,
            "encoding": None,
            "encoding_basis": None,
            "bom": False,
            "delimiter": None,
            "line_ending": None,
            "mixed_line_endings": False,
            "sheet_index": None,
            "sheet_count": 0,
            "other_sheets": 0,
        }
        field_counts: list[int] | None = None
        merged: list[tuple[int, int]] = []
        kinds: pl.DataFrame | None = None
        sheet_name = ""
        if container is Container.CSV:
            csv_grid = read_csv_grid(data, settings, delimiter_name=inputs.delimiter)
            grid = csv_grid.frame
            field_counts = csv_grid.field_counts
            facts.update(
                encoding=csv_grid.encoding,
                encoding_basis=csv_grid.encoding_basis,
                bom=csv_grid.bom,
                delimiter=csv_grid.delimiter_name,
                line_ending=csv_grid.line_ending,
                mixed_line_endings=csv_grid.mixed_line_endings,
            )
        else:
            xlsx_grid = read_xlsx_grid(
                data, settings, sheet_name=inputs.sheet_name, sheet_index=inputs.sheet_index
            )
            grid, kinds, merged = xlsx_grid.frame, xlsx_grid.kinds, xlsx_grid.merged_ranges
            facts.update(
                sheet_index=xlsx_grid.sheet_index,
                sheet_count=xlsx_grid.sheet_count,
                other_sheets=xlsx_grid.sheet_count - 1,
            )
            sheet_name = xlsx_grid.sheet_name
        del data  # the raw bytes are not needed once the grid exists
        # Header text is file content. The PII scanner reads every header cell before it
        # is used as a name anywhere, lineage included. A sheet name passes the same rule.
        carries_pii = header_scan(NativeScanner(load_recognisers(ctx.config)))
        if container is not Container.CSV:
            shown = " ".join(sheet_name.split())
            safe = (
                bool(shown)
                and shown == sheet_name
                and is_safe_label(shown, settings, parsing)
                and not carries_pii(shown)
            )
            facts["sheet_name"] = sheet_name if safe else None

        layout = find_layout(
            grid,
            settings,
            parsing,
            header_vocabulary(load_dictionary(ctx.config)),
            field_counts=field_counts,
            forced_header_row=inputs.header_row,
            carries_pii=carries_pii,
        )
        if layout.preamble_rows and settings.preamble_policy == "refuse":
            raise EngineError(ErrorCode.PREAMBLE_REFUSED, rows=layout.preamble_rows)
        data_rows = grid.height - layout.header_row
        if data_rows > settings.max_rows:
            raise EngineError(ErrorCode.ROW_CAP_EXCEEDED, limit=settings.max_rows)
        if data_rows <= 0:
            raise EngineError(ErrorCode.NO_DATA_ROWS)
        if inputs.outcome_column is not None and inputs.outcome_column not in layout.names:
            raise EngineError(ErrorCode.OUTCOME_COLUMN_NOT_FOUND)
        if ctx.reviewed is not None and not ctx.reviewed.names <= set(layout.names):
            raise EngineError(ErrorCode.REVIEWED_COLUMN_NOT_FOUND)

        renames = dict(zip(grid.columns, layout.names, strict=True))
        frame = grid.slice(layout.header_row).rename(renames)
        del grid
        facts.update(
            header_row=layout.header_row,
            data_start_row=layout.header_row + 1,
            data_rows=data_rows,
            columns=frame.width,
            preamble_rows=layout.preamble_rows,
            band_rows=layout.band_rows,
            blank_headers=layout.blank_headers,
            duplicate_headers=layout.duplicate_headers,
            unsafe_headers=layout.unsafe_headers,
            pii_headers=layout.pii_headers,
            overflow_columns=layout.overflow_columns,
            raw_bytes=size_bytes,
            raw_sha256=sha256,
        )
        facts.update(
            describe_data(
                frame, layout, settings, parsing, field_counts=field_counts, merged_ranges=merged
            )
        )

        ctx.frame = frame
        ctx.columns = {
            name: ColumnMeta(position=position, outcome=name == inputs.outcome_column)
            for position, name in enumerate(layout.names, start=1)
        }
        store_ingest_report(ctx, IngestReport(**facts))  # type: ignore[arg-type]
        if kinds is not None:
            store_cell_kinds(ctx, CellKinds(kinds.slice(layout.header_row).rename(renames)))

        ctx.lineage.emit(
            step=self.name,
            operation=FILE_LOADED,
            parameters={
                "format": container.value,
                "encoding": facts["encoding"],  # type: ignore[dict-item]
                "delimiter": facts["delimiter"],  # type: ignore[dict-item]
                "sheet_index": facts["sheet_index"],  # type: ignore[dict-item]
                "header_row": layout.header_row,
                "data_start_row": layout.header_row + 1,
                "data_rows": data_rows,
                "column_count": frame.width,
                "sha256": sha256,
                "size_bytes": size_bytes,
            },
            rows_affected=data_rows,
        )
        ctx.lineage.emit(
            step=self.name,
            operation=PREAMBLE_LEFT_OUT,
            parameters={"policy": settings.preamble_policy, "rows": layout.preamble_rows},
            rows_affected=layout.preamble_rows,
        )
        self._emit_columns(ctx, layout, data_rows)
        log_event(
            LogEvent.FILE_LOADED,
            level=logging.INFO,
            rows=data_rows,
            columns=frame.width,
            preamble_rows=layout.preamble_rows,
        )
        return ctx

    def _emit_columns(self, ctx: RunContext, layout: Layout, data_rows: int) -> None:
        """Loading the frame adds every column, so every column gets its own event."""
        for position, name in enumerate(layout.names, start=1):
            parameters: dict[str, int | str] = {"position": position}
            if position in layout.renamed:
                parameters["renamed_because"] = layout.renamed[position]
            ctx.lineage.emit(
                step=self.name,
                operation=COLUMN_LOADED,
                column=name,
                parameters=parameters,
                rows_affected=data_rows,
            )
