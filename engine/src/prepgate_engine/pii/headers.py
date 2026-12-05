# SPDX-License-Identifier: Apache-2.0
"""Header hints: which PII class a header names, if any. Only header text is read.

A header is turned into tokens the way the role matcher does it (camel case split,
aliases such as `nm` to `name`). A hint is a run of whole tokens, in order. A header
that also holds a block phrase of the class is not a hint for it: `pan_verified_flag`
names a flag, not a PAN.
"""

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

from prepgate_engine.ingest.safety import strip_format_characters
from prepgate_engine.pii.config import CLASS_IDS, PiiClass, Recognisers
from prepgate_engine.pii.text_scanner import TextScanner
from prepgate_engine.roles.normalise import normalise_header, raw_tokens
from prepgate_engine.settings import Dictionary

# When a header hints at two classes, the first in this order wins. A person word such
# as `borrower` is the weakest hint: `BorrowerEmail` is an email.
_HINT_ORDER = (
    "email",
    "pan",
    "aadhaar",
    "ifsc",
    "quasi_dob",
    "quasi_pin_code",
    "quasi_gender",
    "address",
    "mobile",
    "free_text",
    "bank_account",
    "name",
)


def header_tokens(header: str, dictionary: Dictionary) -> tuple[str, ...]:
    """Lower-case tokens with the dictionary's aliases applied. Stop words are left out."""
    raw = raw_tokens(normalise_header(header))
    # `A C No` is how `A/c No` is typed with no slash. The pair is read as one word
    # before the stop words go: `a` alone is a stop word (fix round 1, S6).
    joined: list[str] = []
    for token in raw:
        if token == "c" and joined and joined[-1] == "a":
            joined[-1] = "ac"
        else:
            joined.append(token)
    tokens = [dictionary.token_aliases.get(token, token) for token in joined]
    return tuple(token for token in tokens if token not in dictionary.stop_tokens)


def _has_run(tokens: tuple[str, ...], phrase: tuple[str, ...]) -> bool:
    width = len(phrase)
    return any(tokens[start : start + width] == phrase for start in range(len(tokens) - width + 1))


def _aliased(phrase: tuple[str, ...], dictionary: Dictionary) -> tuple[str, ...]:
    return tuple(dictionary.token_aliases.get(token, token) for token in phrase)


@dataclass(frozen=True)
class HeaderHint:
    """What one header says. `hinted` is the class it names. `blocked` lists classes whose
    hint word is there beside a block word. `stops` lists every class one of whose block
    words is in the header, hint or no hint: `Customer ID` stops a tag as mobile that
    would rest on the values alone."""

    hinted: str | None
    blocked: tuple[str, ...]
    stops: tuple[str, ...] = ()


def _matches(tokens: tuple[str, ...], item: PiiClass, dictionary: Dictionary) -> tuple[bool, bool]:
    hinted = any(_has_run(tokens, _aliased(phrase, dictionary)) for phrase in item.header_hints)
    blocked = any(_has_run(tokens, _aliased(phrase, dictionary)) for phrase in item.header_blocks)
    return hinted, blocked


def header_hint(header: str, recognisers: Recognisers, dictionary: Dictionary) -> HeaderHint:
    tokens = header_tokens(header, dictionary)
    if not tokens:
        return HeaderHint(None, ())
    hinted: str | None = None
    blocked: list[str] = []
    stops: list[str] = []
    for class_id in _HINT_ORDER:
        found, stopped = _matches(tokens, recognisers.of(class_id), dictionary)
        if stopped:
            stops.append(class_id)
        if found and stopped:
            blocked.append(class_id)
        elif found and hinted is None:
            hinted = class_id
    return HeaderHint(hinted, tuple(blocked), tuple(stops))


assert set(_HINT_ORDER) <= set(CLASS_IDS)


_JOINERS = re.compile(r"[_./|:;,()\[\]{}]")
# Every separator but the dot and the `@`, for the form in which an email is looked for.
_NOT_EMAIL_CHARS = re.compile(r"[^0-9A-Za-z.@]+")
_AT_WORD = re.compile(r"(?<![0-9A-Za-z])at(?![0-9A-Za-z])", re.IGNORECASE)
_DOT_WORD = re.compile(r"(?<![0-9A-Za-z])dot(?![0-9A-Za-z])", re.IGNORECASE)
_TOKEN = re.compile(r"[0-9A-Za-z]+")
NUMBER_WORDS = frozenset(
    {"zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"}
)
# A header with this many one-character words is letters or digits typed apart.
SINGLE_CHARACTER_TOKENS_MOST = 2
# A header with this many number words is a number spelled out.
NUMBER_WORDS_MOST = 4


def header_scan(scanner: TextScanner) -> Callable[[str], bool]:
    """A test for one header cell: does it carry an ID, in any form a person might type?

    The cell is read as typed, and again with `_` and brackets turned into spaces: an
    underscore is a word character, so `ifsc_ABCD0123456` has no word break before the
    code. A day bucket such as `overdue_0_30_days` still has a space after its zero and
    is not an IFSC.

    Fix round 1, S2. It is read three more ways:
    - with every space, separator and zero-width character taken out, so a PAN typed one
      character apart is a PAN again;
    - with the words `at` and `dot` read as `@` and `.`, then squeezed the same way;
    - by its words: three or more one-character words, or five or more number words,
      hide the header whatever they spell.

    What is left: a personal name as a header, with or without a year after it, reads
    like any other words. Nothing here can tell `ravi_kumar` from `branch_manager`.
    """

    def carries(text: str) -> bool:
        plain = unicodedata.normalize("NFKC", strip_format_characters(text))
        spaced = _JOINERS.sub(" ", plain)
        if scanner.scan(text) or scanner.scan(plain) or scanner.scan(spaced):
            return True
        tokens = _TOKEN.findall(plain.replace("_", " "))
        if sum(len(token) == 1 for token in tokens) > SINGLE_CHARACTER_TOKENS_MOST:
            return True
        if sum(token.lower() in NUMBER_WORDS for token in tokens) > NUMBER_WORDS_MOST:
            return True
        squeezed = "".join(_TOKEN.findall(plain.replace("_", "")))
        worded = _DOT_WORD.sub(".", _AT_WORD.sub("@", plain.replace("_", " ")))
        as_email = _NOT_EMAIL_CHARS.sub("", worded)
        return bool(scanner.scan(squeezed) or scanner.scan(as_email))

    return carries
