# SPDX-License-Identifier: Apache-2.0
"""Write a tape as CSV or XLSX. Nothing here depends on the clock or the machine."""

import csv
import io
from datetime import datetime
from pathlib import Path

import xlsxwriter

from prepgate_synth.manifest import stored_kind
from prepgate_synth.tape import Tape

FIXED_CREATED = datetime(2026, 10, 31, 0, 0, 0)
PYTHON_CODEC = {"utf-8": "utf-8", "windows-1252": "cp1252"}


def write_csv(tape: Tape, path: Path) -> None:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=tape.delimiter, lineterminator="\r\n")
    writer.writerow([c.header for c in tape.columns])
    if tape.ragged:
        for r, row in enumerate(tape.cells):
            shape = tape.ragged.get(r)
            if shape == "short":
                writer.writerow(row[:-1])
            elif shape == "long":
                writer.writerow([*row, ""])
            else:
                writer.writerow(row)
    else:
        writer.writerows(tape.cells)
    data = buffer.getvalue().encode(PYTHON_CODEC[tape.encoding])
    path.write_bytes((b"\xef\xbb\xbf" if tape.bom else b"") + data)


def write_xlsx(tape: Tape, path: Path) -> None:
    book = xlsxwriter.Workbook(
        str(path),
        {"in_memory": True, "strings_to_numbers": False, "strings_to_formulas": False},
    )
    book.set_properties(
        {"title": "Synthetic loan tape", "author": "prepgate-synth", "created": FIXED_CREATED}
    )
    sheet = book.add_worksheet(tape.sheet_name)
    date_style = book.add_format({"num_format": "dd-mm-yyyy"})
    band_style = book.add_format({"bold": True})
    for r, row in enumerate(tape.preamble):
        for c, text in enumerate(row):
            if text:
                sheet.write_string(r, c, text)
    for first_row, first_col, last_row, last_col, text in tape.merges:
        sheet.merge_range(first_row, first_col, last_row, last_col, text, band_style)
    top = len(tape.preamble)
    for c, column in enumerate(tape.columns):
        if column.header:
            sheet.write_string(top, c, column.header)
    for r, row in enumerate(tape.cells):
        y = top + 1 + r
        for c, text in enumerate(row):
            kind = stored_kind(tape, r, c)
            if kind == "blank":
                continue
            if kind == "text":
                sheet.write_string(y, c, text)
            elif kind == "date":
                d = tape.dates[c][r]
                sheet.write_datetime(y, c, datetime(d.year, d.month, d.day), date_style)
            elif c in tape.nums and tape.nums[c][r] is not None:
                value = tape.nums[c][r]
                sheet.write_number(y, c, value // 100 if value % 100 == 0 else value / 100)
            else:
                sheet.write_number(y, c, int(text))
    for name, rows in tape.other_sheets:
        extra = book.add_worksheet(name)
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                if text:
                    extra.write_string(r, c, text)
    book.close()
