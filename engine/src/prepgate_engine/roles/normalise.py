# SPDX-License-Identifier: Apache-2.0
"""Header text to a normal form and to tokens. No cell is read here, only the header."""

import re
import unicodedata
from dataclasses import dataclass

from prepgate_engine.settings import Dictionary

# The straight apostrophe, the curly one and the backtick.
_APOSTROPHES = re.compile("['" + chr(0x2019) + "`]")
_LETTER_SLASH_LETTER = re.compile(r"\b([A-Za-z])/([A-Za-z])\b")
_CAMEL_LOWER_UPPER = re.compile(r"([a-z0-9])([A-Z])")
# An acronym, then a word of three letters or more. `EMIs` and `IDs` are left whole.
_CAMEL_ACRONYM = re.compile(r"([A-Z]+)([A-Z][a-z]{2,})")
_OTHER = re.compile(r"[^0-9A-Za-z]+")
_LETTERS_DIGITS = re.compile(r"[a-z]+|[0-9]+")


def normalise_header(header: str) -> str:
    """Lower case, words joined by `_`. `Loan A/c No.` becomes `loan_ac_no`."""
    text = unicodedata.normalize("NFKC", header).strip()
    text = _APOSTROPHES.sub("", text)
    text = _LETTER_SLASH_LETTER.sub(r"\1\2", text)
    text = _CAMEL_ACRONYM.sub(r"\1_\2", text)
    text = _CAMEL_LOWER_UPPER.sub(r"\1_\2", text)
    return _OTHER.sub("_", text).strip("_").lower()


def raw_tokens(normalised: str) -> list[str]:
    """Split on `_` and between letters and digits."""
    return [piece for part in normalised.split("_") for piece in _LETTERS_DIGITS.findall(part)]


@dataclass(frozen=True)
class HeaderVocabulary:
    """The words the role dictionary knows as header words, after the matcher's own
    normalisation: aliases expanded, stop words and unit words left out."""

    dictionary: Dictionary
    words: frozenset[str]

    def is_header_phrase(self, header: str) -> bool:
        """True when every word of `header` is a header word, and there is at least one.

        `cust_nm`, `Loan ID` and `Loan Amount (Rs)` are. A branch name that ends in
        `Branch` is not: one known word beside unknown ones is what a data cell looks
        like. A number beside the words is left out, so `address_1` is.
        """
        tokens, _ = tokens_of(normalise_header(header), self.dictionary)
        words = [token for token in tokens if not token.isdigit()]
        return bool(words) and all(word in self.words for word in words)


def header_vocabulary(dictionary: Dictionary) -> HeaderVocabulary:
    """Every token of every synonym of every role. Numbers and single letters are left
    out: `1` and `a` are in too many cells that are not headers."""
    words: set[str] = set()
    for role in dictionary.roles:
        for synonym in role.synonyms:
            tokens, _ = tokens_of(synonym, dictionary)
            words.update(token for token in tokens if token.isalpha() and len(token) > 1)
    return HeaderVocabulary(dictionary, frozenset(words))


def tokens_of(normalised: str, dictionary: Dictionary) -> tuple[tuple[str, ...], str | None]:
    """(tokens after aliases, without stop and unit words; the first unit word's meaning)."""
    tokens: list[str] = []
    unit: str | None = None
    for token in raw_tokens(normalised):
        if token in dictionary.unit_tokens:
            unit = unit or dictionary.unit_tokens[token]
            continue
        token = dictionary.token_aliases.get(token, token)
        if token in dictionary.stop_tokens:
            continue
        tokens.append(token)
    return tuple(tokens), unit
