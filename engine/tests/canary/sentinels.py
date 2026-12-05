# SPDX-License-Identifier: Apache-2.0
"""Canary sentinels. The single source of truth for every leak test.

Every value here is made up and planted in `fixtures/canary_tape.csv`. None belongs
to a real person. If one of them shows up in a log, an error, lineage, the manifest,
an export or the pack, raw data has leaked.

To reuse in a later slice:

    from canary.sentinels import assert_no_sentinels
    assert_no_sentinels([captured.out, captured.err, out_dir])

The check is a case-blind search of text and of raw file bytes. A compressed file
(xlsx, parquet, most PDFs) hides its text from a byte search. For those, pass the
extracted text or the cell values as well as the path.
"""

from collections.abc import Iterable
from pathlib import Path

CANARY_FIXTURE = Path(__file__).parent / "fixtures" / "canary_tape.csv"

SENTINELS: dict[str, str] = {
    "pan": "ZZZPZ9999Z",
    "mobile": "9000000001",
    "email": "canary.sentinel@example.invalid",
    "twelve_digit_id": "999900009999",
    "name": "Zebediah Quixote-Canary",
    # Mutated forms, added when ingest began to read cells (slice 2a-i). The same made-up
    # values as above, written the way real files write them. The search is case-blind,
    # so upper and lower case forms of every entry are covered too.
    "pan_spaced": "ZZZPZ 9999 Z",
    "pan_hyphenated": "ZZZPZ-9999-Z",
    "mobile_spaced": "90000 00001",
    "mobile_hyphenated": "90000-00001",
    "mobile_scientific": "9.000000001E+09",
    "twelve_digit_id_spaced": "9999 0000 9999",
    "twelve_digit_id_hyphenated": "9999-0000-9999",
    "twelve_digit_id_scientific": "9.99900009999E+11",
    "name_spaced_out": "Zebediah  Quixote Canary",
    # Slice 3a-1: PII detection reads every cell against every pattern. A 12-digit id with
    # a correct Verhoeff check digit (the one above fails it), a bank account, an IFSC and
    # an address, each in the forms a file writes them.
    "aadhaar_valid": "999911110005",
    "aadhaar_valid_spaced": "9999 1111 0005",
    "aadhaar_valid_hyphenated": "9999-1111-0005",
    "bank_account": "900000000000001",
    "bank_account_spaced": "9000 0000 0000 001",
    "bank_account_hyphenated": "9000-0000-0000-001",
    "bank_account_scientific": "9.00000000000001E+14",
    "ifsc": "ZZZZ0CANARY",
    "address": "99 Canary Sentinel Lane, Zebediah Nagar 999999",
}

type Source = str | bytes | Path


def _texts(source: Source) -> Iterable[tuple[str, str]]:
    if isinstance(source, str):
        yield "text", source
    elif isinstance(source, bytes):
        yield "bytes", source.decode("latin-1")
    elif source.is_dir():
        for path in sorted(p for p in source.rglob("*") if p.is_file()):
            yield str(path), path.read_bytes().decode("latin-1")
    else:
        yield str(source), source.read_bytes().decode("latin-1")


def find_sentinels(sources: Iterable[Source]) -> list[tuple[str, str]]:
    """Every (where, sentinel name) hit. A str is text. A Path is a file or a folder."""
    hits: list[tuple[str, str]] = []
    for source in sources:
        for where, text in _texts(source):
            lowered = text.lower()
            hits.extend(
                (where, name) for name, value in SENTINELS.items() if value.lower() in lowered
            )
    return hits


def assert_no_sentinels(sources: Iterable[Source]) -> None:
    hits = find_sentinels(sources)
    assert not hits, f"canary sentinels leaked: {hits}"
