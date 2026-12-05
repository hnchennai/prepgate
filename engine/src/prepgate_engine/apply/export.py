# SPDX-License-Identifier: Apache-2.0
"""The export step of Apply: the cleaned, masked dataset and the masked export.

What it writes, and nothing else:
- `dataset.parquet`: the masked frame, every column text. With `columns.json` it is the
  contract for every later step.
- `masked.csv` (the upload's delimiter and line ending, UTF-8) or `masked.xlsx` (one
  sheet, every cell written as text, so no leading zero and no long number is lost).
- `columns.json`, final: the draft of Inspect is replaced.

The export is a new file made from the masked frame. It is never an edited copy of the
upload: a copy could carry hidden sheets, comments or cached values nobody scanned.

Same rows, same columns, same order as the upload (spec AC 10). Title rows that ingest
left out stay out (D16). Unnamed columns of over-long CSV records stay, under their
`column_NNN` names (D23). A header that was hidden as unsafe is exported as its safe
name, never as the text the file had.

Formula escaping. A header or cell that starts with `=`, `+`, `-` or `@` gets a leading
apostrophe in the masked export, so a spreadsheet shows it as text. A plain signed
number is left alone. The count per column is in lineage. `dataset.parquet` is not
escaped: no spreadsheet opens it, and a later step must read the values as they are.

If anything fails while writing, the files this step wrote are removed again.
"""

import datetime
import io
import json
import logging
import re
import tempfile

import polars as pl
import xlsxwriter
from xlsxwriter.packager import Packager

from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.report import cell_kinds, ingest_report
from prepgate_engine.ingest.xlsx_reader import KIND_BOOLEAN, KIND_DATE, KIND_NUMBER
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.settings import load_ingest_settings

STEP_NAME = "export"
DATASET_NAME = "dataset.parquet"
COLUMNS_NAME = "columns.json"
MASKED_CSV_NAME = "masked.csv"
MASKED_XLSX_NAME = "masked.xlsx"
OP_ESCAPED = "export_formula_escaped"
OP_WRITTEN = "export_written"
ESCAPE_PREFIX = "'"
# A cell a spreadsheet may read as a formula. A plain signed number is not one.
FORMULA_START = r"^[=+\-@]"
SIGNED_NUMBER = r"^[+\-](?:[0-9]+|[0-9]{1,3}(?:,[0-9]{2,3})+)(?:\.[0-9]+)?$"
OP_AS_TEXT = "export_cells_written_as_text"
OP_STALE = "export_stale_temp_removed"
# The temporary name storage gives a file while it is written: `.masked.csv.<hex>.tmp`.
STALE_TEMP = re.compile(
    r"\.(?:masked\.csv|masked\.xlsx|dataset\.parquet|columns\.json)\.[0-9a-f]{16}\.tmp"
)
SHEET_NAME = "Sheet1"
MAX_SHEET_CHARS = 31
_SHEET_REFUSED = re.compile(r"[\[\]:*?/\\]")
_APP_NAME = re.compile(r"<Application>[^<]*</Application>|<AppVersion>[^<]*</AppVersion>")
FIXED_CREATED = datetime.datetime(2000, 1, 1, tzinfo=datetime.UTC)


def needs_escape(cell: pl.Expr) -> pl.Expr:
    return (cell.str.contains(FORMULA_START) & ~cell.str.contains(SIGNED_NUMBER)).fill_null(False)


def escaped_frame(frame: pl.DataFrame) -> tuple[pl.DataFrame, dict[str, int], int]:
    """The frame as the masked export writes it, the escaped cells per column, and the
    number of escaped headers. The frame handed in is not changed."""
    row = frame.select(
        [needs_escape(pl.col(name)).sum().alias(name) for name in frame.columns]
    ).row(0, named=True)
    counts = {name: int(count) for name, count in row.items() if count}
    out = frame.with_columns(
        [
            pl.when(needs_escape(pl.col(name)))
            .then(pl.concat_str([pl.lit(ESCAPE_PREFIX), pl.col(name)]))
            .otherwise(pl.col(name))
            .alias(name)
            for name in counts
        ]
    )
    heads = pl.DataFrame({"h": frame.columns}, schema={"h": pl.String})
    risky = heads.select(needs_escape(pl.col("h"))).to_series().to_list()
    renames = {
        name: ESCAPE_PREFIX + name for name, flag in zip(frame.columns, risky, strict=True) if flag
    }
    return out.rename(renames), counts, len(renames)


def csv_bytes(frame: pl.DataFrame, separator: str, line_ending: str) -> bytes:
    text = frame.write_csv(
        separator=separator, line_terminator=line_ending, quote_style="necessary", null_value=""
    )
    return text.encode("utf-8")


class _Packager(Packager):
    """The writer's own packager, with no application name in `docProps/app.xml`. The
    writer offers `_get_packager` so that a packager can be swapped in."""

    def _write_app_file(self) -> None:
        super()._write_app_file()
        part, name, _ = self.filenames[-1]
        if name != "docProps/app.xml" or not isinstance(part, str):
            raise EngineError(ErrorCode.SHAPE_CHANGED)
        with open(part, encoding="utf-8") as handle:
            text = handle.read()
        with open(part, "w", encoding="utf-8") as handle:
            handle.write(_APP_NAME.sub("", text))


class _Workbook(xlsxwriter.Workbook):
    def _get_packager(self) -> Packager:
        return _Packager()


def sheet_name_for(name: str | None) -> str:
    """The upload's sheet name when ingest found it safe and a workbook can hold it."""
    fits = (
        bool(name)
        and len(name or "") <= MAX_SHEET_CHARS
        and not _SHEET_REFUSED.search(name or "")
        and not (name or "").startswith("'")
        and not (name or "").endswith("'")
        and (name or "").lower() != "history"
    )
    return name if fits and name else SHEET_NAME


def xlsx_bytes(frame: pl.DataFrame, sheet_name: str = SHEET_NAME) -> bytes:
    """One sheet, a header row, every cell a text cell. Nothing becomes a formula, a
    number, a date or a link.

    Constant memory mode: rows are written in order and each row goes to a temporary
    file as soon as the next one starts, so memory does not grow with the cell count.
    The temporary files hold masked cells only. They live in a private folder that is
    removed when the workbook is done, whatever happens. Fixed document properties (a
    fixed created date, no author, no application name) make the bytes the same on
    every run."""
    buffer = io.BytesIO()
    with tempfile.TemporaryDirectory(prefix="prepgate-xlsx-") as folder:
        options = {
            "constant_memory": True,
            "tmpdir": folder,
            "strings_to_formulas": False,
            "strings_to_numbers": False,
            "strings_to_urls": False,
        }
        workbook = _Workbook(buffer, options)
        workbook.set_properties({"created": FIXED_CREATED})
        sheet = workbook.add_worksheet(sheet_name)
        for place, name in enumerate(frame.columns):
            sheet.write_string(0, place, name)
        # The writer takes one cell at a time, row by row. This loop writes, it
        # transforms nothing.
        for row, cells in enumerate(frame.iter_rows(), start=1):
            for place, cell in enumerate(cells):
                if cell is not None and cell != "":
                    sheet.write_string(row, place, cell)
        workbook.close()
    return buffer.getvalue()


def parquet_bytes(frame: pl.DataFrame) -> bytes:
    buffer = io.BytesIO()
    # No column statistics: a minimum or a maximum is a cell value in the file's footer.
    frame.write_parquet(buffer, statistics=False)
    return buffer.getvalue()


def _stored_types(ctx: RunContext, frame: pl.DataFrame) -> tuple[int, dict[str, int]] | None:
    """For a workbook upload: the cells the export writes as text that the upload stored
    as a number, a date or a boolean, and the rows that hold one. None for a CSV file."""
    kinds = cell_kinds(ctx)
    if kinds is None:
        return None
    filled = [
        (pl.col(name).is_not_null() & (pl.col(name) != "")).alias(name) for name in frame.columns
    ]
    shown = frame.select(filled)
    typed = {"number_cells": KIND_NUMBER, "date_cells": KIND_DATE, "boolean_cells": KIND_BOOLEAN}
    both = pl.concat(
        [kinds.frame.rename(lambda name: f"k~{name}"), shown.rename(lambda name: f"s~{name}")],
        how="horizontal",
    )
    exprs = [
        pl.sum_horizontal(
            [((pl.col(f"k~{name}") == code) & pl.col(f"s~{name}")) for name in frame.columns]
        )
        .sum()
        .alias(key)
        for key, code in typed.items()
    ]
    any_typed = pl.any_horizontal(
        [
            pl.col(f"k~{name}").is_in(list(typed.values())) & pl.col(f"s~{name}")
            for name in frame.columns
        ]
    )
    row = both.select([*exprs, any_typed.sum().alias("rows")]).row(0, named=True)
    counts = {key: int(row[key]) for key in typed}
    return int(row["rows"]), counts


class ExportStep:
    """Writes the dataset, the masked export and the final `columns.json`. What happens to
    the raw input file is the `raw_file` step's job (slice 5a, `raw_file.py`)."""

    name = STEP_NAME
    phase = Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        if ctx.frame is None:
            raise EngineError(ErrorCode.RAW_FILE_MISSING)
        # A write cut short before this run can leave a temporary file of an output
        # behind, and it may hold cells. Removed first. Any other file is left alone.
        stale = [key for key in ctx.storage.list() if STALE_TEMP.fullmatch(key)]
        for key in stale:
            ctx.storage.delete(key)
        if stale:
            ctx.lineage.emit(step=self.name, operation=OP_STALE, parameters={"files": len(stale)})
        frame = ctx.frame
        report = ingest_report(ctx)
        if frame.height != report.data_rows or frame.width != report.columns:
            raise EngineError(ErrorCode.SHAPE_CHANGED)
        out, escaped, headers = escaped_frame(frame)
        sheet: str | None = None
        if report.format == "csv":
            delimiters = load_ingest_settings(ctx.config).delimiters
            separator = delimiters.get(report.delimiter or "", ",")
            export_name = MASKED_CSV_NAME
            export = csv_bytes(out, separator, report.line_ending or "\n")
        else:
            sheet = sheet_name_for(report.sheet_name)
            export_name, export = MASKED_XLSX_NAME, xlsx_bytes(out, sheet)
        del out
        dataset = parquet_bytes(frame)

        for name, count in escaped.items():
            ctx.lineage.emit(
                step=self.name,
                operation=OP_ESCAPED,
                column=name,
                parameters={"prefix": "apostrophe", "starts": ["=", "+", "-", "@"]},
                rows_affected=count,
            )
        columns = json.dumps(ctx.columns_json(), sort_keys=True, indent=2) + "\n"
        written: list[str] = []
        done = False
        try:
            for key, data in ((DATASET_NAME, dataset), (export_name, export)):
                ctx.storage.write_bytes(key, data)
                written.append(key)
            # Last, and in one move: the draft of Inspect is there until this succeeds.
            ctx.storage.write_bytes(COLUMNS_NAME, columns.encode("utf-8"), overwrite=True)
            done = True
        finally:
            if not done:
                # Scenario 10: no partial masked file is left behind.
                for key in written:
                    ctx.storage.delete(key)
        # Only now: a failed write leaves no event that says the export was written.
        ctx.lineage.emit(
            step=self.name,
            operation=OP_WRITTEN,
            parameters={
                "format": report.format,
                "rows": frame.height,
                "columns": frame.width,
                "cells_escaped": sum(escaped.values()),
                "columns_with_escaped_cells": len(escaped),
                "headers_escaped": headers,
                "delimiter": report.delimiter,
                "encoding": "utf-8" if report.format == "csv" else None,
                "title_rows_left_out": report.preamble_rows,
                "columns_beyond_header": len(report.overflow_columns),
                "headers_as_safe_names": len(report.renamed_positions),
                "sheet_name_kept": None if sheet is None else sheet != SHEET_NAME,
            },
            rows_affected=frame.height,
        )
        as_text = _stored_types(ctx, frame)
        if as_text is not None:
            # Every cell of the masked workbook is text. A number, a date or a true or
            # false the upload stored as such changes stored type. Counted, once per run.
            rows, counts = as_text
            ctx.lineage.emit(
                step=self.name, operation=OP_AS_TEXT, parameters=counts, rows_affected=rows
            )
        log_event(
            LogEvent.EXPORT_WRITTEN,
            level=logging.INFO,
            rows=frame.height,
            columns=frame.width,
            cells_escaped=sum(escaped.values()),
        )
        return ctx
