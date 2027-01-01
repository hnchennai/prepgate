# SPDX-License-Identifier: Apache-2.0
"""Normalisers: one spelling per value, used as the input of the token hash only.

Each is a Polars expression over a text column. The result is never written to the
frame or to any file, so it is not a transform and needs no lineage event. Equal values
in different formats give equal text here, and so equal tokens (spec AC 7).

`valid_expr` says which cells of a column validate as their class. A cell that does not
is still masked, with a token marked INVALID (spec decision D17). Nothing is repaired.
"""

import re
import sys
import unicodedata

import polars as pl

from prepgate_engine.parsing import trimmed
from prepgate_engine.pii.config import Recognisers, rust_pattern
from prepgate_engine.pii.validators import verhoeff_expr, verhoeff_valid

# class id -> the versioned name of its normaliser, as lineage records it.
NORMALISERS = {
    "pan": "pan/v1",
    "aadhaar": "aadhaar/v1",
    "mobile": "mobile/v1",
    "email": "email/v1",
    "bank_account": "bank_account/v1",
    "ifsc": "ifsc/v1",
    "name": "name/v1",
    "address": "address/v1",
}
GENERIC = "generic/v1"
_MOBILE = "[6-9][0-9]{9}"


def generic_expr(value: pl.Expr) -> pl.Expr:
    """Trim, one space between words, lower case. For cells that do not validate."""
    return trimmed(value).str.replace_all(r"\s+", " ").str.to_lowercase()


def normalise_expr(class_id: str, value: pl.Expr) -> pl.Expr:
    """The cell as its class writes it once. Null stays null."""
    text = trimmed(value)
    if class_id in ("pan", "ifsc"):
        return text.str.to_uppercase()
    if class_id in ("aadhaar", "bank_account"):
        # Leading zeros of an account stay: they are part of the number.
        return text.str.replace_all(r"[ \-]", "")
    if class_id == "mobile":
        digits = text.str.replace_all(r"[ .\-()]", "").str.replace(r"^\+91", "")
        # `91` and `0` are dropped only when a whole mobile number follows.
        return digits.str.replace(rf"^91({_MOBILE})$", "${1}").str.replace(
            rf"^0({_MOBILE})$", "${1}"
        )
    if class_id == "email":
        return text.str.to_lowercase()
    if class_id in ("name", "address"):
        return generic_expr(value)
    raise KeyError(class_id)


def valid_expr(class_id: str, value: pl.Expr, recognisers: Recognisers) -> pl.Expr:
    """True where the trimmed cell validates as `class_id`. Never null."""
    pattern = recognisers.of(class_id).cell
    if class_id not in NORMALISERS:
        raise KeyError(class_id)
    if class_id in ("name", "address") or pattern is None:
        # No pattern says what a name or an address is. Every cell is taken as one.
        return pl.lit(True)
    text = trimmed(value)
    ok = text.str.contains(rust_pattern(pattern)).fill_null(False)
    if recognisers.of(class_id).validator == "verhoeff":
        ok = ok & verhoeff_expr(text)
    return ok


# Every decimal digit Unicode knows (category Nd) that is not ASCII, as its ASCII digit.
# NFKC folds full-width and mathematical digits only (fix round 2, R2).
_OTHER_DIGITS = [
    chr(code) for code in range(0x80, sys.maxunicode + 1) if unicodedata.category(chr(code)) == "Nd"
]
_ASCII_DIGITS = [str(unicodedata.digit(char)) for char in _OTHER_DIGITS]
# Characters that print nothing or only mark another: format characters, combining marks
# (a keycap's U+20E3 among them), variation selectors and the byte order mark.
_ZERO_WIDTH = "[\\p{Cf}\\p{Mn}\\p{Me}\ufeff]"
# Marks between two digits that are read as a space: dots and their kind, slash, colon,
# comma, tab, newline, the line separator, hyphens and dashes, and the minus sign.
_BETWEEN_DIGITS = "([0-9])[.\u00b7_/:,\t\n\r\u2028\u2029\u2010-\u2015\u2212]([0-9])"
LONG_RUN = 10


def scan_copy_expr(value: pl.Expr) -> pl.Expr:
    """A second spelling of a cell, for the scanners only (fix round 1, S1). It is never
    written anywhere. Every decimal digit of any script becomes ASCII, characters that
    print nothing or only mark another are taken out, a dot, comma, dash, tab, newline
    or a like mark between two digits becomes a space (fix round 2, R2), and
    a run of ten or more digits glued to letters is set apart from them. A pattern that
    reads this copy and not the cell marks the cell as a hit all the same."""
    text = (
        value.str.normalize("NFKC")
        .str.replace_all(_ZERO_WIDTH, "")
        .str.replace_many(_OTHER_DIGITS, _ASCII_DIGITS)
    )
    # Twice: a match consumes the digit the next one would start from.
    text = text.str.replace_all(_BETWEEN_DIGITS, "${1} ${2}").str.replace_all(
        _BETWEEN_DIGITS, "${1} ${2}"
    )
    run = f"[0-9]{{{LONG_RUN},}}"
    return text.str.replace_all(rf"([^0-9\s+])({run})", "${1} ${2}").str.replace_all(
        rf"({run})([^0-9\s])", "${1} ${2}"
    )


def scan_copy(text: str) -> str:
    """The same copy for one piece of text a person typed, such as a keep reason."""
    return pl.DataFrame({"t": [text]}).select(scan_copy_expr(pl.col("t"))).item()


def scan_copies(texts: list[str]) -> list[str]:
    """`scan_copy` of many texts in one pass: one frame, not one per text."""
    if not texts:
        return []
    frame = pl.DataFrame({"t": texts}, schema={"t": pl.String})
    return frame.select(scan_copy_expr(pl.col("t"))).to_series().to_list()


# --- The compact form (fix round 2, R3) ---
# Digit groups in a spelling no pattern reads (`95 10 49 04 95`, `(89026) 73043`,
# `79382-x-57735`) are joined: separators between two digits are taken out, and so is a
# lone letter set between separators. Dates, times and amounts with paise are kept out
# first, so that a date and a time do not join into twelve digits. Read from the scan
# copy, for the scanners only, never written.
_SEP = r"[\s.\-_/:,()+\[\]]"
_BARRIERS = (
    r"(?:^|[^0-9])[0-9]{1,2}[/.\-][0-9]{1,2}[/.\-](?:[0-9]{4}|[0-9]{2})(?:[^0-9]|$)",
    r"(?:^|[^0-9])[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[^0-9]|$)",
    r"(?:^|[^0-9])[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?(?:[^0-9]|$)",
    r"(?:^|[^0-9])[0-9][0-9,]*\.[0-9]{1,2}(?:[^0-9.]|$)",
)
_MERGE_PASSES = 4  # each pass joins neighbouring groups: sixteen groups in four
# Upper case only: a token body is lower-case base32 and can hold the PAN shape.
_GLUED_PAN = r"[A-Z]{3}[ABCFGHJLPT][A-Z][0-9]{4}[A-Z]"
_CUE = r"(?i)(?:a/c|acct|account|(?:^|[^a-z])ac)"
_COMPACT_CANDIDATE = rf"[0-9]{{9,}}|{_GLUED_PAN}"


def compact_expr(copy: pl.Expr) -> pl.Expr:
    """The compact form of a scan copy. See the note above."""
    text = copy
    for barrier in _BARRIERS:
        text = text.str.replace_all(barrier, " | ")
    text = text.str.replace_all(rf"([0-9]){_SEP}+\p{{L}}{_SEP}+([0-9])", "${1}${2}")
    for _ in range(_MERGE_PASSES):
        text = text.str.replace_all(rf"([0-9]){_SEP}+([0-9])", "${1}${2}")
    return text


def compact_candidate_expr(compact: pl.Expr) -> pl.Expr:
    """True where the compact form may hold an ID: a run of nine digits or more, or the
    shape of a PAN with letters glued before it. `compact_ids` decides."""
    return compact.str.contains(_COMPACT_CANDIDATE).fill_null(False)


_RUN = re.compile(r"[0-9]+")
_PAN_IN = re.compile(rf"{_GLUED_PAN}(?![A-Za-z0-9])")
_ACCOUNT = re.compile(
    rf"{_CUE}(?:[ .]?no\.?|[ ]?number)?[^0-9A-Za-z]{{0,3}}([0-9]{{9,18}})(?![0-9])"
)


def compact_ids(compact: str) -> list[tuple[str, str]]:
    """(class, value key) of every ID the compact form holds: ten digits starting 6 to 9
    (after leading zeros or 91), twelve digits that pass Verhoeff, nine to eighteen
    digits after an account cue, a PAN with letters glued before it. Keys as `id_key`."""
    found: list[tuple[str, str]] = []
    for match in _RUN.finditer(compact):
        run = match.group()
        bare = run.lstrip("0")
        if len(bare) == 12 and bare.startswith("91") and bare[2] in "6789":
            found.append(("mobile", bare[2:]))
        elif len(bare) == 10 and bare[0] in "6789":
            found.append(("mobile", bare))
        elif len(run) == 12 and verhoeff_valid(run):
            found.append(("aadhaar", run))
    found += [("bank_account", match.group(1)) for match in _ACCOUNT.finditer(compact)]
    found += [("pan", match.group().upper()) for match in _PAN_IN.finditer(compact)]
    return found


def id_key(pii_class: str, piece: str) -> tuple[str, str]:
    """One key per ID, whatever its spelling: digits for the digit classes (a mobile by
    its last ten), upper case for PAN and IFSC, lower case for email."""
    if pii_class in ("mobile", "aadhaar", "bank_account"):
        digits = "".join(char for char in piece if char.isascii() and char.isdigit())
        return pii_class, digits[-10:] if pii_class == "mobile" else digits
    if pii_class == "email":
        return pii_class, piece.lower()
    return pii_class, piece.upper()
