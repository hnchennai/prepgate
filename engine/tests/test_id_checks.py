# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-1, decision 9: the ID format checks and the shared mobile, on small files.

The full comparison with the generator's manifest is in `test_checks_manifest.py`. These
pin the two definitions the generator's README asks about, and the edges.
"""

from pathlib import Path

from checks_helpers import checked, tally, tape
from prepgate_engine.pii.validators import verhoeff_valid

FILL = [[f"L{n:04d}", f"C{n:04d}"] for n in range(1, 31)]


def one_column(tmp_path: Path, header: str, role: str, cells: list[str]) -> tuple:
    rows = [[*FILL[n], cells[n] if n < len(cells) else ""] for n in range(30)]
    run = checked(tmp_path, tape(["loan_id", "customer_id", header], rows), roles={header: role})
    check_id = {
        "pan": "VAL-020",
        "aadhaar": "VAL-021",
        "mobile": "VAL-022",
        "email": "VAL-023",
        "ifsc": "VAL-024",
        "bank_account_number": "VAL-025",
        "pin_code": "VAL-026",
    }[role]
    return tally(run, check_id, header)


def test_a_spaced_bank_account_passes_the_format_check(tmp_path: Path) -> None:
    """Confirmed: the same account written with spaces or hyphens is still 9 to 18 digits."""
    cells = ["123456789", "1234 5678 9012", "1234-5678-9012", "000123456789012345"]
    cells += ["12345678", "1234567890123456789", "12345678A", "12  3456789", "4.12346E+11"]
    assert one_column(tmp_path, "bank_account_no", "bank_account_number", cells) == (
        "ok",
        5,
        9,
        [6, 7, 8, 9, 10],
    )


def test_aadhaar_format_needs_shape_first_digit_and_checksum(tmp_path: Path) -> None:
    good = next(str(n) for n in range(234567890120, 234567890130) if verhoeff_valid(str(n)))
    bad = str(int(good) + 1)
    low = next(str(n) for n in range(134567890120, 134567890130) if verhoeff_valid(str(n)))
    cells = [good, f"{good[:4]} {good[4:8]} {good[8:]}", f"{good[:4]}-{good[4:8]}-{good[8:]}"]
    cells += [bad, low, good[:11], "4.12346E+11", good + ".0"]
    assert one_column(tmp_path, "aadhaar_no", "aadhaar", cells) == ("ok", 5, 8, [5, 6, 7, 8, 9])


def test_pan_mobile_email_ifsc_and_pin_formats(tmp_path: Path) -> None:
    for number, (header, role, cells, failing) in enumerate(
        [
            ("pan_no", "pan", ["ABCPK1234L", "abcpk1234l ", "ABCDK1234L", "ABCPK123L"], 2),
            ("mobile_no", "mobile", ["9876543210", "+91 98765 43210", "5876543210", "98765"], 2),
            ("email_id", "email", ["a.b@example.com", "A@EXAMPLE.ORG", "a.b@example", "a b"], 2),
            ("ifsc_code", "ifsc", ["HDFC0AB1234", "hdfc0ab1234", "HDFC1AB1234", "HDFC0AB123"], 2),
            ("pin_code", "pin_code", ["600001", "110001", "012345", "60001", "6000011"], 3),
        ]
    ):
        status, count, denominator, rows = one_column(tmp_path / str(number), header, role, cells)
        assert (status, count, denominator) == ("ok", failing, len(cells)), header
        assert rows == list(range(len(cells) - failing + 2, len(cells) + 2)), header


def test_shared_mobile_counts_rows_under_more_than_one_customer(tmp_path: Path) -> None:
    """Confirmed: the denominator is rows with a valid mobile and a customer id."""
    rows = [
        ["L01", "C1", "9876543210"],
        ["L02", "C2", "+91 98765 43210"],  # the same number, another borrower
        ["L03", "C3", "9123456780"],
        ["L04", "C3", "09123456780"],  # the same borrower twice: not shared
        ["L05", "", "9876543210"],  # no customer id: cannot be asked
        ["L06", "C6", "12345"],  # not a valid mobile
        ["L07", "C7", ""],
        ["L08", "c1", "98765-43210"],  # C1 again, in lower case
    ]
    rows += [[f"L{n}", f"C{n}", f"98{n:08d}"] for n in range(10, 32)]
    run = checked(
        tmp_path,
        tape(["loan_id", "customer_id", "mobile_no"], rows),
        roles={"mobile_no": "mobile", "customer_id": "customer_id"},
    )
    assert tally(run, "UNQ-003") == ("ok", 3, 27, [2, 3, 9])


# --- decision 12: the three fenced details, for a cleared column only ---


def fenced(tmp_path: Path, cleared: tuple[str, ...], height: int = 120) -> dict[str, dict]:
    rows = []
    for n in range(height):
        month = 1 + n % 4 if n % 4 != 2 else 9  # January, February, April and September
        rows.append([f"L{n:04d}", f"{10 + n % 15:02d}/{month:02d}/2026", str(1000 * (n % 7 + 2))])
    rows[5][2] = "90000000"
    run = checked(
        tmp_path,
        tape(["loan_id", "disbursal_date", "sanctioned_amount"], rows),
        roles={"disbursal_date": "disbursal_date", "sanctioned_amount": "sanctioned_amount"},
        cleared=cleared,
    )
    return {
        finding.entry.id: finding.result.detail
        for finding in run.findings
        if finding.entry.id in ("OUT-001", "TIM-001", "TIM-003")
    }


def test_fenced_details_are_written_for_cleared_columns_only(tmp_path: Path) -> None:
    hidden = fenced(tmp_path / "a", ())
    assert hidden == {"OUT-001": {}, "TIM-001": {}, "TIM-003": {}}
    shown = fenced(tmp_path / "b", ("disbursal_date", "sanctioned_amount"))
    # Fix round 2, R1: the window is stated, and the list is of the window.
    assert shown["TIM-003"] == {
        "window_from_yyyymm": 202601,
        "window_to_yyyymm": 202609,
        "empty_months_yyyymm": [202603, 202605, 202606, 202607, 202608],
    }
    # Fix round 1, B4: the latest month and the lag in whole months, never the day. This
    # test pinned `lag_days` and `latest_yyyymmdd` before.
    assert shown["TIM-001"] == {"lag_months": 1, "latest_yyyymm": 202609}
    assert shown["OUT-001"]["median_amount_rounded"] == 5000
    spread = shown["OUT-001"]["log_spread_thousandths"]
    assert spread > 0 and float(f"{spread:.1e}") == spread, "two significant figures"
    # One of two: the date column alone is cleared.
    partly = fenced(tmp_path / "c", ("disbursal_date",))
    assert partly["OUT-001"] == {} and partly["TIM-003"] == shown["TIM-003"]
    # Under a hundred cells a cleared column gets no detail either.
    few = fenced(tmp_path / "d", ("disbursal_date", "sanctioned_amount"), height=60)
    assert few == {"OUT-001": {}, "TIM-001": {}, "TIM-003": {}}
