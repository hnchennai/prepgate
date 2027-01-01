# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-2: tokens and normalisers (spec D2, D17, D19, AC 7, AC 8). Made-up values only."""

import base64
import dataclasses
import hashlib
import hmac

import polars as pl
import pytest

from helpers import REPO_CONFIG, config_with
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.pii.normalise import NORMALISERS, normalise_expr, valid_expr
from prepgate_engine.pii.tokens import (
    MASKING_FILE,
    Tokeniser,
    load_masking_settings,
    token_body,
)
from prepgate_engine.pii.validators import verhoeff_valid

KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
CONFIG = load_config(REPO_CONFIG)
SETTINGS = load_masking_settings(CONFIG)
RECOGNISERS = load_recognisers(CONFIG)


def normalised(class_id: str, cells: list[str]) -> list[str]:
    frame = pl.DataFrame({"c": cells})
    return frame.select(normalise_expr(class_id, pl.col("c"))).to_series().to_list()


def tokens_of(class_id: str, cells: list[str], *, key: bytes = KEY, ws: str = "ws-a") -> list[str]:
    maker = Tokeniser(key, ws, SETTINGS)
    return maker.tokens(class_id, pl.Series(normalised(class_id, cells))).to_list()


SAME_VALUE = {
    "pan": ["ZZZPZ9999Z", "zzzpz9999z ", " ZZZPZ9999Z", "ZzzPz9999z"],
    "aadhaar": ["999911110005", "9999 1111 0005", "9999-1111-0005", " 999911110005 "],
    "mobile": [
        "9000000001",
        "+919000000001",
        "+91 90000 00001",
        "(+91) 9000000001",
        "919000000001",
        "09000000001",
        "90000-00001",
        "900 000 0001",
        "90.000.00001",
    ],
    "email": [
        "canary.sentinel@example.invalid",
        "CANARY.SENTINEL@EXAMPLE.INVALID ",
        " Canary.Sentinel@Example.Invalid",
    ],
    "bank_account": ["900000000000001", "9000 0000 0000 001", "9000-0000-0000-001"],
    "ifsc": ["ZZZZ0CANARY", "zzzz0canary", " Zzzz0Canary "],
    "name": ["Zebediah Quixote-Canary", "ZEBEDIAH  QUIXOTE-CANARY", " zebediah quixote-canary "],
    "address": ["99 Canary Sentinel Lane", "99  CANARY SENTINEL LANE "],
}  # fmt: skip


@pytest.mark.parametrize("class_id", list(SAME_VALUE))
def test_each_format_variant_normalises_to_one_token(class_id: str) -> None:
    made = tokens_of(class_id, SAME_VALUE[class_id])
    assert len(set(made)) == 1
    prefix = SETTINGS.prefixes[class_id]
    assert made[0].startswith(prefix + "_") and len(made[0]) == len(prefix) + 1 + 12
    assert set(made[0][len(prefix) + 1 :]) <= set("abcdefghijklmnopqrstuvwxyz234567")


def test_every_masking_class_has_a_normaliser_and_a_prefix() -> None:
    assert set(NORMALISERS) == set(SETTINGS.prefixes) == set(SAME_VALUE)
    assert len(set(SETTINGS.prefixes.values())) == len(SETTINGS.prefixes)


def test_leading_zeros_of_an_account_are_kept_and_not_every_91_is_a_country_code() -> None:
    assert normalised("bank_account", ["0012345678", "12345678"]) == ["0012345678", "12345678"]
    # 12 digits that start 91 are a mobile with its country code only when a mobile follows.
    assert normalised("mobile", ["915000000001", "9100000001"]) == ["915000000001", "9100000001"]


def test_token_matches_hmac_sha256_known_answer() -> None:
    message = b"prepgate/token/v1\x00ws-a\x00pan\x00ZZZPZ9999Z"
    digest = hmac.new(KEY, message, hashlib.sha256).digest()
    expected = "PAN_" + base64.b32encode(digest).decode("ascii").lower()[:12]
    assert tokens_of("pan", ["zzzpz9999z "]) == [expected]


def test_two_workspace_keys_give_different_tokens() -> None:
    cells = ["ZZZPZ9999Z"]
    assert tokens_of("pan", cells) != tokens_of("pan", cells, key=OTHER_KEY)
    # The workspace id is in the message too: one key given to two workspaces by mistake.
    assert tokens_of("pan", cells) != tokens_of("pan", cells, ws="ws-b")
    assert tokens_of("pan", cells) == tokens_of("pan", cells)


def test_one_key_bit_changes_every_token() -> None:
    cells = [f"ZZZPZ{number:04d}Z" for number in range(200)]
    flipped = bytes([KEY[0] ^ 1]) + KEY[1:]
    first, second = tokens_of("pan", cells), tokens_of("pan", cells, key=flipped)
    assert all(a != b for a, b in zip(first, second, strict=True))


def test_same_digits_in_two_classes_give_different_tokens() -> None:
    mobile = tokens_of("mobile", ["9000000001"])[0]
    account = tokens_of("bank_account", ["9000000001"])[0]
    assert mobile.split("_")[-1] != account.split("_")[-1]


def test_a_cell_that_does_not_validate_gets_an_invalid_token_in_its_own_domain() -> None:
    maker = Tokeniser(KEY, "ws-a", SETTINGS)
    valid = maker.tokens("aadhaar", pl.Series(["999911110005"])).item()
    invalid = maker.tokens("aadhaar", pl.Series(["999911110005"]), valid=False).item()
    assert invalid.startswith("AAD_INVALID_") and len(invalid) == len("AAD_INVALID_") + 12
    assert invalid.split("_")[-1] != valid.split("_")[-1]


def test_validity_per_class_follows_the_recogniser_patterns() -> None:
    def valid(class_id: str, cells: list[str]) -> list[bool]:
        frame = pl.DataFrame({"c": cells})
        return frame.select(valid_expr(class_id, pl.col("c"), RECOGNISERS)).to_series().to_list()

    assert valid("aadhaar", ["999911110005", "9999 1111 0005", "999900009999", "9.99911E+11"]) == [
        True,
        True,
        False,  # fails the checksum
        False,  # damaged by a spreadsheet. Never repaired.
    ]
    assert valid("pan", ["zzzpz9999z ", "ZZZPZ 9999 Z", "ZZZXZ9999Z"]) == [True, False, False]
    assert valid("mobile", ["09000000001", "9.000000001E+09", "5000000001"]) == [True, False, False]
    assert valid("ifsc", ["ZZZZ0CANARY", "ZZZZOCANARY"]) == [True, False]
    assert valid("name", ["anything at all 123"]) == [True]


def test_token_collision_fails_the_run() -> None:
    """Two different values, one token: the run stops. Forced with a one-character token."""
    short = dataclasses.replace(SETTINGS, length=1)
    maker = Tokeniser(KEY, "ws-a", short)
    maker.tokens("pan", pl.Series([f"ZZZPZ{number:04d}Z" for number in range(200)]))
    with pytest.raises(EngineError) as caught:
        maker.check_collisions()
    assert caught.value.code is ErrorCode.TOKEN_COLLISION
    # The same value seen twice, in two columns, is no collision.
    fine = Tokeniser(KEY, "ws-a", SETTINGS)
    fine.tokens("pan", pl.Series(["ZZZPZ9999Z", "ZZZPA9999Z"]))
    fine.tokens("pan", pl.Series(["ZZZPZ9999Z"]))
    fine.check_collisions()


def test_the_tokeniser_never_shows_its_key() -> None:
    maker = Tokeniser(KEY, "ws-a", SETTINGS)
    for shown in (repr(maker), str(maker), repr(vars(maker)) if hasattr(maker, "__dict__") else ""):
        assert KEY.hex() not in shown and repr(KEY) not in shown and "\\x01\\x02" not in shown
    assert not hasattr(maker, "__dict__"), "no attribute dictionary to print by accident"


def test_there_is_no_way_back_from_a_token() -> None:
    """Masking is one way: the module has nothing that takes a token and gives a value."""
    import prepgate_engine.pii.tokens as module

    names = [name.lower() for name in dir(module)]
    assert not [
        n for n in names if any(w in n for w in ("detoken", "reverse", "unmask", "decrypt"))
    ]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("length: 12", "length: 10"),  # D19: never under 12
        ("max_chars: 200", "max_chars: 201"),
        ('redact_marker: "[REDACTED]"', 'redact_marker: ""'),
        ("pan: PAN", "pan: AAD"),  # two classes, one prefix
        ("scheme: prepgate/token/v1", "scheme: prepgate/token/v2"),  # code knows v1 only
    ],
)
def test_masking_settings_that_would_weaken_tokens_are_refused(
    tmp_path, old: str, new: str
) -> None:
    config = load_config(config_with(tmp_path, {MASKING_FILE: [(old, new)]}))
    with pytest.raises(EngineError) as caught:
        load_masking_settings(config)
    assert caught.value.code is ErrorCode.CONFIG_VALUE_INVALID


# --- slice 6: a token must not read as an ID ---
# Found on the demo tape: about one new workspace key in 53 gave some value a token with
# ten digits in a row, `MOB_` and `ab6525462667` in shape. The residual scan reads that as a
# mobile number, so Apply failed with RESIDUAL_PII_FOUND, every time, on that machine.
# These mobiles were found by trying values with this key. Made up, like every value here.
SCAN_KEY = bytes.fromhex("8f3a1c5e7b9d2046a1c3e5f708192a3b4c5d6e7f8091a2b3c4d5e6f70f1e2d3c")
READS_AS_A_MOBILE = {
    "7026243531": "p6525462667j",
    "7087093181": "p7343526556a",
    "7090594144": "7275752657w3",
    "7141942085": "ql7562234736",
}


def _hits(tokens: list[str]) -> int:
    from prepgate_engine.pii.step import scan_column
    from prepgate_engine.pii.text_scanner import NativeScanner

    frame = pl.DataFrame({"t": tokens})
    return len(scan_column(frame, "t", RECOGNISERS, NativeScanner(RECOGNISERS)).hit_rows)


def test_a_token_that_would_read_as_an_id_takes_the_next_part_of_the_hash() -> None:
    assert _hits([f"MOB_{body}" for body in READS_AS_A_MOBILE.values()]) == 4, "the control"
    values = list(READS_AS_A_MOBILE)
    made = tokens_of("mobile", values, key=SCAN_KEY, ws="ws-test")
    assert _hits(made) == 0
    for value, token in zip(values, made, strict=True):
        message = b"prepgate/token/v1\x00ws-test\x00mobile\x00" + value.encode()
        text = base64.b32encode(hmac.digest(SCAN_KEY, message, "sha256")).decode().lower()
        assert text[:12] == READS_AS_A_MOBILE[value]
        assert token == "MOB_" + text[12:24]
    assert made == tokens_of("mobile", values, key=SCAN_KEY, ws="ws-test"), "same value, same token"


def test_every_other_token_is_the_first_part_of_the_hash_as_before() -> None:
    values = [str(number) for number in range(7026243000, 7026244000)]
    made = tokens_of("mobile", values, key=SCAN_KEY, ws="ws-test")
    changed = []
    for value, token in zip(values, made, strict=True):
        message = b"prepgate/token/v1\x00ws-test\x00mobile\x00" + value.encode()
        text = base64.b32encode(hmac.digest(SCAN_KEY, message, "sha256")).decode().lower()
        if token != "MOB_" + text[:12]:
            changed.append(value)
    assert changed == ["7026243531"]


# --- slice 6, fix round 1, item 2: the rule, shape by shape ---
NEXT = "abcdefghijkl"


def body_of(first: str, second: str = NEXT) -> str:
    """`token_body` of a hash whose text starts with these two parts."""
    text = (first + second).ljust(52, "a").upper() + "===="
    return token_body(base64.b32decode(text), 12)


AADHAAR_BODY = next(
    text
    for text in (f"2345672345{a}{b}" for a in "234567" for b in "234567")
    if verhoeff_valid(text)
)


@pytest.mark.parametrize(
    "first",
    ["6525462667ab", "a7343526556a", "ab7275752657", "5ac234567234", "ac2345672345", AADHAAR_BODY],
)
def test_a_part_that_reads_as_an_id_is_passed_over(first: str) -> None:
    """A mobile at the start, inside and at the end; an account after its cue, with nine
    digits and with ten; twelve digits that pass the Aadhaar checksum."""
    assert _hits([f"x {first}"]) == 1, "the control: the scan reads this part as an ID"
    assert body_of(first) == NEXT


@pytest.mark.parametrize(
    "first",
    ["234567234abc", "a2345672345b", "652546266723", "234567234523", "765432765abc"],
)
def test_a_part_with_nine_digits_or_more_that_is_no_id_is_kept(first: str) -> None:
    """Moving on without need would change a token already given out."""
    assert _hits([f"MOB_{first}"]) == 0, "the control: the scan reads no ID here"
    assert body_of(first) == first


def test_two_parts_that_read_as_ids_are_both_passed_over_and_all_of_them_stop_the_run() -> None:
    assert body_of("6525462667ab", "ab7275752657") == "a" * 12
    every = base64.b32decode(("6525462667ab" * 4 + "aaaa").upper() + "====")
    assert token_body(every, 12) == "6525462667ab"
