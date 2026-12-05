# SPDX-License-Identifier: Apache-2.0
"""Sniffing the container from its first bytes. Spec AC 1 and 2, scenario 9.

No binary file is committed. Each odd file is built here from a few explained bytes.
"""

import io
import struct
import zipfile

import pytest
import xlsxwriter

from helpers import REPO_CONFIG
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.sniff import Container, choose_encoding, sniff
from prepgate_engine.settings import load_ingest_settings

SETTINGS = load_ingest_settings(load_config(REPO_CONFIG))
OLE2_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")


def ole2_file(entry_names: list[str]) -> bytes:
    """A minimal OLE2 compound file: the 512-byte header, then one directory sector.

    The header says sectors are 512 bytes (shift 9) and the directory starts in sector 0.
    Each directory entry is 128 bytes: the name in UTF-16LE, then its length in bytes.
    """
    header = bytearray(512)
    header[0:8] = OLE2_MAGIC
    struct.pack_into("<H", header, 30, 9)  # sector shift
    struct.pack_into("<i", header, 48, 0)  # first directory sector
    directory = bytearray()
    for name in entry_names:
        entry = bytearray(128)
        encoded = (name + "\x00").encode("utf-16-le")
        entry[0 : len(encoded)] = encoded
        struct.pack_into("<H", entry, 64, len(encoded))
        directory += entry
    directory += bytes(512 - len(directory) % 512)
    return bytes(header) + bytes(directory)


def small_workbook() -> bytes:
    buffer = io.BytesIO()
    workbook = xlsxwriter.Workbook(buffer, {"in_memory": True})
    sheet = workbook.add_worksheet("loans")
    sheet.write_string(0, 0, "loan_id")
    sheet.write_string(1, 0, "L-1")
    workbook.close()
    return buffer.getvalue()


def with_zip_entry(data: bytes, name: str, content: bytes) -> bytes:
    buffer = io.BytesIO(data)
    with zipfile.ZipFile(buffer, "a") as archive:
        archive.writestr(name, content)
    return buffer.getvalue()


def refused(data: bytes) -> ErrorCode:
    with pytest.raises(EngineError) as caught:
        sniff(data)
    return caught.value.code


def test_sniff_zip_is_xlsx_and_plain_text_is_csv() -> None:
    assert sniff(small_workbook()) is Container.XLSX
    assert sniff(b"loan_id,amount\nL-1,100\n") is Container.CSV
    assert sniff(b"\xef\xbb\xbfloan_id,amount\nL-1,100\n") is Container.CSV


def test_sniff_ole2_with_encrypted_package_is_refused_as_encrypted() -> None:
    """A password-protected XLSX is an OLE2 file that holds these two streams."""
    data = ole2_file(["Root Entry", "EncryptedPackage", "\x06DataSpaces", "EncryptionInfo"])
    assert refused(data) is ErrorCode.WORKBOOK_ENCRYPTED


def test_legacy_xls_is_refused_as_unsupported() -> None:
    assert refused(ole2_file(["Root Entry", "Workbook"])) is ErrorCode.UNSUPPORTED_FILE_TYPE


def test_workbook_with_macros_is_refused_as_unsupported() -> None:
    """An .xlsm is a zip like .xlsx. It differs by a macro part or a macro content type."""
    with_part = with_zip_entry(small_workbook(), "xl/vbaProject.bin", b"\x00")
    assert refused(with_part) is ErrorCode.UNSUPPORTED_FILE_TYPE

    source = zipfile.ZipFile(io.BytesIO(small_workbook()))
    retyped = io.BytesIO()
    with zipfile.ZipFile(retyped, "w") as archive:
        for item in source.infolist():
            content = source.read(item.filename)
            if item.filename == "[Content_Types].xml":
                content = content.replace(
                    b"spreadsheetml.sheet.main+xml", b"ms-excel.sheet.macroEnabled.main+xml"
                )
            archive.writestr(item.filename, content)
    assert refused(retyped.getvalue()) is ErrorCode.UNSUPPORTED_FILE_TYPE


def test_zip_that_is_not_a_workbook_is_refused() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notes.txt", "hello")
    assert refused(buffer.getvalue()) is ErrorCode.UNSUPPORTED_FILE_TYPE
    assert refused(b"PK\x03\x04 not really a zip") is ErrorCode.UNSUPPORTED_FILE_TYPE


def test_csv_utf16_is_refused_as_unsupported_encoding() -> None:
    assert refused("loan_id,amount\nL-1,100\n".encode("utf-16")) is ErrorCode.ENCODING_UNSUPPORTED
    assert refused(b"loan_id,amount\nL-1,\x00100\n") is ErrorCode.ENCODING_UNSUPPORTED


def test_encoding_is_bom_then_strict_utf8_then_windows_1252() -> None:
    curly = chr(0x2019)  # a curly quote, which Windows-1252 holds and Latin-1 does not
    text = f"name\ncaf{chr(0xE9)} {curly}quoted{curly}\n"
    assert choose_encoding(b"\xef\xbb\xbf" + text.encode("utf-8"), SETTINGS) == (
        "utf-8",
        True,
        "bom",
    )
    assert choose_encoding(text.encode("utf-8"), SETTINGS) == ("utf-8", False, "strict_decode")
    assert choose_encoding(text.encode("cp1252"), SETTINGS) == ("windows-1252", False, "fallback")
    with pytest.raises(EngineError) as caught:
        choose_encoding(b"name\ncaf\xe9 \x81\n", SETTINGS)  # 0x81 is undefined in Windows-1252
    assert caught.value.code is ErrorCode.ENCODING_UNSUPPORTED
