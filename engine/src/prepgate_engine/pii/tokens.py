# SPDX-License-Identifier: Apache-2.0
"""Tokens: a keyed hash of a normalised value, one way (spec decisions D2 and D19).

    message = scheme 0x00 workspace id 0x00 domain 0x00 normalised value (UTF-8)
    token   = PREFIX "_" lower(base32(HMAC-SHA256(workspace key, message)))[0:length]
              or the next `length` characters, where those read as an ID (see below)

The domain is the PII class, or the class and `/invalid` for a cell that does not
validate. So the same digits as a mobile and as an account give different tokens, and
the same mobile in two columns or inside a remark gives the same one.

About one token in 24 million reads as an ID on its own, nearly always ten digits in a row
that read as a mobile number, and the residual scan stops the run for it. Such a token takes
the next `length` characters of the same hash instead. The arithmetic, and the one case in
which a token already given out changes, are in engine/README.md, "Tokens".

Masking is one way. Nothing in this module, in the engine or on disk takes a token and
gives a value. The key is read from the secret store by the mask step, handed to one
`Tokeniser`, and gone when that step returns. The pairs of value and token a `Tokeniser`
holds for its collision check live in memory only and go with it.
"""

import base64
import hmac
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import polars as pl

from prepgate_engine.config import LoadedConfig
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.pii.normalise import NORMALISERS, compact_ids
from prepgate_engine.settings import _load, _Reader, _Refused

MASKING_FILE = "pii/masking.yaml"
SCHEME = "prepgate/token/v1"
# As lineage names the scheme: hash, alphabet, version. The length is added per run.
SCHEME_LABEL = "hmac-sha256/b32"
TOKEN_LENGTH_LEAST = 12
REASON_CHARS_MOST = 200
INVALID_DOMAIN = "/invalid"
_BASE32 = frozenset("abcdefghijklmnopqrstuvwxyz234567")
_HASH_CHARS = 52  # a SHA-256 in base32, without its padding
_MANY_DIGITS = re.compile(r"[0-9]{9}")


@dataclass(frozen=True)
class MaskingSettings:
    version: str
    scheme: str
    length: int
    invalid_marker: str
    prefixes: dict[str, str]
    redact_marker: str
    ifsc_keep_first: int
    ifsc_mask_char: str
    reason_max_chars: int
    redact_column_share: float = 0.2
    unclassified_text_action: str = "redact"
    mixed_action: str = "redact"

    @property
    def scheme_label(self) -> str:
        return f"{SCHEME_LABEL}/{self.length}/v1"

    @property
    def token_shape(self) -> re.Pattern[str]:
        """What a token looks like. Raw text can look like one too, so this alone never says
        that a piece of text is a token: the mask step also has to have written it there."""
        prefixes = "|".join(sorted(self.prefixes.values()))
        length = min(self.length, _HASH_CHARS)
        return re.compile(rf"(?:{prefixes})_(?:{self.invalid_marker}_)?[a-z2-7]{{{length}}}")


def _masking(data: Mapping[str, Any], version: str) -> MaskingSettings:
    read = _Reader(data)
    prefixes = read.text_mapping("tokens.prefixes")
    marker = read.text("tokens.invalid_marker")
    redact = read.text("redact_marker")
    mask_char = read.text("partial.ifsc.mask_char")
    words = [*prefixes.values(), marker]
    if (
        read.text("tokens.scheme") != SCHEME
        or set(prefixes) != set(NORMALISERS)
        or len(set(prefixes.values())) != len(prefixes)
        or not all(word.isascii() and word.isalpha() and word.isupper() for word in words)
        or not all(len(word) <= 12 for word in words)
        or not redact.strip()
        or not redact.isascii()
        or not redact.isprintable()
        or len(redact) > 32
        # A mask character from the token alphabet could make a masked cell read as an ID.
        or len(mask_char) != 1
        or mask_char.isalnum()
        or not mask_char.isascii()
        or not mask_char.isprintable()
        or mask_char.isspace()
    ):
        raise _Refused
    reason_max = read.integer("keep_reason.max_chars", minimum=1)
    if reason_max > REASON_CHARS_MOST:
        raise _Refused
    return MaskingSettings(
        version=version,
        scheme=SCHEME,
        length=read.integer("tokens.length", minimum=TOKEN_LENGTH_LEAST),
        invalid_marker=marker,
        prefixes=dict(prefixes),
        redact_marker=redact,
        ifsc_keep_first=read.integer("partial.ifsc.keep_first", minimum=1),
        ifsc_mask_char=mask_char,
        reason_max_chars=reason_max,
        redact_column_share=read.number("unsure.redact_column_share", low=0.0001, high=1.0),
        unclassified_text_action=read.text(
            "unsure.unclassified_text_action", choices=("redact", "keep")
        ),
        mixed_action=read.text("unsure.mixed_action", choices=("redact", "replace_found")),
    )


def load_masking_settings(config: LoadedConfig) -> MaskingSettings:
    found = config.files.get(MASKING_FILE)
    version = found.version if found is not None else ""
    return _load(config, MASKING_FILE, lambda data: _masking(data, version))


def token_body(digest: bytes, length: int) -> str:
    """The first `length` characters of the hash that do not read as an ID to the residual
    scan. Were every part to read as one, the first is given and the scan stops the run."""
    text = base64.b32encode(digest).decode("ascii").lower()
    first = text[:length]
    if _MANY_DIGITS.search(first) is None:
        return first
    for start in range(0, _HASH_CHARS - length + 1, length):
        part = text[start : start + length]
        if not compact_ids(part):
            return part
    return first


class Tokeniser:
    """Makes tokens for one mask step. It holds the workspace key and never shows it."""

    __slots__ = ("_key", "_length", "_seen", "_settings", "_workspace")

    def __init__(self, key: bytes, workspace_id: str, settings: MaskingSettings) -> None:
        self._key = key
        self._workspace = workspace_id
        self._settings = settings
        self._length = min(settings.length, _HASH_CHARS)
        self._seen: dict[str, list[pl.DataFrame]] = {}

    def __repr__(self) -> str:
        return "Tokeniser()"

    def __reduce__(self) -> str:  # never pickled, so never on disk
        raise TypeError("a Tokeniser is not stored")

    def tokens(self, class_id: str, values: pl.Series, *, valid: bool = True) -> pl.Series:
        """One token per normalised value, in the same order. Hand in distinct values:
        each one is hashed once here, and the caller joins the tokens back."""
        prefix = self._settings.prefixes[class_id]
        if not valid:
            prefix = f"{prefix}_{self._settings.invalid_marker}"
        domain = class_id if valid else class_id + INVALID_DOMAIN
        head = b"\x00".join(
            [self._settings.scheme.encode(), self._workspace.encode(), domain.encode(), b""]
        )
        key, length = self._key, self._length
        made = [
            None
            if text is None
            else prefix
            + "_"
            + token_body(hmac.digest(key, head + text.encode("utf-8"), "sha256"), length)
            for text in values.to_list()
        ]
        out = pl.Series("token", made, dtype=pl.String)
        self._seen.setdefault(domain, []).append(
            pl.DataFrame({"value": values.cast(pl.String, strict=False), "token": out})
        )
        return out

    def check_collisions(self) -> None:
        """Two different values with one token fail the run. It cannot pass in silence."""
        clash = False
        for frames in self._seen.values():
            pairs = pl.concat(frames).drop_nulls().unique()
            clash = clash or pairs["token"].n_unique() != pairs.height
        if clash:
            raise EngineError(ErrorCode.TOKEN_COLLISION)
