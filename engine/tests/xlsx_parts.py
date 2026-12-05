# SPDX-License-Identifier: Apache-2.0
"""Workbooks written part by part with `zipfile`, for the guard tests. Synthetic only.

A part is given as chunks of bytes and streamed into the zip, so a part of 1,000 MB
that packs to 1 MB is never held in memory. The headers hold dictionary words, so a
workbook made here passes the header rules when its numbers are within the caps.
"""

import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_DOC = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "application/vnd.openxmlformats-package"
_SHEET_ML = "application/vnd.openxmlformats-officedocument.spreadsheetml"
CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    f'<Default Extension="rels" ContentType="{_PACKAGE}.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    f'<Override PartName="/xl/workbook.xml" ContentType="{_SHEET_ML}.sheet.main+xml"/>'
    "</Types>"
).encode()
ROOT_RELS = (
    f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{_RELS}">'
    f'<Relationship Id="rId1" Type="{_DOC}/officeDocument" Target="xl/workbook.xml"/>'
    "</Relationships>"
).encode()
WORKBOOK = (
    f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="{_MAIN}" xmlns:r="{_DOC}">'
    '<sheets><sheet name="loans" sheetId="1" r:id="rId1"/></sheets></workbook>'
).encode()
WORKBOOK_RELS = (
    f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{_RELS}">'
    f'<Relationship Id="rId1" Type="{_DOC}/worksheet" Target="worksheets/sheet1.xml"/>'
    f'<Relationship Id="rId2" Type="{_DOC}/sharedStrings" Target="sharedStrings.xml"/>'
    "</Relationships>"
).encode()
SHEET_HEAD = (
    f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="{_MAIN}"><sheetData>'.encode()
)
SHEET_TAIL = b"</worksheet>"
STRINGS_HEAD = f'<?xml version="1.0" encoding="UTF-8"?><sst xmlns="{_MAIN}">'.encode()
STRINGS_TAIL = b"</sst>"
SHEET_PART = "xl/worksheets/sheet1.xml"
STRINGS_PART = "xl/sharedStrings.xml"
# A header row and one record, written the usual way.
HEADER_ROW = (
    b'<row r="1"><c r="A1" t="inlineStr"><is><t>loan_id</t></is></c>'
    b'<c r="B1" t="inlineStr"><is><t>amount</t></is></c></row>'
)
ONE_RECORD = (
    b'<row r="2"><c r="A2" t="inlineStr"><is><t>L-1</t></is></c><c r="B2"><v>100</v></c></row>'
)


def column_letters(number: int) -> str:
    letters = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def inline(reference: str, text: str) -> bytes:
    return f'<c r="{reference}" t="inlineStr"><is><t>{text}</t></is></c>'.encode()


def repeated(item: bytes, times: int, per_chunk: int = 100_000) -> Iterator[bytes]:
    chunk = item * per_chunk
    for _ in range(times // per_chunk):
        yield chunk
    if times % per_chunk:
        yield item * (times % per_chunk)


def write_workbook(
    path: Path,
    *,
    sheet: Iterable[bytes] = (HEADER_ROW, ONE_RECORD),
    after_data: Iterable[bytes] = (),
    strings: Iterable[bytes] | None = None,
    extra: dict[str, Iterable[bytes]] | None = None,
    replace: dict[str, bytes] | None = None,
) -> Path:
    """`sheet` goes inside `<sheetData>`, `after_data` after it, `strings` inside `<sst>`."""
    small = {
        "[Content_Types].xml": CONTENT_TYPES,
        "_rels/.rels": ROOT_RELS,
        "xl/workbook.xml": WORKBOOK,
        "xl/_rels/workbook.xml.rels": WORKBOOK_RELS,
        **(replace or {}),
    }
    streamed: dict[str, Iterable[bytes]] = {
        SHEET_PART: (SHEET_HEAD, *sheet, b"</sheetData>", *after_data, SHEET_TAIL),
        **(extra or {}),
    }
    if strings is not None:
        streamed[STRINGS_PART] = (STRINGS_HEAD, *strings, STRINGS_TAIL)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for name, content in small.items():
            archive.writestr(name, content)
        for name, chunks in streamed.items():
            with archive.open(name, "w", force_zip64=True) as part:
                for chunk in chunks:
                    part.write(chunk)
    return path


def number_rows(rows: int, columns: int, first_row: int = 2) -> Iterator[bytes]:
    """`rows` rows of whole numbers, `columns` wide, written the usual way."""
    names = [column_letters(number).encode() for number in range(1, columns + 1)]
    for row in range(first_row, first_row + rows):
        cells = b"".join(
            b'<c r="%s%d"><v>%d</v></c>' % (name, row, 1_000_000 + row * 7 + at)
            for at, name in enumerate(names)
        )
        yield b'<row r="%d">%s</row>' % (row, cells)


def header_row(columns: int) -> bytes:
    """A header row whose every cell holds a dictionary word."""
    cells = b"".join(
        inline(f"{column_letters(number)}1", f"loan_amount_{number}")
        if number > 1
        else inline("A1", "loan_id")
        for number in range(1, columns + 1)
    )
    return b'<row r="1">' + cells + b"</row>"


def unique_strings(count: int, width: int = 10) -> Iterator[bytes]:
    block: list[bytes] = []
    for number in range(count):
        block.append(b"<si><t>%0*d</t></si>" % (width, number))
        if len(block) == 10_000:
            yield b"".join(block)
            block = []
    yield b"".join(block)
