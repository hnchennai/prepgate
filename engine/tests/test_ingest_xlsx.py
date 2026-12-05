# SPDX-License-Identifier: Apache-2.0
"""XLSX ingest through python-calamine. Spec AC 1 and 2, scenario 3.

Workbooks are built in the test with xlsxwriter (a dev dependency through `synth`).
"""

import csv
import datetime
import io
from collections import Counter
from pathlib import Path

import polars as pl
import pytest
import xlsxwriter

from helpers import AS_OF, config_with, ingest_context, read_manifest
from prepgate_engine.context import RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.step import IngestStep, cell_kinds, ingest_report
from prepgate_engine.ingest.xlsx_reader import KIND_NAMES, _dimension_rows, list_sheets
from prepgate_engine.run_inputs import RunInputs
from prepgate_engine.settings import INGEST_FILE, load_ingest_settings, load_parsing_settings


def workbook(build: object, sheets: tuple[str, ...] = ("loans",)) -> bytes:
    buffer = io.BytesIO()
    book = xlsxwriter.Workbook(buffer, {"in_memory": True})
    made = [book.add_worksheet(name) for name in sheets]
    build(book, *made)  # type: ignore[operator]
    book.close()
    return buffer.getvalue()


def mixed_cells(book: xlsxwriter.Workbook, sheet: object) -> None:
    day = book.add_format({"num_format": "dd-mm-yyyy"})
    stamp = book.add_format({"num_format": "dd-mm-yyyy hh:mm"})
    headers = ["loan_id", "uid", "rate", "flag", "disb_dt", "stamp", "calc", "broken", "note"]
    for position, header in enumerate(headers):
        sheet.write_string(0, position, header)  # type: ignore[attr-defined]
    sheet.write_string(1, 0, "0012")  # type: ignore[attr-defined]
    sheet.write_number(1, 1, 412345678901)  # type: ignore[attr-defined]
    sheet.write_number(1, 2, 12.5)  # type: ignore[attr-defined]
    sheet.write_boolean(1, 3, True)  # type: ignore[attr-defined]
    sheet.write_datetime(1, 4, datetime.date(2026, 10, 31), day)  # type: ignore[attr-defined]
    sheet.write_datetime(1, 5, datetime.datetime(2026, 10, 31, 9, 30), stamp)  # type: ignore[attr-defined]
    sheet.write_formula(1, 6, "=1+1", None, 2)  # type: ignore[attr-defined]
    sheet.write_formula(1, 7, "=1/0", None, "#DIV/0!")  # type: ignore[attr-defined]
    sheet.write_string(2, 0, "0013")  # type: ignore[attr-defined]
    sheet.write_number(2, 1, 1.23456789012345e17)  # type: ignore[attr-defined]
    sheet.write_number(2, 2, 0.0000001)  # type: ignore[attr-defined]
    sheet.write_string(2, 8, " kept as typed ")  # type: ignore[attr-defined]


def load(tmp_path: Path, source: Path | bytes, **kwargs: object) -> RunContext:
    if isinstance(source, bytes):
        kwargs.setdefault("name", "book.xlsx")
    return IngestStep().run(ingest_context(tmp_path, source, **kwargs))  # type: ignore[arg-type]


def refused(tmp_path: Path, source: Path | bytes, **kwargs: object) -> EngineError:
    with pytest.raises(EngineError) as caught:
        load(tmp_path, source, **kwargs)
    return caught.value


def test_xlsx_single_sheet_reads_as_text_with_cell_kinds(tmp_path: Path) -> None:
    ctx = load(tmp_path, workbook(mixed_cells))
    assert ctx.frame is not None
    assert set(ctx.frame.dtypes) == {pl.String}
    first, second = ctx.frame.rows()
    assert first == (
        "0012",
        "412345678901",
        "12.5",
        "TRUE",
        "2026-10-31",
        "2026-10-31T09:30:00",
        "2",
        None,
        None,
    )
    assert second[8] == " kept as typed "
    stored = cell_kinds(ctx)
    assert stored is not None
    kinds = stored.frame
    assert kinds.columns == ctx.frame.columns and kinds.height == ctx.frame.height
    assert set(kinds.dtypes) == {pl.UInt8}
    names = [KIND_NAMES[code] for code in kinds.row(0)]
    assert names == [
        "text",
        "number",
        "number",
        "boolean",
        "date",
        "date",
        "number",
        "blank",
        "blank",
    ]
    facts = ingest_report(ctx)
    assert (facts.format, facts.sheet_index, facts.other_sheets) == ("xlsx", 1, 0)
    assert facts.encoding is None and facts.delimiter is None


def test_xlsx_numeric_id_cells_render_as_stored_digits_not_scientific(tmp_path: Path) -> None:
    """The stored number is written out in full. It is not repaired and not rounded again."""
    ctx = load(tmp_path, workbook(mixed_cells))
    assert ctx.frame is not None
    assert ctx.frame["uid"].to_list() == ["412345678901", "123456789012345000"]
    assert ctx.frame["rate"].to_list() == ["12.5", "0.0000001"]


def test_xlsx_and_csv_of_the_same_tape_load_to_the_same_frame(ci_dir: Path, tmp_path: Path) -> None:
    """AC 1: the XLSX path and the CSV path give one logical frame."""
    source = ci_dir / "clean_small_utf8.csv"
    with source.open(encoding="utf-8", newline="") as handle:
        records = list(csv.reader(handle))

    def as_text(book: xlsxwriter.Workbook, sheet: object) -> None:
        for row, record in enumerate(records):
            for column, cell in enumerate(record):
                if cell != "":
                    sheet.write_string(row, column, cell)  # type: ignore[attr-defined]

    from_csv = load(tmp_path / "csv", source).frame
    from_xlsx = load(tmp_path / "xlsx", workbook(as_text)).frame
    assert from_csv is not None and from_xlsx is not None
    assert from_xlsx.columns == from_csv.columns
    assert from_xlsx.equals(from_csv)


def two_sheets(book: xlsxwriter.Workbook, first: object, second: object) -> None:
    for sheet, value in ((first, "A-1"), (second, "B-1")):
        sheet.write_string(0, 0, "loan_id")  # type: ignore[attr-defined]
        sheet.write_string(0, 1, "note")  # type: ignore[attr-defined]
        sheet.write_string(1, 0, value)  # type: ignore[attr-defined]
        sheet.write_string(1, 1, "x")  # type: ignore[attr-defined]


def test_xlsx_multi_sheet_without_choice_asks_for_sheet(tmp_path: Path, ci_dir: Path) -> None:
    error = refused(tmp_path / "a", workbook(two_sheets, ("first", "second")))
    assert error.code is ErrorCode.SHEET_CHOICE_REQUIRED
    assert error.params == {"sheets": 2}
    assert refused(tmp_path / "b", ci_dir / "messy_layout.xlsx").code is (
        ErrorCode.SHEET_CHOICE_REQUIRED
    )


def test_xlsx_chosen_sheet_by_index_and_by_name(tmp_path: Path) -> None:
    data = workbook(two_sheets, ("first", "second"))
    by_index = load(tmp_path / "a", data, inputs=RunInputs(as_of_date=AS_OF, sheet_index=2))
    by_name = load(tmp_path / "b", data, inputs=RunInputs(as_of_date=AS_OF, sheet_name="first"))
    assert by_index.frame is not None and by_name.frame is not None
    assert by_index.frame["loan_id"].to_list() == ["B-1"]
    assert by_name.frame["loan_id"].to_list() == ["A-1"]
    assert ingest_report(by_index).other_sheets == 1
    for inputs in (
        RunInputs(as_of_date=AS_OF, sheet_index=3),
        RunInputs(as_of_date=AS_OF, sheet_name="third"),
    ):
        assert refused(tmp_path / "c", data, inputs=inputs).code is ErrorCode.SHEET_NOT_FOUND


def test_sheet_list_skips_chart_sheets_and_hides_unsafe_names(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    book = xlsxwriter.Workbook(buffer, {"in_memory": True})
    book.add_worksheet("loans").write_string(0, 0, "loan_id")
    book.add_chartsheet("chart")
    book.add_worksheet("9000000001 notes").hide()
    book.close()
    from helpers import REPO_CONFIG
    from prepgate_engine.config import load_config

    config = load_config(REPO_CONFIG)
    sheets = list_sheets(
        buffer.getvalue(), load_ingest_settings(config), load_parsing_settings(config)
    )
    assert [(s.index, s.name, s.name_shown, s.visible) for s in sheets] == [
        (1, "loans", True, True),
        (2, "sheet_2", False, False),
    ]


def test_xlsx_row_cap_and_unpacked_size_guard(tmp_path: Path) -> None:
    def many_rows(book: xlsxwriter.Workbook, sheet: object) -> None:
        sheet.write_string(0, 0, "loan_id")  # type: ignore[attr-defined]
        sheet.write_string(0, 1, "note")  # type: ignore[attr-defined]
        for row in range(1, 60):
            sheet.write_string(row, 0, f"L-{row}")  # type: ignore[attr-defined]
            sheet.write_string(row, 1, "x")  # type: ignore[attr-defined]

    data = workbook(many_rows)
    # The size the sheet declares in its first bytes is what refuses it before the parse.
    assert _dimension_rows(data, 0) == 60
    assert _dimension_rows(b"not a zip", 0) is None, "a missing hint is not an error"
    rows = config_with(
        tmp_path / "rows",
        {
            INGEST_FILE: [
                ("max_rows: 500000", "max_rows: 10"),
                ("header_scan_rows: 30", "header_scan_rows: 3"),
            ]
        },
    )
    error = refused(tmp_path / "a", data, config_dir=rows)
    assert error.code is ErrorCode.ROW_CAP_EXCEEDED and error.params == {"limit": 10}

    exact = config_with(tmp_path / "exact", {INGEST_FILE: [("max_rows: 500000", "max_rows: 58")]})
    assert refused(tmp_path / "b", data, config_dir=exact).code is ErrorCode.ROW_CAP_EXCEEDED
    fits = config_with(tmp_path / "fits", {INGEST_FILE: [("max_rows: 500000", "max_rows: 59")]})
    assert load(tmp_path / "c", data, config_dir=fits).frame is not None

    def compressible(book: xlsxwriter.Workbook, sheet: object) -> None:
        sheet.write_string(0, 0, "loan_id")  # type: ignore[attr-defined]
        for row in range(1, 40000):
            sheet.write_number(row, 0, 7)  # type: ignore[attr-defined]

    unpacked = config_with(
        tmp_path / "unpacked", {INGEST_FILE: [("max_unpacked_mb: 512", "max_unpacked_mb: 1")]}
    )
    error = refused(tmp_path / "d", workbook(compressible), config_dir=unpacked)
    assert error.code is ErrorCode.WORKBOOK_UNPACKED_TOO_LARGE and error.params == {"limit_mb": 1}


def test_calamine_failure_is_refused_without_its_message(tmp_path: Path) -> None:
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("xl/workbook.xml", "<workbook><sheets><sheet name='MARKER-SHEET'")
    error = refused(tmp_path, buffer.getvalue())
    assert error.code is ErrorCode.WORKBOOK_UNREADABLE
    assert "MARKER" not in str(error) and error.__context__ is None


@pytest.mark.slow
def test_scenario_3_numeric_aadhaar_cells_are_visible_as_stored_kind_evidence(
    demo_dir: Path, tmp_path: Path
) -> None:
    """Spec scenario 3, ingest side: 1,800 Aadhaar cells stored as numbers, nothing repaired."""
    source = demo_dir / "psb_mis_extract.xlsx"
    manifest = read_manifest(source)
    ctx = load(tmp_path, source)
    assert ctx.frame is not None
    stored = cell_kinds(ctx)
    assert stored is not None
    kinds = stored.frame
    assert ctx.frame.height == manifest["file"]["data_rows"] == 20000
    aadhaar = next(c for c in manifest["columns"] if c["role"] == "aadhaar")
    for column in manifest["columns"]:
        name = ctx.frame.columns[column["position"] - 1]
        seen = Counter(KIND_NAMES[code] for code in kinds[name].to_list())
        stored = column["stored"]
        assert seen["number"] == stored["number"], column["position"]
        assert seen["date"] == stored["date"], column["position"]
        assert seen["text"] == stored["text"], column["position"]
    name = ctx.frame.columns[aadhaar["position"] - 1]
    numeric = ctx.frame.filter(kinds[name] == 2)[name]
    assert numeric.len() == 1800 == aadhaar["damaged"]["numeric_stored"]
    assert numeric.str.contains(r"^\d{12}$").all(), "stored digits, written out in full"
