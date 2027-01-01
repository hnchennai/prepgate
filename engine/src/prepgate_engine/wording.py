# SPDX-License-Identifier: Apache-2.0
"""Three words PrepGate never claims (constitution section 1, spec AC 21).

The pack prints what a person typed: the dataset name, source system, owner, purpose,
retention and keep reasons. So the words are refused where that text comes in (fix
round 1 of slice 5a, S7). The engine holds the SHA-256 of each word, lower case, not the
word: the banned-words test scans this source for the words themselves.
`tests/test_wording.py` holds this list to that test's list, so there is one list.

A word is a run of the letters A to Z in any case, the same boundary the banned-words
test uses: a hyphen, an underscore, a digit or a space around it still makes a word.
"""

import hashlib
import re
import unicodedata

BANNED_SHA256 = frozenset(
    {
        "b67c263c0379939b5a3389c0624c2837d133007be5914b49aaa4afacb6f146b6",
        "6881efc899e97d9e1e5f13239cf82d441e669b4f78b79d3fe25b86e82874e015",
        "99401a294931bb4fb58bc21f4079b18bdf37a1894e311ec1069be547d861adb9",
    }
)
_WORD = re.compile(r"[A-Za-z]+")


# Default-ignorable code points that are not marks or format characters: they render as
# nothing, so a word split by one reads as the word (Unicode DerivedCoreProperties,
# Default_Ignorable_Code_Point, the letters and unassigned ranges of it).
_IGNORABLE = re.compile("[\u115f\u1160\u3164\uffa0\ufff0-\ufff8\U000e0000-\U000e0fff]")
# Shared with the ID rule of typed text (`pii.actions`, slice 3b-1 fix round 1).
IGNORABLE = _IGNORABLE
# Marks and format characters: dropped whole, by category, not from a list.
_DROPPED_CATEGORIES = frozenset({"Mn", "Me", "Cf"})


def skeleton(text: str) -> str:
    """The text as a reader sees its letters: NFKC (full-width letters are the letters they
    stand for, and an accent typed apart joins its letter), then every mark of category Mn
    or Me, every format character (Cf) and every other default-ignorable code point taken
    out (fix round 3 of slice 5a). A word split by any invisible mark is whole again here."""
    normal = unicodedata.normalize("NFKC", text)
    kept = "".join(c for c in normal if unicodedata.category(c) not in _DROPPED_CATEGORIES)
    return _IGNORABLE.sub("", kept)


def holds_banned_word(text: str) -> bool:
    """True when the text holds one of the words once read as `skeleton`.

    Why this cannot be passed with another invisible mark: it drops marks and format
    characters by category, not from a list, so a new variation selector or joiner is
    dropped too; the few default-ignorable letters are listed with their whole ranges.
    Why it leaves real text alone: it refuses only a text whose skeleton spells a banned
    word. An accented name or Tamil or Devanagari text, whose marks are Mn, is accepted.
    Look-alike letters of other scripts (Cyrillic and the like) are not read as Latin:
    out of scope in v0.1."""
    return any(
        hashlib.sha256(word.lower().encode("ascii")).hexdigest() in BANNED_SHA256
        for word in _WORD.findall(skeleton(text))
    )
