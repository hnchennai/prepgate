# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-2, fix round 2. Each case the security re-review reproduced is pinned here
with an inline fixture: the values named must be absent from the masked export, the
dataset and a workbook made from it. Made-up values only.
"""

from pathlib import Path

import pytest

from apply_helpers import Done, run_both, set_key, write_tape
from test_fix_round_3a2 import BASE, REDACTED, ROWS, aadhaars, outputs, tape

DEVANAGARI_ZERO = 0x0966


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    set_key(monkeypatch)


def digits_in(zero: int, number: str) -> str:
    return "".join(chr(zero + int(d)) for d in number)


def notes() -> list[str]:
    return [f"note {n} about the visit" for n in range(ROWS)]


def written(done: Done, tmp_path: Path) -> str:
    assert done.code == 0, done.stderr.splitlines()[-1]
    return outputs(done, tmp_path)


# --- R1: a scan copy too costly to scan is not clean ---


def test_a_cell_whose_scan_copy_is_too_costly_is_redacted_whole(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """The cost cap was read on the cell as written. A remark of 1,995 characters that
    NFKC makes longer than 2,000, and a remark with 21 full-width or small `@`, gave a
    copy the scanner would not start on, and the cell counted as clean."""
    remarks = notes()
    long_mobile, at_mobile = "9000000301", "9000000302"
    head = "call " + digits_in(DEVANAGARI_ZERO, long_mobile) + " " + chr(0xFDFA) * 10 + " "
    remarks[5] = head + "x" * (1995 - len(head))
    assert len(remarks[5]) == 1995
    marks = [chr(0xFF20), chr(0xFE6B)]
    remarks[9] = " ".join(f"u{n}{marks[n % 2]}mail.com" for n in range(21))
    remarks[9] += " call " + digits_in(DEVANAGARI_ZERO, at_mobile)
    done = run_both(
        write_tape(tmp_path / "in", tape({**BASE, "collector_remarks": remarks})), tmp_path, capfd
    )
    text = written(done, tmp_path)
    for mobile in (long_mobile, at_mobile):
        assert mobile not in text and digits_in(DEVANAGARI_ZERO, mobile) not in text
    shown = done.masked().get_column("collector_remarks").to_list()
    assert shown[5] == REDACTED and shown[9] == REDACTED
    # As for any cell too long to scan: the column is suggested for redaction whole.
    meta = done.columns["collector_remarks"]
    assert meta["masking_action"] == "redact" and meta["needs_review"] is True


# --- R2: more scripts and separators in the scan copy ---

MOBILE = "9000000401"
SCRIPT_ZEROS = {
    "ol_chiki": 0x1C50,
    "meetei_mayek": 0xABF0,
    "lepcha": 0x1C40,
    "limbu": 0x1946,
    "tibetan": 0x0F20,
    "myanmar": 0x1040,
    "sinhala": 0x0DE6,
    "thai": 0x0E50,
}
SPELLINGS = {
    **{name: digits_in(zero, MOBILE) for name, zero in SCRIPT_ZEROS.items()},
    "keycaps": "".join(d + chr(0xFE0F) + chr(0x20E3) for d in MOBILE),
    "combining_mark": MOBILE[:5] + chr(0x0301) + MOBILE[5:],
    "en_dash": MOBILE[:5] + chr(0x2013) + MOBILE[5:],
    "em_dash": MOBILE[:5] + chr(0x2014) + MOBILE[5:],
    "minus_sign": MOBILE[:5] + chr(0x2212) + MOBILE[5:],
    "comma": MOBILE[:5] + "," + MOBILE[5:],
    "tab": MOBILE[:5] + "\t" + MOBILE[5:],
    "newline": MOBILE[:5] + "\n" + MOBILE[5:],
    "line_separator": MOBILE[:5] + chr(0x2028) + MOBILE[5:],
}


@pytest.mark.parametrize("case", sorted(SPELLINGS))
def test_a_mobile_in_another_script_or_split_by_another_mark_is_not_exported(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], case: str
) -> None:
    spelled = SPELLINGS[case]
    remarks = notes()
    for row in (3, 30, 61):
        remarks[row] = f"call {spelled} today"
    columns = {**BASE, "collector_remarks": remarks, "col_9": remarks}
    done = run_both(write_tape(tmp_path / "in", tape(columns)), tmp_path, capfd)
    text = written(done, tmp_path)
    assert MOBILE not in text and spelled not in text
    shown = done.masked().get_column("collector_remarks").to_list()
    assert shown[0] == "note 0 about the visit", "a clean remark stays"
    assert shown[3] != remarks[3]


@pytest.mark.parametrize("case", ["thai", "en_dash", "keycaps", "comma"])
def test_a_keep_reason_with_a_mobile_in_another_spelling_is_refused(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], case: str
) -> None:
    columns = {**BASE, "customer_name": [f"Zed Quill{chr(65 + n % 26)}" for n in range(ROWS)]}

    def keep(reviewed: dict[str, dict]) -> None:
        reviewed["customer_name"].update(masking_action="keep", keep_reason=f"ph {SPELLINGS[case]}")

    done = run_both(write_tape(tmp_path / "in", tape(columns)), tmp_path, capfd, edit=keep)
    assert done.code == 1 and "[KEEP_REASON_HAS_PII]" in done.stderr.splitlines()[-1]


# --- R3: groupings the patterns do not read ---

AADHAAR = aadhaars()[7]
GROUPED = {
    "pairs": ("95 10 49 04 95", "9510490495"),
    "four_four_two": ("7017 1851 33", "7017185133"),
    "brackets": ("(89026) 73043", "8902673043"),
    "single_digits": ("6 3 7 8 0 1 2 3 4 5", "6378012345"),
    "glued_with_a_hyphen": ("tel94363-36395", "9436336395"),
    "letters_after": ("88647 03160xyz", "8864703160"),
    "a_letter_between": ("79382-x-57735", "7938257735"),
    "leading_zeros": ("007852728877", "7852728877"),
    "pan_glued": ("panZZHPE4321K", "ZZHPE4321K"),
    "aadhaar_one_four_seven": (f"{AADHAAR[:1]} {AADHAAR[1:5]} {AADHAAR[5:]}", AADHAAR),
    "account_after_a_cue": ("a/c 1234 5678 9012", "123456789012"),
}


@pytest.mark.parametrize("case", sorted(GROUPED))
def test_an_id_in_a_grouping_the_patterns_do_not_read_is_not_exported(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], case: str
) -> None:
    spelled, plain = GROUPED[case]
    remarks = notes()
    for row in (3, 30, 61):
        remarks[row] = f"called, said {spelled} is right"
    columns = {**BASE, "collector_remarks": remarks}
    done = run_both(write_tape(tmp_path / "in", tape(columns)), tmp_path, capfd)
    text = written(done, tmp_path)
    assert spelled not in text and plain not in text
    shown = done.masked().get_column("collector_remarks").to_list()
    assert shown[0] == "note 0 about the visit", "a clean remark stays"


# --- R6: spans of the copy are compared by class and value ---


def test_an_email_ending_in_digits_beside_a_mobile_in_another_script_does_not_stop_the_run(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """The copy sets the thirteen digits of the email apart from its letters, so it reads
    no email there: one span (the Devanagari mobile) against one span of the cell as
    written (the email). Equal counts, so the cell's own spans were used and the mobile
    stayed. The residual scan then stopped the run. Now the mobile the cell as written
    does not hold makes the cell an odd-spelling hit, hidden whole."""
    mobile = "9000000501"
    remarks = notes()
    remarks[7] = f"mail zq1234567890123@example.com or {digits_in(DEVANAGARI_ZERO, mobile)}"
    done = run_both(
        write_tape(tmp_path / "in", tape({**BASE, "collector_remarks": remarks})), tmp_path, capfd
    )
    text = written(done, tmp_path)
    assert mobile not in text and "zq1234567890123" not in text
    assert done.masked().get_column("collector_remarks").to_list()[7] == REDACTED


# --- R4: needs review and no class means hidden, header hint or not ---


def test_a_column_that_needs_review_with_no_class_and_no_hint_is_redacted_by_default(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """`ref_2`: mobiles written in pairs of digits. Detection could not class it and
    asked for review. No header hint, so the default was keep and every cell was
    exported. The default is now redact, and the column says why."""
    pairs = [f"{9000000601 + 7 * n}" for n in range(ROWS)]
    spaced = [" ".join(number[i : i + 2] for i in range(0, 10, 2)) for number in pairs]
    done = run_both(write_tape(tmp_path / "in", tape({**BASE, "ref_2": spaced})), tmp_path, capfd)
    text = written(done, tmp_path)
    assert not [number for number in pairs if number in text or number[:5] + " " in text]
    meta = done.columns["ref_2"]
    assert meta["pii_class"] is None and meta["needs_review"] is True
    assert (meta["masking_action"], meta["action_source"]) == ("redact", "default_unsure")


# --- R5: a free-text header word alone does not make free text ---


def test_names_under_a_remarks_header_are_not_treated_as_free_text(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """`remarks_category` holding full names was classed free text on the header word
    alone, so the default replaced IDs in place and exported every name. The hint now
    needs the free-text shape too. Without it the column is unsure and redacted."""
    names = [
        f"Zed{chr(97 + n % 26)}{chr(97 + n // 26)} Quill{chr(97 + n % 7)}" for n in range(ROWS)
    ]
    done = run_both(
        write_tape(tmp_path / "in", tape({**BASE, "remarks_category": names})), tmp_path, capfd
    )
    text = written(done, tmp_path)
    assert not [name for name in names if name in text]
    meta = done.columns["remarks_category"]
    assert meta["pii_class"] != "free_text"
    assert (meta["masking_action"], meta["action_source"]) == ("redact", "default_unsure")


# --- R7: a refused second Apply removes the temporary file a killed one left ---


def test_a_second_apply_removes_a_stale_temporary_export_file_and_writes_nothing(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """An Apply killed while writing leaves `.masked.csv.<hex>.tmp`, which may hold
    masked cells, and the next Apply in that folder is refused. The refusal now removes
    such files first. Nothing else changes: lineage and every other file stay as they are."""
    from apply_helpers import apply

    source = write_tape(tmp_path / "in", tape(BASE))
    done = run_both(source, tmp_path, capfd)
    assert done.code == 0
    out = done.out
    stale = out / ".masked.csv.0123456789abcdef.tmp"
    stale.write_text("partial")
    other = out / ".notes.0123456789abcdef.tmp"
    other.write_text("not ours")
    before = {p.name: p.read_bytes() for p in out.iterdir() if p != stale}
    again = apply(source, out, capfd)
    assert again.code == 1 and "[APPLY_ALREADY_RUN]" in again.stderr.splitlines()[-1]
    assert not stale.exists()
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before


def test_columns_json_counts_the_cells_the_number_fix_left_unparsed(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Round 1 counted these for dates only. A number-fixed column says it too."""
    amounts = [f"{1250000 + 1000 * (n % 13):,}" for n in range(ROWS)]
    amounts[4], amounts[9] = "12,5000", "1.5E5"
    done = run_both(
        write_tape(tmp_path / "in", tape({**BASE, "sanctioned_amount": amounts})), tmp_path, capfd
    )
    assert done.code == 0, done.stderr.splitlines()[-1]
    meta = done.columns["sanctioned_amount"]
    assert "std_number" in meta["fixes"]
    assert meta["cells_unparsed"] == 2 and meta["date_format"] is None
    event = next(
        e
        for e in done.apply_events
        if e["operation"] == "std_number" and e["column"] == "sanctioned_amount"
    )
    assert event["parameters"]["cells_unparsed"] == 2


def test_a_loan_number_column_with_chance_aadhaar_hits_keeps_d33_cell_by_cell(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """R4 does not reach a core id. Twelve-digit loan numbers, one in ten passing the
    Aadhaar checksum by chance: detection rules a look-alike and flags it for review.
    D33 as written (owner, 1 Dec 2026): only the hit cells are hidden."""
    loans = [str(400000000000 + 7919 * n) for n in range(400)]
    rows = {"loan_account_no": loans, "tenure": [str(12 + n % 7) for n in range(400)]}
    lines = ["loan_account_no,tenure"] + [f"{a},{b}" for a, b in zip(*rows.values(), strict=True)]
    source = write_tape(tmp_path / "in", "\n".join(lines) + "\n")
    done = run_both(source, tmp_path, capfd)
    assert done.code == 0, done.stderr.splitlines()[-1]
    meta = done.columns["loan_account_no"]
    assert meta["needs_review"] is True and meta["pii_class"] is None
    assert (meta["masking_action"], meta["action_source"]) == ("keep", "not_pii")
    shown = done.masked().get_column("loan_account_no").to_list()
    hidden = shown.count(REDACTED)
    assert 0 < hidden < 80 and meta["mask_stats"]["cells_redacted"] == hidden


# --- Final check: two IDs side by side in an odd grouping join into one long run ---

JOINED = {
    "two_mobiles_in_pairs": (
        "call 66 69 70 58 71, 80 21 10 72 85 later",
        ("6669705871", "8021107285"),
    ),
    "two_mobiles_in_pairs_no_comma": (
        "ph 68 90 89 58 44 71 95 35 15 61 later",
        ("6890895844", "7195351561"),
    ),
    "two_mobiles_one_grouped": ("call 903-525-96799428942062 later", ("9035259679", "9428942062")),
}


@pytest.mark.parametrize("case", sorted(JOINED), ids=sorted(JOINED))
def test_two_ids_in_an_odd_grouping_side_by_side_are_not_exported(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], case: str
) -> None:
    """The compact form joins both into one run of twenty digits, which no ID rule reads.
    A long run that the cell's own spans do not cover now makes the cell a hit."""
    spelled, plains = JOINED[case]
    remarks = notes()
    for row in (4, 40):
        remarks[row] = spelled
    done = run_both(
        write_tape(tmp_path / "in", tape({**BASE, "collector_remarks": remarks})), tmp_path, capfd
    )
    text = written(done, tmp_path)
    assert spelled not in text
    for plain in plains:
        assert plain not in text
    assert done.masked().get_column("collector_remarks").to_list()[4] == REDACTED


def test_two_plain_mobiles_side_by_side_are_still_tokenised_in_place(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Control: two mobiles the cell as written already shows are covered by its own
    spans, so the long run of the compact form adds nothing and the text is kept."""
    remarks = notes()
    remarks[9] = "ph 9876543210 9123456789 later"
    done = run_both(
        write_tape(tmp_path / "in", tape({**BASE, "collector_remarks": remarks})), tmp_path, capfd
    )
    text = written(done, tmp_path)
    assert "9876543210" not in text and "9123456789" not in text
    shown = done.masked().get_column("collector_remarks").to_list()[9]
    assert shown != REDACTED and shown.startswith("ph MOB_") and shown.endswith(" later")
