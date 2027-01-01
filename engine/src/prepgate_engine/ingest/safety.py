# SPDX-License-Identifier: Apache-2.0
"""Is this text safe to show as a name? Used for header cells and sheet names.

A header is file content. In a file with no header row, the first data row would be
taken for one and shown on screen. So every name passes this test before it is used,
and a name that fails is replaced by its position. Its text is kept nowhere.

The test looks at the cell with every separator removed and case folded. A mobile
number typed with a space, an Aadhaar number typed 4-4-4 and a PAN in lower case are
the same data as their plain forms, so they are judged as their plain forms.

Patterns come from config in three lists. A PAN is looked for anywhere in the cell. An
IFSC must be the whole cell: day-bucket headers such as `overdue_0_30_days` are common
in lender tapes, and they hold four letters, a zero and six more characters.

What this test cannot tell: a single plain word. A name such as a city or a surname
passes it. The row rule in `structure.py` refuses a row made of such words, and PII
detection on header names arrives with slice 3a.
"""

import unicodedata

from prepgate_engine.parsing import looks_like_date, looks_like_number
from prepgate_engine.settings import IngestSettings, ParsingSettings

# Control, surrogate, private use, unassigned and format characters. A format character
# (zero width, bidi override) shows as nothing and can hide or reorder what is shown.
_NEVER_SHOWN = ("Cc", "Cs", "Co", "Cn", "Cf")
_FORMAT = "Cf"


def strip_format_characters(text: str) -> str:
    return "".join(char for char in text if unicodedata.category(char) != _FORMAT)


def one_line(text: str) -> str:
    """Header text as it is used everywhere: Unicode format characters removed, trimmed,
    every run of white space as one space. A header typed on two lines in a spreadsheet
    cell is still one name."""
    return " ".join(strip_format_characters(text).split())


def folded(text: str) -> str:
    """Letters and digits only, compatibility forms unified, case folded, and every
    decimal digit of any script as 0 to 9. `ZZZPZ 9999-Z` becomes `zzzpz9999z`."""
    out: list[str] = []
    for char in unicodedata.normalize("NFKC", text).casefold():
        digit = unicodedata.decimal(char, None)
        if digit is not None:
            out.append(str(digit))
        elif char.isalnum():
            out.append(char)
    return "".join(out)


DIGIT_BREAK = "|"


def folded_with_digit_breaks(text: str) -> str:
    """As `folded`, with a `|` where separators stood between two digits. `31_60` becomes
    `31|60`, and `ZZZPZ 9999-Z` is still `zzzpz9999z`. A pattern that asks for four digits
    in a row then finds a number written together, and not two numbers side by side."""
    out: list[str] = []
    after_digit = separated = False
    for char in unicodedata.normalize("NFKC", text).casefold():
        digit = unicodedata.decimal(char, None)
        if digit is not None:
            if after_digit and separated:
                out.append(DIGIT_BREAK)
            out.append(str(digit))
            after_digit, separated = True, False
        elif char.isalnum():
            out.append(char)
            after_digit, separated = False, False
        else:
            separated = True
    return "".join(out)


def reads_as_pattern(text: str) -> bool:
    """True when Polars would not take `text` as the name of one column. A name that
    starts with `^` and ends with `$` is a pattern to it, and `*` is every column. A
    column called `^status$` would be read as the column `status`, and its own cells
    would never be looked at."""
    return text == "*" or (text.startswith("^") and text.endswith("$"))


def is_safe_label(text: str, settings: IngestSettings, parsing: ParsingSettings) -> bool:
    """True when `text`, already trimmed and not empty, may be shown as a name."""
    if len(text) > settings.header_max_chars:
        return False
    if any(unicodedata.category(char) in _NEVER_SHOWN for char in text):
        return False
    compatible = unicodedata.normalize("NFKC", text)
    if any(char in text or char in compatible for char in settings.header_forbid_chars):
        return False
    plain = folded(text)
    if sum(char.isnumeric() for char in plain) > settings.header_max_digits:
        return False
    if any(pattern.search(plain) for pattern in settings.header_forbid_anywhere):
        return False
    if any(pattern.fullmatch(plain) for pattern in settings.header_forbid_whole_cell):
        return False
    if settings.header_forbid_digits_together:
        kept = folded_with_digit_breaks(text)
        if any(pattern.search(kept) for pattern in settings.header_forbid_digits_together):
            return False
    return not (looks_like_number(text, parsing) or looks_like_date(text, parsing))
