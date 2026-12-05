# SPDX-License-Identifier: Apache-2.0
"""Fix round 1, B2: memory bombs are refused before the reader opens the workbook.

The reader builds a dense grid from the first used cell to the last, keeps every shared
string, and copies a shared string into every cell that uses it. Each test here builds
a small hostile file with `zipfile` and checks two things: the fixed code it is refused
with, and, for the bombs, that the process never grew.

Every value is synthetic.
"""

import io
import random
import resource
import struct
import subprocess
import sys
import zipfile
from array import array
from collections.abc import Iterator
from pathlib import Path

import pytest
import python_calamine
import xlsxwriter

from helpers import AS_OF, REPO_CONFIG, config_with, ingest_context
from prepgate_engine import cli
from prepgate_engine.config import load_config
from prepgate_engine.context import RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest import xlsx_guard
from prepgate_engine.ingest.step import IngestStep
from prepgate_engine.ingest.xlsx_guard import (
    Archive,
    SheetLimits,
    SheetScan,
    scan_shared_strings,
    scan_sheet,
)
from prepgate_engine.run_inputs import RunInputs
from prepgate_engine.settings import INGEST_FILE, load_ingest_settings
from xlsx_parts import (
    HEADER_ROW,
    ONE_RECORD,
    SHEET_PART,
    STRINGS_PART,
    column_letters,
    header_row,
    inline,
    number_rows,
    repeated,
    unique_strings,
    write_workbook,
)

SETTINGS = load_ingest_settings(load_config(REPO_CONFIG))
MB = 1024 * 1024
SMALL_BOMB_PEAK_MB = 600
WIDE = SheetLimits(
    most_rows=2_000_000,
    max_rows=2_000_000,
    max_columns=20_000,
    max_cells=10**12,
    max_merged_ranges=10**9,
    max_shared_text_bytes=10**12,
    max_text_mb=10**6,
)
NO_STRINGS: "array[int]" = array("I")


def load(tmp_path: Path, source: Path, **kwargs: object) -> RunContext:
    return IngestStep().run(ingest_context(tmp_path, source, **kwargs))  # type: ignore[arg-type]


def refused(tmp_path: Path, source: Path, **kwargs: object) -> EngineError:
    with pytest.raises(EngineError) as caught:
        load(tmp_path, source, **kwargs)
    return caught.value


def config(tmp_path: Path, *pairs: tuple[str, str]) -> Path:
    return config_with(tmp_path, {INGEST_FILE: list(pairs)})


def peak_mb_of_inspect(source: Path, work: Path) -> tuple[int, float, str]:
    """(exit code, peak memory of the CLI process in MB, its stderr), measured from outside.

    A wrapper process runs the CLI as its only child and reports that child's peak.
    `ru_maxrss` is bytes on macOS and kilobytes on Linux.
    """
    wrapper = (
        "import resource, subprocess, sys\n"
        "done = subprocess.run(sys.argv[1:], capture_output=True, text=True)\n"
        "peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss\n"
        "sys.stderr.write(done.stderr)\n"
        "print(done.returncode, peak)\n"
    )
    command = [
        *(sys.executable, "-c", wrapper),
        *(sys.executable, "-m", "prepgate_engine", "run"),
        *("--input", str(source), "--out", str(work / "out"), "--config", str(REPO_CONFIG)),
        *("--phase", "inspect", "--workspace", "ws-guard", "--as-of", "2026-10-31"),
    ]
    done = subprocess.run(command, capture_output=True, text=True, timeout=600, check=True)
    code, peak = done.stdout.split()
    divisor = MB if sys.platform == "darwin" else 1024
    return int(code), int(peak) / divisor, done.stderr


def test_the_peak_memory_probe_sees_what_a_child_allocates(tmp_path: Path) -> None:
    """The harness itself. A memory test that cannot fail proves nothing."""
    wrapper = (
        "import resource, subprocess, sys\n"
        "grow = 'x = bytearray(300 * 1024 * 1024); x[::4096] = x[::4096]'\n"
        "subprocess.run([sys.executable, '-c', grow])\n"
        "print(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)\n"
    )
    done = subprocess.run([sys.executable, "-c", wrapper], capture_output=True, text=True)
    peak_mb = int(done.stdout) / (MB if sys.platform == "darwin" else 1024)
    assert 300 <= peak_mb < 400
    assert resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss > 0


# --- the reproduced bombs ---


def far_cell_bomb(path: Path, row: int, column: int) -> Path:
    """A one-row sheet, plus one inline-string cell far away. No `<dimension>` element."""
    far = b'<row r="%d">%s</row>' % (row, inline(f"{column_letters(column)}{row}", "x"))
    return write_workbook(path, sheet=(HEADER_ROW, ONE_RECORD, far))


def empty_strings_bomb(path: Path, megabytes: int) -> Path:
    """A workbook whose shared-strings part is `megabytes` of empty `<si/>` items."""
    return write_workbook(path, strings=repeated(b"<si/>", megabytes * MB // 5))


def long_string_bomb(path: Path, rows: int, columns: int, text_bytes: int) -> Path:
    """One long shared string, used by every cell. The reader copies it once per cell."""
    names = [column_letters(number) for number in range(1, columns + 1)]
    body = (
        b'<row r="%d">%s</row>'
        % (row, b"".join(b'<c r="%s%d" t="s"><v>0</v></c>' % (n.encode(), row) for n in names))
        for row in range(2, rows + 2)
    )
    strings = (b"<si><t>", b"x" * text_bytes, b"</t></si>")
    return write_workbook(path, sheet=(header_row(columns), *body), strings=strings)


def test_far_cell_bomb_is_refused_by_the_column_cap_and_by_the_cell_cap(tmp_path: Path) -> None:
    """Reviewer's case: a 5.6 KB file, one cell at column XFD on row 8000."""
    bomb = far_cell_bomb(tmp_path / "xfd.xlsx", 8000, 16384)
    assert bomb.stat().st_size < 10_000
    error = refused(tmp_path / "a", bomb)
    assert error.code is ErrorCode.TOO_MANY_COLUMNS and error.params == {"limit": 1000}
    # Inside the row cap and the column cap, and still 400 million cells of grid.
    inside = far_cell_bomb(tmp_path / "inside.xlsx", 400_000, 1000)
    error = refused(tmp_path / "b", inside)
    assert error.code is ErrorCode.TOO_MANY_CELLS and error.params == {"limit": 10_000_000}
    deep = far_cell_bomb(tmp_path / "deep.xlsx", 1_048_576, 2)
    error = refused(tmp_path / "c", deep)
    assert error.code is ErrorCode.ROW_CAP_EXCEEDED and error.params == {"limit": 500_000}


def test_shared_strings_bomb_is_refused_by_size_and_by_item_count(tmp_path: Path) -> None:
    """Reviewer's case: 1,000 MB of empty shared-string items in a file of about 1 MB."""
    huge = empty_strings_bomb(tmp_path / "huge.xlsx", 1000)
    assert huge.stat().st_size < 8 * MB, "about 5 MB at the fastest compression level"
    error = refused(tmp_path / "a", huge)
    assert error.code is ErrorCode.WORKBOOK_UNPACKED_TOO_LARGE and error.params == {"limit_mb": 512}
    # Under every size cap: 100 MB of items is 20 million items at 24 bytes each.
    many = empty_strings_bomb(tmp_path / "many.xlsx", 100)
    assert refused(tmp_path / "b", many).code is ErrorCode.WORKBOOK_PART_TOO_LARGE
    # Over the cap of the part alone, under the cap of the whole workbook.
    part = write_workbook(
        tmp_path / "part.xlsx", strings=[b"<si><t>", b"x" * (130 * MB), b"</t></si>"]
    )
    assert refused(tmp_path / "c", part).code is ErrorCode.WORKBOOK_PART_TOO_LARGE


def test_one_long_shared_string_used_by_every_cell_is_refused(tmp_path: Path) -> None:
    """Found in this round: a 33 KB file, one 100,000 character string, 10,000 cells.
    The reader copies the string into every cell: 1 GB there, and 3 GB in the engine."""
    bomb = long_string_bomb(tmp_path / "long.xlsx", 1000, 10, 100_000)
    assert bomb.stat().st_size < 50_000
    error = refused(tmp_path / "a", bomb)
    assert error.code is ErrorCode.WORKBOOK_TEXT_TOO_LARGE and error.params == {"limit_mb": 128}


def test_merged_ranges_bomb_is_refused(tmp_path: Path) -> None:
    merges = (b"<mergeCells>", *repeated(b'<mergeCell ref="A5:B6"/>', 2_000_000), b"</mergeCells>")
    bomb = write_workbook(tmp_path / "merges.xlsx", after_data=merges)
    assert bomb.stat().st_size < MB
    assert refused(tmp_path / "a", bomb).code is ErrorCode.WORKBOOK_PART_TOO_LARGE


def test_one_cell_written_ten_million_times_is_refused_by_the_cell_count(tmp_path: Path) -> None:
    """The grid is one cell. The reader still keeps a record for every time it is written."""
    cells = (b'<row r="2">', *repeated(b'<c r="A2"><v>1</v></c>', 10_000_001), b"</row>")
    bomb = write_workbook(tmp_path / "again.xlsx", sheet=(HEADER_ROW, *cells))
    assert refused(tmp_path / "a", bomb).code is ErrorCode.TOO_MANY_CELLS


def test_numbers_that_write_out_long_are_refused_by_the_text_cap(tmp_path: Path) -> None:
    """`1e300` is 301 characters written out in full. Checked while the grid is built."""
    names = [column_letters(number).encode() for number in range(1, 11)]
    rows = (
        b'<row r="%d">%s</row>'
        % (row, b"".join(b'<c r="%s%d"><v>1e300</v></c>' % (name, row) for name in names))
        for row in range(2, 50_002)
    )
    bomb = write_workbook(tmp_path / "wide.xlsx", sheet=(header_row(10), *rows))
    error = refused(tmp_path / "a", bomb)
    assert error.code is ErrorCode.WORKBOOK_TEXT_TOO_LARGE and error.params == {"limit_mb": 128}


def test_a_large_styles_or_workbook_part_is_refused(tmp_path: Path) -> None:
    formats = (
        b"<numFmts>",
        *repeated(b'<numFmt numFmtId="200" formatCode="0"/>', 250_000),
        b"</numFmts>",
    )
    styles = write_workbook(tmp_path / "styles.xlsx", extra={"xl/styles.xml": formats})
    assert refused(tmp_path / "a", styles).code is ErrorCode.WORKBOOK_PART_TOO_LARGE


@pytest.mark.parametrize("bomb", ["far_cell", "empty_strings", "long_string"])
def test_small_bombs_never_grow_the_process(tmp_path: Path, bomb: str) -> None:
    """Measured from outside: the CLI as a child process, its peak memory read after it ends.
    Before this round the three peaks were 4.25 GB, 3.77 GB and 3.2 GB."""
    if bomb == "far_cell":
        source = far_cell_bomb(tmp_path / "bomb.xlsx", 8000, 16384)
        expected = "TOO_MANY_COLUMNS"
    elif bomb == "empty_strings":
        source = empty_strings_bomb(tmp_path / "bomb.xlsx", 1000)
        expected = "WORKBOOK_UNPACKED_TOO_LARGE"
    else:
        source = long_string_bomb(tmp_path / "bomb.xlsx", 1000, 10, 100_000)
        expected = "WORKBOOK_TEXT_TOO_LARGE"
    code, peak_mb, stderr = peak_mb_of_inspect(source, tmp_path)
    print(f"MEASURED peak of the {bomb} bomb: {peak_mb:.0f} MB")
    assert code == 1
    assert f"[{expected}]" in stderr.splitlines()[-1]
    assert peak_mb < SMALL_BOMB_PEAK_MB
    assert not (tmp_path / "out").exists(), "a refused file stores nothing"


@pytest.mark.parametrize("bomb", ["far_cell_inside_the_caps", "twenty_million_empty_strings"])
def test_bombs_under_the_size_caps_never_grow_the_process_either(tmp_path: Path, bomb: str) -> None:
    if bomb == "far_cell_inside_the_caps":
        source = far_cell_bomb(tmp_path / "bomb.xlsx", 400_000, 1000)
        expected = "TOO_MANY_CELLS"
    else:
        source = empty_strings_bomb(tmp_path / "bomb.xlsx", 100)
        expected = "WORKBOOK_PART_TOO_LARGE"
    code, peak_mb, stderr = peak_mb_of_inspect(source, tmp_path)
    print(f"MEASURED peak of the {bomb} bomb: {peak_mb:.0f} MB")
    assert code == 1 and f"[{expected}]" in stderr.splitlines()[-1]
    assert peak_mb < SMALL_BOMB_PEAK_MB


def test_sheets_command_is_behind_the_same_guards(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    bomb = empty_strings_bomb(tmp_path / "many.xlsx", 100)
    assert cli.main(["sheets", "--input", str(bomb), "--config", str(REPO_CONFIG)]) == 1
    assert "[WORKBOOK_PART_TOO_LARGE]" in capfd.readouterr().err.splitlines()[-1]


# --- at the cap, and one over ---


def test_cell_cap_xlsx_a_grid_at_the_cap_is_read_and_one_cell_over_is_refused(
    tmp_path: Path,
) -> None:
    """Six rows by five columns: a grid of 30 cells, header row included."""
    book = write_workbook(tmp_path / "book.xlsx", sheet=(header_row(5), *number_rows(5, 5)))
    at_cap = config(tmp_path / "at", ("xlsx: 10000000", "xlsx: 30"))
    ctx = load(tmp_path / "a", book, config_dir=at_cap)
    assert ctx.frame is not None and ctx.frame.shape == (5, 5)
    over = config(tmp_path / "over", ("xlsx: 10000000", "xlsx: 29"))
    error = refused(tmp_path / "b", book, config_dir=over)
    assert error.code is ErrorCode.TOO_MANY_CELLS and error.params == {"limit": 29}


def test_cell_cap_csv_counts_records_times_the_widest_record(tmp_path: Path) -> None:
    """Six records, the widest has five fields: a grid of 30 cells. One long record in a
    file of short ones makes every short one as wide."""
    data = b"loan_id,amount,branch,status,note\n" + b"L-1,5\n" * 4 + b"L-9,5,x,y,z\n"
    at_cap = config(tmp_path / "at", ("csv: 25000000", "csv: 30"))
    ctx = IngestStep().run(ingest_context(tmp_path / "a", data, config_dir=at_cap))
    assert ctx.frame is not None and ctx.frame.shape == (5, 5)
    over = config(tmp_path / "over", ("csv: 25000000", "csv: 29"))
    with pytest.raises(EngineError) as caught:
        IngestStep().run(ingest_context(tmp_path / "b", data, config_dir=over))
    assert caught.value.code is ErrorCode.TOO_MANY_CELLS and caught.value.params == {"limit": 29}


def test_shared_strings_item_cap_and_size_cap_are_exact(tmp_path: Path) -> None:
    items = write_workbook(tmp_path / "items.xlsx", strings=unique_strings(1000))
    at_cap = config(tmp_path / "at", ("max_shared_strings: 5000000", "max_shared_strings: 1000"))
    assert load(tmp_path / "a", items, config_dir=at_cap).frame is not None
    over = config(tmp_path / "over", ("max_shared_strings: 5000000", "max_shared_strings: 999"))
    assert refused(tmp_path / "b", items, config_dir=over).code is ErrorCode.WORKBOOK_PART_TOO_LARGE

    one_mb = config(tmp_path / "mb", ("max_shared_strings_mb: 128", "max_shared_strings_mb: 1"))

    def strings_part_of(size: int, name: str) -> Path:
        fixed = len(
            write_workbook(tmp_path / "probe.xlsx", strings=[b"<si><t></t></si>"]).read_bytes()
        )
        assert fixed > 0
        with zipfile.ZipFile(tmp_path / "probe.xlsx") as probe:
            base = probe.getinfo(STRINGS_PART).file_size
        book = write_workbook(
            tmp_path / name, strings=[b"<si><t>", b"x" * (size - base), b"</t></si>"]
        )
        with zipfile.ZipFile(book) as archive:
            assert archive.getinfo(STRINGS_PART).file_size == size
        return book

    assert (
        load(tmp_path / "c", strings_part_of(MB, "fits.xlsx"), config_dir=one_mb).frame is not None
    )
    error = refused(tmp_path / "d", strings_part_of(MB + 1, "over.xlsx"), config_dir=one_mb)
    assert error.code is ErrorCode.WORKBOOK_PART_TOO_LARGE


def test_text_cap_is_exact_on_the_text_of_the_cells_written_out(tmp_path: Path) -> None:
    """1 MB of text in all: the two header cells, then cells of 1,024 characters."""
    headers = len("loan_id") + len("amount")

    def book(name: str, extra: int) -> Path:
        rows = [
            b'<row r="%d">%s</row>' % (row, inline(f"A{row}", "y" * 1024)) for row in range(2, 1025)
        ]
        last = "z" * (1024 - headers + extra)
        rows.append(b'<row r="1025">%s</row>' % inline("A1025", last))
        return write_workbook(tmp_path / name, sheet=(HEADER_ROW, *rows))

    one_mb = config(tmp_path / "mb", ("max_text_mb: 128", "max_text_mb: 1"))
    ctx = load(tmp_path / "a", book("fits.xlsx", 0), config_dir=one_mb)
    assert ctx.frame is not None
    written = sum(len(cell) for row in ctx.frame.rows() for cell in row if cell) + headers
    assert written == MB
    error = refused(tmp_path / "b", book("over.xlsx", 1), config_dir=one_mb)
    assert error.code is ErrorCode.WORKBOOK_TEXT_TOO_LARGE and error.params == {"limit_mb": 1}


def test_merged_range_cap_and_unpacked_cap_are_exact(tmp_path: Path) -> None:
    merges = (b"<mergeCells>", b'<mergeCell ref="A5:B5"/>' * 40, b"</mergeCells>")
    book = write_workbook(tmp_path / "merged.xlsx", after_data=merges)
    at_cap = config(tmp_path / "at", ("max_merged_ranges: 100000", "max_merged_ranges: 40"))
    assert load(tmp_path / "a", book, config_dir=at_cap).frame is not None
    over = config(tmp_path / "over", ("max_merged_ranges: 100000", "max_merged_ranges: 39"))
    assert refused(tmp_path / "b", book, config_dir=over).code is ErrorCode.WORKBOOK_PART_TOO_LARGE

    one_mb = config(tmp_path / "mb", ("max_unpacked_mb: 512", "max_unpacked_mb: 1"))
    with zipfile.ZipFile(write_workbook(tmp_path / "probe.xlsx")) as probe:
        base = sum(info.file_size for info in probe.infolist())
    fits = write_workbook(tmp_path / "fits.xlsx", extra={"docProps/pad.bin": [b"p" * (MB - base)]})
    assert load(tmp_path / "c", fits, config_dir=one_mb).frame is not None
    more = write_workbook(
        tmp_path / "more.xlsx", extra={"docProps/pad.bin": [b"p" * (MB - base + 1)]}
    )
    error = refused(tmp_path / "d", more, config_dir=one_mb)
    assert error.code is ErrorCode.WORKBOOK_UNPACKED_TOO_LARGE and error.params == {"limit_mb": 1}


def test_row_cap_and_column_cap_are_exact_in_the_scan(tmp_path: Path) -> None:
    """41 grid rows by 6 columns. The step's own row test is in test_ingest_xlsx.py."""
    rows = [header_row(6), *number_rows(40, 6)]
    data = b"<worksheet><sheetData>" + b"".join(rows) + b"</sheetData></worksheet>"

    def limits(most_rows: int, max_columns: int) -> SheetLimits:
        return SheetLimits(most_rows, most_rows, max_columns, 10**9, 10**9, 10**9, 10**3)

    at_cap = scan_sheet(lambda: chunked(data, 512), limits(41, 6), NO_STRINGS)
    assert (at_cap.max_row, at_cap.max_column, at_cap.cells) == (41, 6, 246)
    for most_rows, max_columns, code in (
        (40, 6, ErrorCode.ROW_CAP_EXCEEDED),
        (41, 5, ErrorCode.TOO_MANY_COLUMNS),
    ):
        with pytest.raises(EngineError) as caught:
            scan_sheet(lambda: chunked(data, 512), limits(most_rows, max_columns), NO_STRINGS)
        assert caught.value.code is code

    book = write_workbook(tmp_path / "book.xlsx", sheet=rows)
    wide_enough = config(tmp_path / "wide", ("max_columns: 1000", "max_columns: 6"))
    assert load(tmp_path / "c", book, config_dir=wide_enough).frame is not None
    narrow = config(tmp_path / "narrow", ("max_columns: 1000", "max_columns: 5"))
    error = refused(tmp_path / "d", book, config_dir=narrow)
    assert error.code is ErrorCode.TOO_MANY_COLUMNS and error.params == {"limit": 5}


# --- the scan itself ---


def chunked(data: bytes, size: int) -> Iterator[bytes]:
    return (data[at : at + size] for at in range(0, len(data), size))


def scan(data: bytes, size: int = 1 << 20, lengths: "array[int]" = NO_STRINGS) -> SheetScan:
    return scan_sheet(lambda: chunked(data, size), WIDE, lengths)


USUAL_SHEET = (
    b'<?xml version="1.0"?><worksheet><sheetData>'
    b'<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" s="2" t="s"><v>1</v></c></row>'
    b'<row r="2"><c r="A2"><v>7</v></c><c r="C2" s="1"/>'
    b'<c r="D2" t="inlineStr"><is><t>x</t></is></c></row>'
    b'<row r="9"><c r="B9" t="s"><v>1</v></c><c r="AB9"><f>SUM(A1:A2)</f><v>7</v></c></row>'
    b'</sheetData><mergeCells count="2"><mergeCell ref="A5:B5"/><mergeCell ref="A6:B6"/>'
    b"</mergeCells>"
    b"</worksheet>"
)


def test_scan_reads_rows_columns_cells_merges_and_shared_text() -> None:
    lengths = array("I", [10, 300])
    found = scan(USUAL_SHEET, lengths=lengths)
    assert found == SheetScan(
        max_row=9,
        max_column=28,
        cells=6,  # the self-closing cell at C2 holds no value and is not counted
        merged_ranges=2,
        shared_text_bytes=10 + 300 + 300,
        usual_form=True,
    )


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 16, 61, 64, 127, 1000])
def test_scan_gives_the_same_answer_however_the_part_is_cut_into_chunks(size: int) -> None:
    """A reference, a tag or a value split across a chunk boundary is still read whole."""
    lengths = array("I", [10, 300])
    assert scan(USUAL_SHEET, size, lengths) == scan(USUAL_SHEET, lengths=lengths)
    rewritten = USUAL_SHEET.replace(b'r="A1"', b"r='A1'")  # the slow path
    slow = scan(rewritten, size, lengths)
    assert slow.usual_form is False
    assert slow == SheetScan(9, 28, 6, 2, 610, False)


def test_scan_of_a_real_sheet_cut_at_random_places_matches_the_reader(ci_dir: Path) -> None:
    source = ci_dir / "messy_layout.xlsx"
    with zipfile.ZipFile(source) as archive:
        names = [name for name in archive.namelist() if name.startswith("xl/worksheets/sheet")]
        data = archive.read(sorted(names)[0])
    sheet = python_calamine.CalamineWorkbook.from_path(str(source)).get_sheet_by_index(0)
    assert sheet.end is not None
    whole = scan(data)
    assert (whole.max_row, whole.max_column) == (sheet.end[0] + 1, sheet.end[1] + 1)
    assert whole.usual_form and whole.cells > 5000
    rng = random.Random(20261127)
    for _ in range(25):
        cuts = sorted(rng.sample(range(1, len(data)), 40))
        pieces = [data[a:b] for a, b in zip([0, *cuts], [*cuts, len(data)], strict=True)]
        assert scan_sheet(lambda p=pieces: iter(p), WIDE, NO_STRINGS) == whole


def calamine_end(sheet_xml: bytes, tmp_path: Path) -> tuple[int, int]:
    path = write_workbook(tmp_path / "probe.xlsx", sheet=[sheet_xml])
    sheet = python_calamine.CalamineWorkbook.from_path(str(path)).get_sheet_by_index(0)
    return (sheet.end[0] + 1, sheet.end[1] + 1) if sheet.end is not None else (0, 0)


@pytest.mark.parametrize(
    "rows",
    [
        # no cell has a reference: the reader counts cells and rows
        b"<row><c><v>1</v></c><c><v>2</v></c><c><v>3</v></c></row><row><c><v>4</v></c></row>",
        # rows numbered, cells not
        b'<row r="3"><c><v>1</v></c><c><v>2</v></c></row><row r="7"><c><v>1</v></c></row>',
        # a reference, then cells without one: they follow it
        b'<row r="2"><c r="D2"><v>1</v></c><c><v>2</v></c><c><v>3</v></c></row>',
        # a row without a number after a numbered one
        b'<row r="5"><c r="A5"><v>1</v></c></row><row><c><v>2</v></c><c><v>3</v></c></row>',
        # single quotes, spaces around the equals sign, a line break inside a tag
        b"<row r='2'><c r = 'B2' ><v>1</v></c><c\nr=\"E2\"><v>2</v></c></row>",
        # a cell reference that disagrees with its row
        b'<row r="2"><c r="C40"><v>1</v></c><c><v>2</v></c></row>',
        # self-closing cells and rows between cells with values
        b'<row r="2"><c r="A2"><v>1</v></c><c r="M2"/><c><v>2</v></c></row><row r="30"/>'
        b"<row><c><v>3</v></c></row>",
    ],
)
def test_scan_of_cells_without_references_is_never_smaller_than_the_readers_grid(
    tmp_path: Path, rows: bytes
) -> None:
    found = scan(b"<worksheet><sheetData>" + rows + b"</sheetData></worksheet>")
    reader = calamine_end(rows, tmp_path)
    assert found.usual_form is False
    assert found.max_row >= reader[0] and found.max_column >= reader[1]
    assert (found.max_row, found.max_column) <= (reader[0] + 30, reader[1] + 13), "and not wild"


def test_scan_agrees_with_the_reader_on_what_the_reader_was_seen_to_do(tmp_path: Path) -> None:
    """Each line here was checked against python-calamine 0.9.1 while the guard was
    written. If the reader changes its mind, this test says so before a file does."""
    for rows, grid in (
        (b'<row r="1"><c r="A1" r="H9"><v>1</v></c></row>', (9, 8)),  # the last `r` wins
        (b'<row r="1"><c r="h9"><v>1</v></c></row>', (9, 8)),  # lower case is read
        (b'<row r="1"><c r="A1"><v>1</v></c><c r="H9"/></row>', (1, 1)),  # no value, no cell
        (b'<row r="1"><c r="A1"><v>1</v></c><c r="H9" t="inlineStr"><is><t></t></is></c></row>',
         (9, 8)),  # an empty inline string is a value
        (b'<row r="1"><c x:r="H9" xmlns:x="u"><v>1</v></c></row>', (1, 1)),  # not the `r` we mean
    ):  # fmt: skip
        assert calamine_end(rows, tmp_path) == grid, rows
    assert scan(b'<sheetData><row r="1"><c r="h9"><v>1</v></c></row></sheetData>') == SheetScan(
        9, 8, 1, 0, 0, True
    )


def test_scan_places_plain_unreferenced_cells_exactly_where_the_reader_does(tmp_path: Path) -> None:
    rows = b"".join(b"<row>" + b"<c><v>1</v></c>" * width + b"</row>" for width in (3, 7, 2, 5))
    found = scan(b"<worksheet><sheetData>" + rows + b"</sheetData></worksheet>")
    assert (found.max_row, found.max_column) == calamine_end(rows, tmp_path) == (4, 7)
    assert found.cells == 17


@pytest.mark.parametrize(
    "sheet",
    [
        # a reference that is not a plain one, then a cell with two references
        b'<sheetData><row r="1"><c r="$A$1"><v>1</v></c></row></sheetData>',
        b'<sheetData><row r="1"><c r="A1" r="XFD9"><v>1</v></c></row></sheetData>',
        b'<sheetData><row r="1"><c r="A1" t="s"><v><![CDATA[0]]></v></c></row></sheetData>',
        b'<sheetData><row r="1"><c r="A1" t="s"></c></row></sheetData>',  # shared, with no index
        # the reader takes the last `r` of a tag, however the second one is spaced
        b'<sheetData><row r="1"><c r="A1"\tr="H9"><v>1</v></c></row></sheetData>',
        b'<sheetData><row r="1"><c r="A1" r = "H9"><v>1</v></c></row></sheetData>',
        b'<sheetData><row r="1"><c r="A1" r=\'H9\'><v>1</v></c></row></sheetData>',
        # the reader reads `+0` as index 0, and a reference of eight digits as a row
        b'<sheetData><row r="1"><c r="A1" t="s"><v>+0</v></c></row></sheetData>',
        b'<sheetData><row r="1"><c r="A10000000"><v>1</v></c></row></sheetData>',
        b'<sheetData><row r="1"><c r="AAAA1"><v>1</v></c></row></sheetData>',
        b'<sheetData><row r="one"><c><v>1</v></c></row></sheetData>',
        b"<sheetData><row><c r=A1><v>1</v></c></row></sheetData>",  # no quotes
        b'<sheetData><row><c r="A1"',  # the part ends inside a tag
    ],
)
def test_scan_refuses_a_cell_tag_it_cannot_read_rather_than_guess(sheet: bytes) -> None:
    with pytest.raises(EngineError) as caught:
        scan(b"<worksheet>" + sheet + b"</worksheet>", lengths=array("I", [5]))
    assert caught.value.code is ErrorCode.WORKBOOK_UNREADABLE


def test_scan_finds_a_shared_cell_in_any_form_the_reader_accepts() -> None:
    lengths = array("I", [1000])
    for cell in (
        b'<c r="A1" t="s"><v>0</v></c>',
        b"<c r='A1' t='s'><v>0</v></c>",
        b'<c t="s" r="A1"><v>0</v></c>',
        b'<c r="A1" t="s"> <v> 0 </v> </c>',
        b'<x:c r="A1" t="s"><x:v>0</x:v></x:c>',
        b'<c r="A1" s="3" t="s" cm="1"><f>A2</f><v>0</v></c>',
        b'<c r="A1" note=">" t="s"><v>0</v></c>',  # a `>` inside a value hides nothing
    ):
        sheet = b'<worksheet><sheetData><row r="1">' + cell * 3 + b"</row></sheetData></worksheet>"
        assert scan(sheet, lengths=lengths).shared_text_bytes == 3000, cell
        assert scan(sheet, 4, lengths).shared_text_bytes == 3000, cell


def test_scan_of_shared_strings_bounds_every_item_from_above() -> None:
    part = (
        b'<?xml version="1.0"?><sst count="5">'
        b"<si><t>abc</t></si><si/><si><t/></si>"
        b'<si><r><t>ab</t></r><r><t xml:space="preserve"> cd</t></r></si>'
        b"<x:si><x:t>longer text here</x:t></x:si></sst>"
    )
    truth = [3, 0, 0, 5, 16]
    for size in (1, 2, 3, 7, 50, 1000):
        lengths = scan_shared_strings(chunked(part, size), max_items=5, max_bytes=len(part))
        assert len(lengths) == 5
        assert all(bound >= real for bound, real in zip(lengths, truth, strict=True)), size
        assert lengths[0] == len(b"<t>abc</t>") and lengths[1] == 0
    with pytest.raises(EngineError) as caught:
        scan_shared_strings(chunked(part, 7), max_items=4, max_bytes=len(part))
    assert caught.value.code is ErrorCode.WORKBOOK_PART_TOO_LARGE
    with pytest.raises(EngineError):
        scan_shared_strings(chunked(part, 7), max_items=5, max_bytes=len(part) - 1)


def test_scan_never_holds_more_than_a_few_megabytes_of_one_tag_or_cell() -> None:
    def endless() -> Iterator[bytes]:
        yield b'<worksheet><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>'
        for _ in range(xlsx_guard.MAX_CARRY_BYTES // (1 << 20) + 2):
            yield b"x" * (1 << 20)

    with pytest.raises(EngineError) as caught:
        scan_sheet(endless, WIDE, NO_STRINGS)
    assert caught.value.code is ErrorCode.WORKBOOK_UNREADABLE


def test_slow_path_stops_at_the_cell_cap_even_when_no_tag_holds_a_value() -> None:
    """Empty cell tags cost the reader nothing, and the tag-by-tag walk about a
    microsecond each. A hundred million of them would be minutes of work for 1 MB of file."""
    limits = SheetLimits(1000, 1000, 1000, 500, 10, 10**6, 1)

    def empties(count: int) -> bytes:
        return b"<worksheet><sheetData><row>" + b"<c/>" * count + b"</row></sheetData></worksheet>"

    # The walk may read as many tags as a sheet inside the caps can hold: 500 cells and
    # 1,000 rows. One row tag and 1,499 empty cells is that many.
    at_cap = scan_sheet(lambda: chunked(empties(1499), 64), limits, NO_STRINGS)
    assert (at_cap.cells, at_cap.usual_form) == (0, False)
    with pytest.raises(EngineError) as caught:
        scan_sheet(lambda: chunked(empties(1500), 64), limits, NO_STRINGS)
    assert caught.value.code is ErrorCode.TOO_MANY_CELLS and caught.value.params == {"limit": 500}


# --- zip files that two readers could read differently ---


def test_a_part_that_unpacks_to_more_than_the_directory_says_is_refused(tmp_path: Path) -> None:
    """The directory says 100 bytes. The stream holds 20 MB of shared-string items."""
    book = write_workbook(tmp_path / "book.xlsx", strings=repeated(b"<si/>", 4_000_000))
    data = bytearray(book.read_bytes())
    at = data.rfind(b"PK\x01\x02", 0, data.rfind(STRINGS_PART.encode()))
    assert data[at + 46 : at + 46 + len(STRINGS_PART)] == STRINGS_PART.encode()
    struct.pack_into("<I", data, at + 24, 100)  # the uncompressed size, in the directory
    lying = tmp_path / "lying.xlsx"
    lying.write_bytes(bytes(data))
    with zipfile.ZipFile(lying) as archive:
        assert archive.getinfo(STRINGS_PART).file_size == 100, "Python's reader believes it"
    assert refused(tmp_path / "a", lying).code is ErrorCode.WORKBOOK_UNREADABLE


def test_two_parts_with_one_name_or_an_odd_encoding_are_refused(tmp_path: Path) -> None:
    twice = tmp_path / "twice.xlsx"
    write_workbook(twice)
    with zipfile.ZipFile(twice, "a") as archive, pytest.warns(UserWarning):
        archive.writestr(SHEET_PART, b"<worksheet/>")
    assert refused(tmp_path / "a", twice).code is ErrorCode.WORKBOOK_UNREADABLE

    cased = write_workbook(tmp_path / "cased.xlsx", extra={"XL/SHAREDSTRINGS.XML": [b"<sst/>"]},
                           strings=[b"<si/>"])  # fmt: skip
    assert refused(tmp_path / "b", cased).code is ErrorCode.WORKBOOK_UNREADABLE

    sheet = '<?xml version="1.0" encoding="UTF-16"?><worksheet><sheetData/></worksheet>'
    wide = write_workbook(
        tmp_path / "wide.xlsx", replace={}, extra={SHEET_PART: [sheet.encode("utf-16")]}
    )
    assert refused(tmp_path / "c", wide).code is ErrorCode.WORKBOOK_UNREADABLE


def test_archive_streams_a_part_in_bounded_chunks(tmp_path: Path) -> None:
    book = write_workbook(tmp_path / "book.xlsx", strings=repeated(b"<si/>", 2_000_000))
    archive = Archive(book.read_bytes())
    info = archive.find("XL/sharedstrings.XML")
    assert info is not None, "part names are matched in any letter case, as the reader does"
    sizes = [len(chunk) for chunk in archive.chunks(info)]
    assert sum(sizes) == info.file_size > 9 * MB
    assert max(sizes) <= xlsx_guard.CHUNK_BYTES


def many_parts(path: Path, extra: int) -> Path:
    """A real workbook, plus `extra` empty members. Each costs both zip readers memory
    just to list: 450,000 of them in a 41 MB file peaked at 949 MB before the cap."""
    write_workbook(path)
    with zipfile.ZipFile(path, "a", zipfile.ZIP_STORED) as archive:
        for number in range(extra):
            archive.writestr(f"pad/{number}", b"")
    return path


def test_zip_entry_cap_is_exact_and_is_checked_before_any_zip_reader_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix round 2, R2. The count is read from the bytes, so no directory is built first."""
    with zipfile.ZipFile(write_workbook(tmp_path / "probe.xlsx")) as probe:
        own = len(probe.infolist())
    book = many_parts(tmp_path / "many.xlsx", 60 - own)
    at_cap = config(tmp_path / "at", ("max_zip_entries: 10000", "max_zip_entries: 60"))
    assert load(tmp_path / "a", book, config_dir=at_cap).frame is not None
    over = config(tmp_path / "over", ("max_zip_entries: 10000", "max_zip_entries: 59"))

    opened: list[int] = []
    real = zipfile.ZipFile

    def spy(*args: object, **kwargs: object) -> zipfile.ZipFile:
        opened.append(1)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(zipfile, "ZipFile", spy)
    error = refused(tmp_path / "b", book, config_dir=over)
    assert error.code is ErrorCode.WORKBOOK_TOO_MANY_PARTS and error.params == {"limit": 59}
    assert opened == [], "refused before Python or the reader listed the zip directory"


def test_zip_entry_cap_of_ten_thousand_refuses_a_zip_of_empty_members(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert SETTINGS.max_zip_entries == 10_000
    book = many_parts(tmp_path / "many.xlsx", 10_000)
    assert refused(tmp_path / "a", book).code is ErrorCode.WORKBOOK_TOO_MANY_PARTS
    assert cli.main(["sheets", "--input", str(book), "--config", str(REPO_CONFIG)]) == 1
    assert "[WORKBOOK_TOO_MANY_PARTS]" in capfd.readouterr().err.splitlines()[-1]


# --- real workbooks still load, and the grid is still the reader's grid ---


def test_workbooks_from_a_real_writer_pass_the_guards_on_the_fast_path(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    book = xlsxwriter.Workbook(buffer, {"in_memory": True})
    sheet = book.add_worksheet("loans")
    bold = book.add_format({"bold": True})
    for column, name in enumerate(("loan_id", "amount", "branch", "note")):
        sheet.write_string(0, column, name, bold)
    for row in range(1, 301):
        sheet.write_string(row, 0, f"L-{row:04d}")
        sheet.write_number(row, 1, row * 100.5)
        sheet.write_string(row, 2, f"B{row % 7}")
        sheet.write_blank(row, 3, None, bold)  # a styled cell with no value
    sheet.merge_range(302, 0, 302, 2, "sum")
    book.close()
    path = tmp_path / "real.xlsx"
    path.write_bytes(buffer.getvalue())
    guard = xlsx_guard.guard_workbook(buffer.getvalue(), SETTINGS)
    found = guard.scan_sheet(0, SETTINGS)
    assert found.usual_form is True
    assert (found.max_row, found.max_column, found.merged_ranges) == (303, 4, 1)
    assert found.cells == 4 + 300 * 3 + 1, "the 300 styled cells with no value are not counted"
    reader = python_calamine.CalamineWorkbook.from_path(str(path)).get_sheet_by_index(0)
    assert reader.end == (found.max_row - 1, found.max_column - 1)
    ctx = load(tmp_path / "a", path, inputs=RunInputs(as_of_date=AS_OF))
    assert ctx.frame is not None and ctx.frame.height == 302


@pytest.mark.slow
def test_the_worst_sheet_the_guards_let_through_stays_under_three_gigabytes(tmp_path: Path) -> None:
    """The worst case found by measurement: 9.8 million cells of 13 character text in
    1,000 columns, and a shared-strings part of 5,000,000 items, in a 30 MB file.
    Thirteen characters is the shortest text the frame cannot store in place, and the
    cell count times thirteen is the text cap. It peaked at 1.85 GB when measured."""
    names = [column_letters(number).encode() for number in range(1, 1001)]
    rows = (
        b'<row r="%d">%s</row>'
        % (
            row,
            b"".join(b'<c r="%s%d" t="str"><v>abcdefghijklm</v></c>' % (n, row) for n in names),
        )
        for row in range(2, 9_801)
    )
    book = write_workbook(
        tmp_path / "worst.xlsx",
        sheet=(header_row(1000), *rows),
        strings=repeated(b"<si/>", 5_000_000),
    )
    assert book.stat().st_size < 50 * MB
    code, peak_mb, stderr = peak_mb_of_inspect(book, tmp_path)
    print(f"MEASURED peak of Inspect on the worst sheet under the caps: {peak_mb:.0f} MB")
    assert code == 0, stderr.splitlines()[-1]
    assert peak_mb < 3 * 1024
