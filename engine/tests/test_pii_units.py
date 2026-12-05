# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-1: recogniser config, validators, header hints and the text scanner.

Design section 11, tests 1 to 3 and 14. Every value here is made up.
"""

import itertools
import random
import re
import time
from pathlib import Path

import polars as pl
import pytest

from helpers import REPO_CONFIG, config_with
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.pii.config import (
    CLASS_IDS,
    GATE_FILE,
    RECOGNISERS_FILE,
    load_gate_settings,
    load_recognisers,
    python_pattern,
    rust_pattern,
)
from prepgate_engine.pii.headers import header_hint
from prepgate_engine.pii.text_scanner import NativeScanner, Span
from prepgate_engine.pii.validators import verhoeff_expr, verhoeff_valid
from prepgate_engine.settings import load_dictionary

CONFIG = load_config(REPO_CONFIG)
RECOGNISERS = load_recognisers(CONFIG)
DICTIONARY = load_dictionary(CONFIG)
SCANNER = NativeScanner(RECOGNISERS)
TAMIL = "".join(chr(code) for code in (0x0BA4, 0x0BAE, 0x0BBF, 0x0BB4, 0x0BCD))
HINDI = "".join(chr(code) for code in (0x0939, 0x093F, 0x0902, 0x0926, 0x0940))


def aadhaar(seed: int) -> str:
    """Twelve made-up digits with a correct check digit. First digit 2 to 9."""
    rng = random.Random(seed)
    body = str(rng.randint(2, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(10))
    return next(body + str(d) for d in range(10) if verhoeff_valid(body + str(d)))


def spans(text: str) -> list[tuple[str, str]]:
    return [(span.pii_class, text[span.start : span.end]) for span in SCANNER.scan(text)]


def test_recognisers_yaml_has_version_and_every_pattern_compiles_in_both_engines() -> None:
    assert RECOGNISERS.version == CONFIG.files[RECOGNISERS_FILE].version == "0.1.0"
    assert set(RECOGNISERS.classes) == set(CLASS_IDS)
    count = 0
    for item in RECOGNISERS.classes.values():
        for pattern in (item.cell, item.text, *item.damaged.values()):
            if pattern is not None:
                python_pattern(pattern)
                pl.Series(["x"]).str.contains(rust_pattern(pattern))
                count += 1
    assert count >= 19
    gate = load_gate_settings(CONFIG)
    assert gate.version == CONFIG.files[GATE_FILE].version
    assert (gate.recall_structured_cells_min, gate.recall_columns_min) == (0.99, 0.95)
    assert gate.precision_columns_min == gate.precision_pooled_min == 0.95


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("validator: verhoeff", "validator: luhn"),
        ("cell: '^[A-Za-z]{4}0[A-Za-z0-9]{6}$'", "cell: '^(?=x)[A-Za-z]{4}0[A-Za-z0-9]{6}$'"),
        ("cell: '^[A-Za-z]{4}0[A-Za-z0-9]{6}$'", "cell: '^[A-Za-z]{4}0[A-Za-z0-9]{6$'"),
        ("max_pattern_cells: 0", "max_pattern_cells: -1"),
        ("role_min_band: high", "role_min_band: any"),
    ],
)
def test_a_recognisers_file_that_does_not_fit_is_refused(
    tmp_path: Path, old: str, new: str
) -> None:
    config = load_config(config_with(tmp_path, {RECOGNISERS_FILE: [(old, new)]}))
    with pytest.raises(EngineError) as caught:
        load_recognisers(config)
    assert caught.value.code is ErrorCode.CONFIG_VALUE_INVALID


def test_patterns_have_no_nested_quantifiers() -> None:
    nested = re.compile(r"\([^()]*[+*][^()]*\)[+*{]")
    for item in RECOGNISERS.classes.values():
        for pattern in (item.cell, item.text):
            if pattern is None:
                continue
            # The one allowed form is a dot-led group, which cannot match the empty string.
            assert not nested.search(pattern.replace(r"(?:\.[A-Za-z0-9\-]+)*", "")), item.id


def glued_texts() -> list[str]:
    valid = aadhaar(1)
    pieces = [
        "9876543210",
        "ABCPK1234L",
        "HDFC0AB12CD",
        "asha.rao@example.com",
        valid,
        f"{valid[:4]} {valid[4:8]} {valid[8:]}",
        "+91 98765 43210",
        "(+91)9876543210",
        "919876543210",
        "09876543210",
        "987-654-3210",
        "12345678901234",
        "22ABCPK1234L1Z5",
        "a/c 123456789012",
    ]
    texts: list[str] = []
    for piece in pieces:
        texts += [
            piece,
            f"call {piece} now",
            f"{TAMIL}{piece}{TAMIL}",
            f"{HINDI}{piece}",
            f"{piece}{HINDI}",
            f"x{piece}",
            f"{piece}9",
            f"ref_{piece}",
            f"({piece})",
            f"{piece}.",
        ]
    return texts


def test_patterns_match_the_same_text_in_rust_and_python() -> None:
    """The design's trap: with a plain `\\b` Rust misses an ID glued to Tamil text."""
    texts = glued_texts()
    series = pl.Series(texts, dtype=pl.String)
    hits = 0
    for class_id in RECOGNISERS.scan_classes:
        text_pattern = RECOGNISERS.of(class_id).text
        assert text_pattern is not None
        rust = series.str.contains(rust_pattern(text_pattern)).to_list()
        python = [bool(python_pattern(text_pattern).search(text)) for text in texts]
        assert rust == python, class_id
        hits += sum(rust)
    assert hits > 60
    mobile = RECOGNISERS.of("mobile").text or ""
    glued = pl.Series([f"{TAMIL}9876543210{TAMIL}", f"{HINDI}9876543210"])
    assert glued.str.contains(rust_pattern(mobile)).to_list() == [True, True]
    assert glued.str.contains(mobile.replace("{B}", r"\b")).to_list() != [True, True]


def test_every_python_hit_is_a_polars_candidate() -> None:
    texts = glued_texts()
    union = [rust_pattern(RECOGNISERS.of(c).text or "") for c in RECOGNISERS.scan_classes]
    frame = pl.DataFrame({"t": texts})
    candidate = frame.select(
        pl.any_horizontal([pl.col("t").str.contains(p) for p in union]).alias("c")
    )["c"].to_list()
    for text, marked in zip(texts, candidate, strict=True):
        if SCANNER.scan(text):
            assert marked


def test_verhoeff_expression_matches_reference() -> None:
    rng = random.Random(7)
    cells = ["".join(str(rng.randint(0, 9)) for _ in range(12)) for _ in range(20000)]
    cells += [f"{c[:4]} {c[4:8]} {c[8:]}" for c in cells[:500]]
    cells += [f"{c[:4]}-{c[4:8]}-{c[8:]}" for c in cells[:500]]
    odd = ["", "12345", "1234567890123", "4.12346E+11", "abcdefghijkl", "1234 5678 901x", None]
    series = pl.Series([*cells, *odd], dtype=pl.String)
    got = pl.DataFrame({"a": series}).select(verhoeff_expr(pl.col("a")).alias("ok"))["ok"]
    want = [verhoeff_valid(c.replace(" ", "").replace("-", "")) for c in cells] + [False] * 7
    assert got.to_list() == want
    assert 0.08 < sum(want) / len(want) < 0.12, "one random number in ten passes by chance"
    assert verhoeff_valid(aadhaar(3)) and not verhoeff_valid("")


@pytest.mark.parametrize(
    ("header", "hinted", "blocked"),
    [
        ("pan_no", "pan", ()),
        ("PAN_VERIFIED_FLG", None, ("pan",)),
        ("Name as per PAN", "name", ("pan",)),
        ("cust_nm", "name", ()),
        ("BorrowerEmail", "email", ()),
        ("Co-Borrower", "name", ()),
        ("Branch Manager", "name", ()),
        ("BRANCH_NAME", None, ("name",)),
        ("EMPLOYER_NM", None, ("name",)),
        ("EMPLOYER_ADDR", "address", ()),
        ("A/c No.", "bank_account", ()),
        ("Loan A/c No", None, ("bank_account",)),
        ("ACCT_NAME", "name", ("bank_account",)),
        ("ACCT_CLS_DT", None, ("bank_account",)),
        ("KYC_UID_FLG", None, ("aadhaar",)),
        ("isMobileVerified", None, ("mobile",)),
        ("Alternate Contact", "mobile", ()),
        ("D.O.B", "quasi_dob", ()),
        ("DT_OF_BIRTH", "quasi_dob", ()),
        ("cust.pin", "quasi_pin_code", ()),
        ("CUST_SEX", "quasi_gender", ()),
        ("Repayment IFS", "ifsc", ()),
        ("FOS_REMARKS", "free_text", ()),
        ("company", None, ()),
        ("span", None, ()),
        ("sanctioned_amount", None, ()),
        ("Customer ID", None, ()),
    ],
)
def test_header_hints_and_blocks(header: str, hinted: str | None, blocked: tuple) -> None:
    found = header_hint(header, RECOGNISERS, DICTIONARY)
    assert found.hinted == hinted
    assert set(blocked) <= set(found.blocked)


def test_text_scanner_finds_every_class_and_format() -> None:
    valid = aadhaar(11)
    grouped = f"{valid[:4]} {valid[4:8]} {valid[8:]}"
    for piece, class_id in [
        ("9876543210", "mobile"),
        ("+919876543210", "mobile"),
        ("+91 9876543210", "mobile"),
        ("+91-9876543210", "mobile"),
        ("(+91) 9876543210", "mobile"),
        ("09876543210", "mobile"),
        ("919876543210", "mobile"),
        ("98765 43210", "mobile"),
        ("987-654-3210", "mobile"),
        ("9876-543-210", "mobile"),
        ("ABCPK1234L", "pan"),
        ("abcpk1234l", "pan"),
        (valid, "aadhaar"),
        (grouped, "aadhaar"),
        (grouped.replace(" ", "-"), "aadhaar"),
        ("asha.rao@example.com", "email"),
        ("ASHA.RAO@EXAMPLE.COM", "email"),
        ("HDFC0AB12CD", "ifsc"),
        ("hdfc0ab12cd", "ifsc"),
    ]:
        text = f"spoke today, noted {piece} for follow up"
        assert spans(text) == [(class_id, piece)], class_id
    assert spans("paid from a/c 123456789012 today") == [("bank_account", "123456789012")]
    assert spans("Account No: 000123456789.") == [("bank_account", "000123456789")]


def test_text_scanner_leaves_lookalikes_alone() -> None:
    bad = next(str(n) for n in range(234567890120, 234567890130) if not verhoeff_valid(str(n)))
    for text in [
        "ticket " + bad,
        "ref 1234567890 raised",
        "amount 12,34,567 paid on 12/03/2026 9",
        "number 12345678901234 noted",
        "GSTIN 22ABCPK1234L1Z5 on file",
        "paid 123456789012 today",
        "ABCDK1234L is a code",
        "loan LN-2026-000123",
    ]:
        assert SCANNER.scan(text) == [], text[:6]


def test_longer_span_wins() -> None:
    assert spans("mail 9876543210@example.com ok") == [("email", "9876543210@example.com")]


def test_solid_91_number_is_mobile() -> None:
    number = next(str(n) for n in range(919876543210, 919876543400) if verhoeff_valid(str(n)))
    assert spans(f"called {number} twice") == [("mobile", number)]


def test_grouped_valid_number_is_aadhaar() -> None:
    number = next(str(n) for n in range(919876543210, 919876543400) if verhoeff_valid(str(n)))
    grouped = f"{number[:4]} {number[4:8]} {number[8:]}"
    assert spans(f"id {grouped} seen") == [("aadhaar", grouped)]


def test_spans_never_overlap_and_are_in_order() -> None:
    text = f"9876543210 and ABCPK1234L and {aadhaar(5)} and a@example.org"
    found = SCANNER.scan(text)
    assert [span.pii_class for span in found] == ["mobile", "pan", "aadhaar", "email"]
    assert all(a.end <= b.start for a, b in itertools.pairwise(found))
    assert found[0] == Span(0, 10, "mobile")


@pytest.mark.parametrize("filler", ["a", "a.", "9", "9 ", "@", "a@", "a.b@c", "ac "])
def test_text_scan_100kb_cell_under_one_second(filler: str) -> None:
    """Fix round 1, S4. This test asked for the mobile at the end of a 100 kB cell. A cell
    over `text_scan.max_cell_chars` is no longer scanned span by span: it is counted, and
    the column is suggested for redaction (`test_fix_round_1_should.py`). So the long
    cell must cost nothing, and the longest cell that is scanned must still be quick and
    give up its mobile."""
    cell = filler * (100_000 // len(filler)) + " 9876543210"
    started = time.perf_counter()
    found = SCANNER.scan(cell)
    assert time.perf_counter() - started < 1.0
    assert found == [] and SCANNER.too_costly(cell)

    most = RECOGNISERS.max_cell_chars - len(" 9876543210")
    cell = (filler * most)[:most] + " 9876543210"
    assert len(cell) == RECOGNISERS.max_cell_chars
    started = time.perf_counter()
    found = SCANNER.scan(cell)
    assert time.perf_counter() - started < 1.0
    if cell.count("@") > RECOGNISERS.max_at_signs:
        assert found == [] and SCANNER.too_costly(cell)
    else:
        assert "mobile" in [span.pii_class for span in found]


def test_text_scan_of_the_costliest_cell_that_is_still_scanned_is_bounded() -> None:
    """As many `@` as a scanned cell may hold, each after a run the email pattern has to
    walk and give up on."""
    piece = "a." * 45 + "@"
    cell = (piece * RECOGNISERS.max_at_signs)[: RECOGNISERS.max_cell_chars - 12] + " 9876543210"
    assert not SCANNER.too_costly(cell)
    started = time.perf_counter()
    for _ in range(100):
        found = SCANNER.scan(cell)
    seconds = time.perf_counter() - started
    print(f"MEASURED 100 scans of the costliest scanned cell: {seconds:.2f} s")
    assert seconds < 10 and "mobile" in [span.pii_class for span in found]
