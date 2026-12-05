# SPDX-License-Identifier: Apache-2.0
"""What kind of file is this? Decided from its bytes, never from its name.

Refusals happen here, before any parser sees the file: legacy `.xls`, a workbook with a
password, a workbook with macros, a zip that is not a workbook, UTF-16 text.
"""

import io
import zipfile
from enum import StrEnum

from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.settings import IngestSettings

ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
OLE2_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")
UTF8_BOM = b"\xef\xbb\xbf"
UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
# A password-protected XLSX is an OLE2 file with these two streams. Names are UTF-16LE.
_ENCRYPTED_NAMES = tuple(
    name.encode("utf-16-le") for name in ("EncryptedPackage", "EncryptionInfo")
)
_NUL_SCAN_BYTES = 64 * 1024
_DIRECTORY_RECORD = b"PK\x01\x02"
_CONTENT_TYPES = "[Content_Types].xml"
_WORKBOOK_PART = "xl/workbook.xml"
_MACRO_PART = "xl/vbaProject.bin"
_MAX_PART_READ = 1024 * 1024


class Container(StrEnum):
    CSV = "csv"
    XLSX = "xlsx"


def _is_plain_workbook(data: bytes) -> bool:
    """True for an XLSX zip without macros. Reads the zip directory and one small part."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            if _CONTENT_TYPES not in names or _WORKBOOK_PART not in names:
                return False
            if _MACRO_PART in names:
                return False
            with archive.open(_CONTENT_TYPES) as part:
                types = part.read(_MAX_PART_READ)
            return b"macroEnabled" not in types
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError, NotImplementedError, EOFError):
        return False


def check_zip_entry_count(data: bytes, limit: int) -> None:
    """Refuse a zip file with more members than `limit`, before any zip reader lists it.

    Every member has one record in the zip directory, and every record starts with the
    same four bytes. Counting those bytes costs a scan and no memory. It can only count
    too many, never too few: both zip readers need the four bytes to read a record. A
    reader that lists 450,000 empty members first has already spent the memory.
    """
    if data.count(_DIRECTORY_RECORD) > limit:
        raise EngineError(ErrorCode.WORKBOOK_TOO_MANY_PARTS, limit=limit)


def sniff(data: bytes, *, max_zip_entries: int | None = None) -> Container:
    """The container type, or a refusal with a fixed message."""
    if data.startswith(ZIP_MAGICS):
        if max_zip_entries is not None:
            check_zip_entry_count(data, max_zip_entries)
        if _is_plain_workbook(data):
            return Container.XLSX
        raise EngineError(ErrorCode.UNSUPPORTED_FILE_TYPE)
    if data.startswith(OLE2_MAGIC):
        if any(name in data for name in _ENCRYPTED_NAMES):
            raise EngineError(ErrorCode.WORKBOOK_ENCRYPTED)
        raise EngineError(ErrorCode.UNSUPPORTED_FILE_TYPE)
    if data.startswith(UTF16_BOMS) or b"\x00" in data[:_NUL_SCAN_BYTES]:
        raise EngineError(ErrorCode.ENCODING_UNSUPPORTED)
    return Container.CSV


def _decodes(data: bytes, encoding: str) -> bool:
    try:
        data.decode(encoding, errors="strict")
    except (UnicodeDecodeError, LookupError):
        return False
    return True


def choose_encoding(data: bytes, settings: IngestSettings) -> tuple[str, bool, str]:
    """(encoding, has BOM, basis). Basis is `bom`, `strict_decode` or `fallback`.

    Honest limit: nearly any byte stream decodes as Windows-1252, so `fallback` means
    "not UTF-8", not "known to be Windows-1252". The decode loses no byte either way.
    """
    if data.startswith(UTF8_BOM):
        if _decodes(data[len(UTF8_BOM) :], "utf-8"):
            return "utf-8", True, "bom"
        raise EngineError(ErrorCode.ENCODING_UNSUPPORTED)
    if _decodes(data, "utf-8"):
        return "utf-8", False, "strict_decode"
    for encoding in settings.fallback_encodings:
        if _decodes(data, encoding):
            return encoding, False, "fallback"
    raise EngineError(ErrorCode.ENCODING_UNSUPPORTED)
