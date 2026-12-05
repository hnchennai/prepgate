# SPDX-License-Identifier: Apache-2.0
"""Guards that run on an XLSX file before the reader opens it.

Why they exist. The reader (python-calamine) builds a dense grid from the first used
cell to the last, keeps every shared string in memory, and copies a shared string into
every cell that points at it. A file of a few kilobytes can ask for gigabytes:
- one cell far away from the others makes a grid of millions of empty cells,
- a shared-strings part of empty items costs 24 bytes an item,
- one long shared string used by many cells is copied once per cell,
- millions of merged ranges become millions of tuples.
The caps in `step.py` ran after the reader had done that work. These run before.

How. The zip directory is checked, then the parts the reader will load are streamed in
bounded chunks and counted with regular expressions on bytes. No XML parser is used: an
XML parser can be made to expand a small file hugely. Nothing here keeps a part in
memory, and nothing here reads a cell value into a message or a log.

Fail closed. The reader decides what a cell is, so every shortcut here is checked
against a count of cell tags. A sheet written the usual way (`<c r="B7" ...>`) takes
the fast path. Anything else (no cell references, single quotes, a namespace prefix)
takes a slower path that walks the tags one by one the way the reader does. A tag that
neither path can read is a refusal, never a guess.

No exception text is read here. A zip or zlib error can quote part names.
"""

import io
import re
import struct
import zipfile
import zlib
from array import array
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.sniff import check_zip_entry_count
from prepgate_engine.settings import IngestSettings

_MB = 1024 * 1024
CHUNK_BYTES = _MB
_INFLATE_IN = 64 * 1024
# One cell or one tag longer than this is not read. A cell holds at most 32,767 characters.
MAX_CARRY_BYTES = 4 * _MB
_SHARED_STRINGS = "xl/sharedstrings.xml"
_WORKBOOK = "xl/workbook.xml"
_WORKBOOK_RELS = "xl/_rels/workbook.xml.rels"
_ROOT_RELS = "_rels/.rels"
_STYLES = "xl/styles.xml"
# `<si>` and `</si>`. The text of an item is never longer than its bytes less these.
_ITEM_OVERHEAD = 9
_LENGTH_MAX = 2**32 - 1
_LOCAL_HEADER = struct.Struct("<4s22xHH")
_LOCAL_MAGIC = b"PK\x03\x04"
_ENCRYPTED_FLAG = 0x1
_XML_DECLARATION = re.compile(rb"<\?xml[^>]*\bencoding\s*=\s*[\"']([^\"']*)[\"']", re.IGNORECASE)

_PFX = rb"(?:[A-Za-z_][\w.\-]*:)?"
# A cell tag written the usual way: `<c r="B7"`, then attributes as ` name="value"` with
# one space before each, double quotes, and no second `r`. The reader takes the last `r`
# of a tag, so a tag with two is never read on the fast path.
_USUAL_REF = rb"<c r=\"([A-Za-z]{1,3})([0-9]{1,7})\""
_USUAL_REF_PLAIN = rb"<c r=\"[A-Za-z]{1,3}[0-9]{1,7}\""
_USUAL_ATTRIBUTE = rb" (?!r=)[A-Za-z_][\w:.\-]*=\"[^<>\"]*\""
_VALUE_CELL = re.compile(_USUAL_REF + rb"(?:" + _USUAL_ATTRIBUTE + rb")*>")
_EMPTY_CELL = re.compile(_USUAL_REF_PLAIN + rb"(?:" + _USUAL_ATTRIBUTE + rb")* ?/>")
_SHARED_CELL = re.compile(
    _USUAL_REF_PLAIN
    + rb"(?:"
    + _USUAL_ATTRIBUTE
    + rb")*? t=\"s\"(?:"
    + _USUAL_ATTRIBUTE
    + rb")*>(?:<v>([0-9]{1,9})</v>)?"
)
_UNUSUAL_CELL_STARTS = (
    *(b"<c>", b"<c/", b"<c\n", b"<c\t", b"<c\r"),
    *(b":c ", b":c>", b":c/", b":c\n", b":c\t", b":c\r"),
)
_OTHER_CELL_STARTS = (b"<c>", b"<c/", b"<c\n", b"<c\t", b"<c\r")
_CELL_START = re.compile(rb"<" + _PFX + rb"c(?=[\s/>])")
_CELL_END = re.compile(rb"</" + _PFX + rb"c\s*>")
_ROW_OR_CELL = re.compile(rb"<(/?)" + _PFX + rb"(row|c)(?=[\s/>])")
_TAG_REST = re.compile(rb"((?:\s+[^\s<>=/\"']+\s*=\s*(?:\"[^<\"]*\"|'[^<']*'))*)\s*(/?)>")
_ATTRIBUTE = re.compile(rb"\s+([^\s<>=/\"']+)\s*=\s*(?:\"([^<\"]*)\"|'([^<']*)')")
_STRICT_REF = re.compile(rb"([A-Za-z]{1,3})([0-9]{1,7})")
_STRICT_ROW = re.compile(rb"[0-9]{1,7}")
_SHARED_VALUE = re.compile(
    rb"\s*(?:<"
    + _PFX
    + rb"f(?:\s[^<>]*)?(?:/>|>[^<]*</"
    + _PFX
    + rb"f\s*>))?\s*<"
    + _PFX
    + rb"v\s*>\s*([0-9]{1,9})\s*</"
    + _PFX
    + rb"v\s*>"
)
_MERGE = re.compile(rb"<" + _PFX + rb"mergeCell(?=[\s/>])")
_ITEM_START = re.compile(rb"<" + _PFX + rb"si(?=[\s/>])")
_SHEET_TAG = re.compile(rb"<" + _PFX + rb"sheet(?=[\s/>])")
_RELATIONSHIP_TAG = re.compile(rb"<" + _PFX + rb"Relationship(?=[\s/>])")
_SHEET_REL_KEYS = (b"r:id", b"relationships:id")


def _unreadable() -> EngineError:
    return EngineError(ErrorCode.WORKBOOK_UNREADABLE)


def _too_large() -> EngineError:
    return EngineError(ErrorCode.WORKBOOK_PART_TOO_LARGE)


# --- the zip file ---


class Archive:
    """The zip directory of a workbook, checked, and its parts as bounded streams.

    Two zip readers can disagree about a strange zip file. The reader this engine uses
    is written in Rust and Python's is not, so anything they could read differently is
    refused here: two parts with one name (in any letter case), a part that is encrypted
    or packed with an unusual method, and a part that unpacks to more bytes than the
    directory says. The last one matters most: the directory can say 1 KB for a part
    that unpacks to 1 GB.
    """

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._parts: dict[str, zipfile.ZipInfo] = {}
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for info in archive.infolist():
                name = info.filename.lower()
                if name in self._parts:
                    raise _unreadable()
                self._parts[name] = info
        self.unpacked_bytes = sum(info.file_size for info in self._parts.values())

    def find(self, name: str) -> zipfile.ZipInfo | None:
        """A part by name. The reader ignores letter case in part names, so this does too."""
        return self._parts.get(name.lower())

    def size(self, name: str) -> int:
        info = self.find(name)
        return info.file_size if info is not None else 0

    def chunks(self, info: zipfile.ZipInfo) -> Iterator[bytes]:
        """The unpacked bytes of one part, at most `CHUNK_BYTES` at a time.

        Unpacked here and not by `zipfile`, which stops quietly at the size the directory
        states. Unpacking more than that size is a refusal.
        """
        if info.flag_bits & _ENCRYPTED_FLAG:
            raise _unreadable()
        header = self._data[info.header_offset : info.header_offset + _LOCAL_HEADER.size]
        if len(header) != _LOCAL_HEADER.size:
            raise _unreadable()
        magic, name_bytes, extra_bytes = _LOCAL_HEADER.unpack(header)
        if magic != _LOCAL_MAGIC:
            raise _unreadable()
        start = info.header_offset + _LOCAL_HEADER.size + name_bytes + extra_bytes
        packed = memoryview(self._data)[start : start + info.compress_size]
        if len(packed) != info.compress_size:
            raise _unreadable()
        if info.compress_type == zipfile.ZIP_STORED:
            pieces: Iterator[bytes] = (
                bytes(packed[at : at + CHUNK_BYTES]) for at in range(0, len(packed), CHUNK_BYTES)
            )
        elif info.compress_type == zipfile.ZIP_DEFLATED:
            pieces = _inflate(packed)
        else:
            raise _unreadable()
        total = 0
        first = True
        for piece in pieces:
            total += len(piece)
            if total > info.file_size:
                raise _unreadable()
            if first:
                _check_encoding(piece)
                first = False
            yield piece
        if total != info.file_size:
            raise _unreadable()

    def read(self, info: zipfile.ZipInfo, limit: int) -> bytes:
        """A whole part that is known to be small."""
        if info.file_size > limit:
            raise _too_large()
        return b"".join(self.chunks(info))


def _inflate(packed: memoryview) -> Iterator[bytes]:
    """Raw deflate, with the output bounded on every call."""
    engine = zlib.decompressobj(-zlib.MAX_WBITS)
    for at in range(0, len(packed), _INFLATE_IN):
        pending = bytes(packed[at : at + _INFLATE_IN])
        while True:
            out = engine.decompress(pending, CHUNK_BYTES)
            if out:
                yield out
            pending = engine.unconsumed_tail
            # A full buffer with no input left can still have output waiting.
            if not pending and len(out) < CHUNK_BYTES:
                break
        if engine.eof:
            return
    if not engine.eof:
        raise _unreadable()


def _check_encoding(first: bytes) -> None:
    """The tags are matched as bytes, so a part must be UTF-8 or plain ASCII."""
    head = first[:256]
    if head.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in head:
        raise _unreadable()
    declared = _XML_DECLARATION.match(head.removeprefix(b"\xef\xbb\xbf").lstrip())
    if declared and declared.group(1).lower() not in (b"utf-8", b"utf8", b"us-ascii", b"ascii"):
        raise _unreadable()


# --- shared strings ---


def scan_shared_strings(chunks: Iterable[bytes], *, max_items: int, max_bytes: int) -> "array[int]":
    """An upper bound on the text length of every shared string, in item order.

    The bound is the bytes from the start of one `<si` tag to the start of the next,
    less the two tags an item needs. Text is never longer than the bytes it is written
    in. Refuses above the item cap or the byte cap. Memory: four bytes an item.
    """
    lengths: array[int] = array("I")
    carry = b""
    offset = 0  # bytes of the part before `buffer`
    previous: int | None = None
    total = 0
    for chunk in chunks:
        total += len(chunk)
        if total > max_bytes:
            raise _too_large()
        buffer = carry + chunk
        cut = buffer.rfind(b"<")
        cut = len(buffer) if cut < 0 else cut
        if len(buffer) - cut > MAX_CARRY_BYTES:
            raise _unreadable()
        for match in _ITEM_START.finditer(buffer, 0, cut):
            start = offset + match.start()
            if previous is not None:
                lengths.append(min(_LENGTH_MAX, max(0, start - previous - _ITEM_OVERHEAD)))
            previous = start
            if len(lengths) >= max_items:
                raise _too_large()
        carry = buffer[cut:]
        offset += cut
    if _ITEM_START.match(carry + b" "):
        start = offset
        if previous is not None:
            lengths.append(min(_LENGTH_MAX, max(0, start - previous - _ITEM_OVERHEAD)))
        previous = start
    if previous is not None:
        lengths.append(min(_LENGTH_MAX, max(0, total - previous - _ITEM_OVERHEAD)))
    if len(lengths) > max_items:
        raise _too_large()
    return lengths


# --- one worksheet ---


@dataclass(frozen=True)
class SheetLimits:
    most_rows: int  # the row cap plus the rows a header may sit under
    max_rows: int  # the cap as config states it, for the message
    max_columns: int
    max_cells: int
    max_merged_ranges: int
    max_shared_text_bytes: int
    max_text_mb: int


@dataclass(frozen=True)
class SheetScan:
    """What a sheet would cost to load. Counts only."""

    max_row: int  # highest row a cell with a value sits in, 1-based. 0 for an empty sheet
    max_column: int
    cells: int  # cells that can hold a value: every cell tag that is not self-closing
    merged_ranges: int
    shared_text_bytes: int  # text the cells take from shared strings, as an upper bound
    usual_form: bool  # False when the sheet was walked tag by tag


class _Totals:
    def __init__(self, limits: SheetLimits, lengths: "array[int]") -> None:
        self.limits = limits
        self.lengths = lengths
        self.max_row = 0
        self.max_column = 0
        self.cells = 0
        self.merged = 0
        self.shared_text = 0

    def add_cells(self, count: int, max_row: int, max_column: int) -> None:
        limits = self.limits
        self.cells += count
        self.max_row = max(self.max_row, max_row)
        self.max_column = max(self.max_column, max_column)
        if self.max_row > limits.most_rows:
            raise EngineError(ErrorCode.ROW_CAP_EXCEEDED, limit=limits.max_rows)
        if self.max_column > limits.max_columns:
            raise EngineError(ErrorCode.TOO_MANY_COLUMNS, limit=limits.max_columns)
        # The grid the engine builds is rows by columns, blank cells included. The count
        # is checked too: one cell reference can be written millions of times.
        if self.max_row * self.max_column > limits.max_cells or self.cells > limits.max_cells:
            raise EngineError(ErrorCode.TOO_MANY_CELLS, limit=limits.max_cells)

    def add_shared(self, indices: Iterable[bytes]) -> None:
        lengths = self.lengths
        try:
            self.shared_text += sum(map(lengths.__getitem__, map(int, indices)))
        except IndexError:
            # An index past the last shared string. The reader would refuse the cell.
            known = len(lengths)
            self.shared_text += sum(lengths[at] for at in map(int, indices) if at < known)
        if self.shared_text > self.limits.max_shared_text_bytes:
            raise EngineError(ErrorCode.WORKBOOK_TEXT_TOO_LARGE, limit_mb=self.limits.max_text_mb)

    def add_merges(self, body: bytes) -> None:
        if b"mergeCell" in body:
            self.merged += len(_MERGE.findall(body))
            if self.merged > self.limits.max_merged_ranges:
                raise _too_large()

    def result(self, usual_form: bool) -> SheetScan:
        return SheetScan(
            self.max_row, self.max_column, self.cells, self.merged, self.shared_text, usual_form
        )


def _column_number(letters: bytes) -> int:
    number = 0
    for char in letters.upper():
        number = number * 26 + (char - 64)
    return number


def _last_cell_start(buffer: bytes, end: int, usual: bool) -> int:
    """Where the last cell tag before `end` starts, or -1.

    On the fast path only the usual form is looked for. A cell in any other form sends
    the whole sheet to the slow path, wherever a piece was cut.
    """
    last = buffer.rfind(b"<c ", 0, end)
    if not usual:
        last = max(last, *(buffer.rfind(token, 0, end) for token in _OTHER_CELL_STARTS))
        if buffer.find(b":c", 0, end) >= 0:
            for match in _CELL_START.finditer(buffer, 0, end):
                last = max(last, match.start())
    return last


def _bodies(chunks: Iterable[bytes], usual: bool) -> Iterator[bytes]:
    """The part in pieces that never cut a cell in two.

    A piece ends at the last `<`. If the last cell before that is still open, the piece
    ends where that cell starts instead, so a cell and its value always arrive together.
    What is held back is at most one cell or one tag, and it is bounded.
    """
    carry = b""
    for chunk in chunks:
        buffer = carry + chunk
        cut = buffer.rfind(b"<")
        if cut < 0:
            cut = len(buffer)
        else:
            cell = _last_cell_start(buffer, cut, usual)
            if cell >= 0:
                tag_end = buffer.find(b">", cell, cut)
                closed = (tag_end > 0 and buffer[tag_end - 1 : tag_end] == b"/") or (
                    _CELL_END.search(buffer, cell, cut) is not None
                )
                if not closed:
                    cut = cell
        if len(buffer) - cut > MAX_CARRY_BYTES:
            raise _unreadable()
        if cut:
            yield buffer[:cut]
        carry = buffer[cut:]
    if carry:
        yield carry


def _scan_usual(
    chunks: Iterable[bytes], limits: SheetLimits, lengths: "array[int]"
) -> SheetScan | None:
    """The fast path. None when any cell is not written the usual way."""
    totals = _Totals(limits, lengths)
    for body in _bodies(chunks, usual=True):
        starts = body.count(b"<c ")
        # Two cheap counts rule out every other form of cell tag in most pieces. `<col`
        # and `x14:cfRule` also hold these bytes, so a piece with them is looked at closely.
        if (body.count(b"<c") != starts or b":c" in body) and any(
            token in body for token in _UNUSUAL_CELL_STARTS
        ):
            return None
        if starts:
            cells = _VALUE_CELL.findall(body)
            if len(cells) != starts and len(cells) + len(_EMPTY_CELL.findall(body)) != starts:
                return None
            if cells:
                columns = {letters for letters, _ in cells}
                rows = {digits for _, digits in cells}
                totals.add_cells(
                    len(cells),
                    max(int(digits) for digits in rows),
                    max(_column_number(letters) for letters in columns),
                )
            if b' t="s"' in body:
                indices = _SHARED_CELL.findall(body)
                if b"" in indices:
                    return None
                totals.add_shared(indices)
        totals.add_merges(body)
    return totals.result(usual_form=True)


def _attributes(text: bytes) -> dict[bytes, bytes]:
    found: dict[bytes, bytes] = {}
    for name, double, single in _ATTRIBUTE.findall(text):
        if name in found:
            raise _unreadable()
        found[name] = double or single
    return found


def _scan_any(chunks: Iterable[bytes], limits: SheetLimits, lengths: "array[int]") -> SheetScan:
    """The slow path: every row and cell tag, in order, placed the way the reader places it.

    A cell with a reference sits where the reference says. A cell without one sits after
    the cell before it, in the row the reader is in. Where the reader's choice is not
    certain (a self-closing row or cell), the larger position is taken, so the result is
    never smaller than the grid the reader would build.
    """
    totals = _Totals(limits, lengths)
    row, column = 1, 1  # where the next cell without a reference goes, 1-based
    walked = 0  # row and cell tags read so far, with or without a value
    for body in _bodies(chunks, usual=False):
        shared: list[bytes] = []
        count = max_row = max_column = 0
        for match in _ROW_OR_CELL.finditer(body):
            closing, kind = match.group(1), match.group(2)
            if closing:
                if kind == b"row":
                    row, column = row + 1, 1
                continue
            # This walk costs about a microsecond a tag. Empty tags hold no value and are
            # not counted as cells, so the walk has a bound of its own: a sheet inside the
            # caps has at most this many row tags and cells with a value.
            walked += 1
            if walked > limits.max_cells + limits.most_rows:
                raise EngineError(ErrorCode.TOO_MANY_CELLS, limit=limits.max_cells)
            rest = _TAG_REST.match(body, match.end())
            if rest is None:
                raise _unreadable()
            attributes = _attributes(rest.group(1))
            self_closing = bool(rest.group(2))
            reference = attributes.get(b"r")
            if kind == b"row":
                if reference is not None and not _STRICT_ROW.fullmatch(reference):
                    raise _unreadable()
                if reference is None:
                    row += self_closing
                else:
                    row = max(row, int(reference) + self_closing)
                continue
            at_row, at_column = row, column
            if reference is not None:
                parsed = _STRICT_REF.fullmatch(reference)
                if parsed is None:
                    raise _unreadable()
                at_row, at_column = int(parsed.group(2)), _column_number(parsed.group(1))
            column = max(column, at_column) + 1
            if self_closing:
                continue
            count += 1
            max_row, max_column = max(max_row, at_row), max(max_column, at_column)
            if attributes.get(b"t") == b"s":
                value = _SHARED_VALUE.match(body, rest.end())
                if value is None:
                    raise _unreadable()
                shared.append(value.group(1))
        if count:
            totals.add_cells(count, max_row, max_column)
        if shared:
            totals.add_shared(shared)
        totals.add_merges(body)
    return totals.result(usual_form=False)


def scan_sheet(
    chunks: Callable[[], Iterable[bytes]], limits: SheetLimits, lengths: "array[int]"
) -> SheetScan:
    """Highest row and column, cell count, merged ranges and shared text of one sheet.

    `chunks` is called once for the fast path and once more if the slow path is needed.
    Refuses, with the code of the cap that was passed, as soon as one is passed.
    """
    scan = _scan_usual(chunks(), limits, lengths)
    return scan if scan is not None else _scan_any(chunks(), limits, lengths)


# --- the workbook ---


@dataclass(frozen=True)
class WorkbookGuard:
    """A workbook whose parts passed the caps. It can scan one sheet on request."""

    archive: Archive
    shared_lengths: "array[int]"
    sheet_parts: tuple[zipfile.ZipInfo | None, ...]  # in workbook order, all sheet kinds

    def scan_sheet(self, position: int, settings: IngestSettings) -> SheetScan:
        """`position` is the sheet's place among all sheets of the workbook, 0-based."""
        info = self.sheet_parts[position] if position < len(self.sheet_parts) else None
        if info is None:
            raise _unreadable()
        limits = SheetLimits(
            most_rows=settings.max_rows + settings.header_scan_rows + 1,
            max_rows=settings.max_rows,
            max_columns=settings.max_columns,
            max_cells=settings.max_cells_xlsx,
            max_merged_ranges=settings.max_merged_ranges,
            max_shared_text_bytes=settings.max_text_mb * _MB,
            max_text_mb=settings.max_text_mb,
        )
        return _guarded(
            lambda: scan_sheet(lambda: self.archive.chunks(info), limits, self.shared_lengths)
        )


def _sheet_parts(archive: Archive, limit: int) -> tuple[zipfile.ZipInfo | None, ...]:
    """The part behind every `<sheet>` of the workbook, found the way the reader finds it."""
    workbook, relationships = archive.find(_WORKBOOK), archive.find(_WORKBOOK_RELS)
    if workbook is None or relationships is None:
        raise _unreadable()
    targets: dict[bytes, bytes] = {}
    rels = archive.read(relationships, limit)
    for match in _RELATIONSHIP_TAG.finditer(rels):
        rest = _TAG_REST.match(rels, match.end())
        if rest is None:
            raise _unreadable()
        attributes = _attributes(rest.group(1))
        identifier, target = attributes.get(b"Id"), attributes.get(b"Target")
        if identifier is None or target is None or identifier in targets:
            raise _unreadable()
        targets[identifier] = target
    parts: list[zipfile.ZipInfo | None] = []
    book = archive.read(workbook, limit)
    for match in _SHEET_TAG.finditer(book):
        rest = _TAG_REST.match(book, match.end())
        if rest is None:
            raise _unreadable()
        attributes = _attributes(rest.group(1))
        identifier = next((attributes[key] for key in _SHEET_REL_KEYS if key in attributes), None)
        target = targets.get(identifier) if identifier is not None else None
        if target is None or any(char in target for char in b"&%\\") or b".." in target:
            parts.append(None)  # only a refusal if this is the sheet that is chosen
            continue
        path = target.decode("utf-8", errors="replace").lstrip("/")
        path = path if path.lower().startswith("xl/") else "xl/" + path
        parts.append(archive.find(path))
    return tuple(parts)


def _guarded[T](work: Callable[[], T]) -> T:
    """Run `work`. A refusal passes through. Anything else is an unreadable workbook."""
    refusal: EngineError | None = None
    done = False
    result: T | None = None
    try:
        result = work()
        done = True
    except EngineError as error:
        refusal = error
    except Exception:
        # zipfile, zlib, struct or a decode error. The text of any may quote the file.
        refusal = None
    if done:
        return result  # type: ignore[return-value]
    # Raised out here, so the error that was caught is not chained to the new one.
    raise refusal if refusal is not None else _unreadable()


def guard_workbook(data: bytes, settings: IngestSettings) -> WorkbookGuard:
    """Check the zip file and the parts the reader loads when it opens the workbook."""

    def work() -> WorkbookGuard:
        check_zip_entry_count(data, settings.max_zip_entries)  # before the directory is listed
        archive = Archive(data)
        if archive.unpacked_bytes > settings.max_unpacked_mb * _MB:
            raise EngineError(
                ErrorCode.WORKBOOK_UNPACKED_TOO_LARGE, limit_mb=settings.max_unpacked_mb
            )
        # The parts the reader loads whole when it opens a workbook, besides shared
        # strings. Each is small in a real workbook and costs up to ten times its size.
        meta_limit = settings.max_meta_part_mb * _MB
        meta_parts = (_ROOT_RELS, _WORKBOOK, _WORKBOOK_RELS, _STYLES)
        if any(archive.size(name) > meta_limit for name in meta_parts):
            raise _too_large()
        lengths: array[int] = array("I")
        strings = archive.find(_SHARED_STRINGS)
        if strings is not None:
            shared_limit = settings.max_shared_strings_mb * _MB
            if strings.file_size > shared_limit:
                raise _too_large()
            lengths = scan_shared_strings(
                archive.chunks(strings),
                max_items=settings.max_shared_strings,
                max_bytes=shared_limit,
            )
        for name in (_ROOT_RELS, _STYLES):
            part = archive.find(name)
            if part is not None:
                for _ in archive.chunks(part):  # the size the directory states is the true size
                    pass
        return WorkbookGuard(archive, lengths, _sheet_parts(archive, meta_limit))

    return _guarded(work)
