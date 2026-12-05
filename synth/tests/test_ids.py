# SPDX-License-Identifier: Apache-2.0
"""Identifiers are format-valid by construction. Checked against the oracle's own rules."""

from random import Random

import oracle
from prepgate_synth import ids


def test_verhoeff_known_vector_and_agreement_with_typed_tables() -> None:
    assert ids.verhoeff_check_digit("236") == "3"
    rng = Random(7)
    for _ in range(2000):
        body = "".join(str(rng.randrange(10)) for _ in range(11))
        full = body + ids.verhoeff_check_digit(body)
        assert oracle.verhoeff_valid(full)
        assert ids.verhoeff_ok(full)
        wrong = full[:-1] + str((int(full[-1]) + 1 + rng.randrange(9)) % 10)
        assert not oracle.verhoeff_valid(wrong)


def test_new_ids_have_the_right_shape() -> None:
    rng = Random(11)
    for _ in range(500):
        assert oracle.PAN_RE.fullmatch(ids.new_pan(rng))
        assert ids.new_pan(rng)[3] == "P"
        assert oracle.aadhaar_valid(ids.new_aadhaar(rng))
        assert oracle.norm_mobile(ids.new_mobile(rng)) is not None
        ifsc = ids.new_ifsc(rng, "SBIN")
        assert oracle.IFSC_RE.fullmatch(ifsc)
        assert any(ch.isalpha() for ch in ifsc[5:]), "the branch part must hold a letter"
        length = 9 + rng.randrange(10)
        account = ids.new_account(rng, length)
        # Version 0.1.1: a 16-digit account may end in 0, as one real one in ten does.
        assert len(account) == length and account.isdigit()
        assert account[-1] != "0" or length == 16


def test_every_valid_format_variant_keeps_the_same_digits() -> None:
    rng = Random(3)
    mobile = ids.new_mobile(rng)
    for variant in ids.MOBILE_VARIANTS:
        assert oracle.norm_mobile(ids.fmt_mobile(mobile, variant)) == mobile, variant
    aadhaar = ids.new_aadhaar(rng)
    for variant in ids.AADHAAR_VARIANTS:
        assert oracle.aadhaar_valid(ids.fmt_aadhaar(aadhaar, variant)), variant
    pan = ids.new_pan(rng)
    for variant in ids.PAN_VARIANTS:
        assert ids.fmt_pan(pan, variant).strip().upper() == pan, variant


def test_scientific_text_is_what_excel_shows() -> None:
    assert ids.sci_text("412345678901") == "4.12346E+11"
    assert ids.sci_text("400000000000") == "4E+11"
    assert ids.sci_text("999999999999") == "1E+12"
    assert ids.sci_text("123456789") == "1.23457E+08"
    assert oracle.SCI_RE.fullmatch(ids.sci_text("919876543210"))
