# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-1, fix round 2: two combinations that still gave away one person's value,
a long email, and a floor.

Every value is made up.
"""

import json
import random
from pathlib import Path

import pytest

from helpers import REPO_CONFIG, config_with
from prepgate_engine.config import load_config
from prepgate_engine.pii.config import (
    PROTECTED_HEADER_WORDS_CORE,
    RECOGNISERS_FILE,
    load_recognisers,
)
from prepgate_engine.pii.text_scanner import NativeScanner
from test_fix_round_1 import ROWS, inspect, loan_dates, loan_ids
from test_leak import numbers_in

RECOGNISERS = load_recognisers(load_config(REPO_CONFIG))
SCANNER = NativeScanner(RECOGNISERS)


# --- R1: the list of empty months stays inside the p05 to p95 window ---


def test_r1_no_month_outside_the_percentile_window_is_in_the_findings(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Seven birth dates in 400 loan dates: under the old-dates limit, so the column is
    cleared. The list of empty months ran from the earliest birth month on, and the
    months missing from it were the borrowers' birth months."""
    rng = random.Random(101)
    dates = loan_dates(rng)
    born = ["14/08/1958", "03/02/1961", "21/11/1964", "09/05/1969", "30/01/1972"]
    born += ["17/07/1975", "25/12/1979"]
    for place, day in enumerate(born):
        dates[place * 50 + 9] = day
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), "disbursal_date": dates})
    assert made.cleared() == {"disbursal_date"}, "1.75% old dates is under the limit"
    shown = made.entry("disbursal_date")["values"]["dates"]["quantiles"]
    low, high = (int(shown[key].replace("-", "")) for key in ("p05", "p95"))
    assert low >= 202501
    gaps = made.finding("TIM-003")
    detail = gaps["detail"]
    assert set(detail) == {"empty_months_yyyymm", "window_from_yyyymm", "window_to_yyyymm"}
    assert (detail["window_from_yyyymm"], detail["window_to_yyyymm"]) == (low, high)
    assert all(low <= month <= high for month in detail["empty_months_yyyymm"])
    # The count and the denominator are of the same window.
    window_months = (high // 100 - low // 100) * 12 + high % 100 - low % 100 + 1
    assert gaps["denominator"] == window_months
    assert gaps["count"] == len(detail["empty_months_yyyymm"]) <= window_months
    # No month before the p05 month, as a number, anywhere in the findings.
    findings = json.loads(made.texts["findings.json"])
    early = [n for _, n in numbers_in(findings) if isinstance(n, int) and 190001 <= n < low]
    assert early == []
    assert not [year for year in ("1958", "1961", "1964") if f'"{year}' in made.everything()]


def test_r1_the_count_of_a_column_that_is_not_cleared_is_of_the_same_window(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Ten birth dates is 2.5%: not cleared. Its count of empty months, over the whole
    span, would be several hundred and would say how old the oldest date is."""
    rng = random.Random(102)
    dates = loan_dates(rng)
    for place in range(10):
        dates[place * 40 + 3] = f"1{place + 1:01d}/0{place % 9 + 1}/19{58 + place}"
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), "disbursal_date": dates})
    assert made.cleared() == set()
    gaps = made.finding("TIM-003")
    assert (gaps["reason"], gaps["denominator"], gaps["detail"]) == (
        "withheld_not_cleared",
        None,
        {},
    )
    assert gaps["count"] <= 12


# --- R2: no mean beside the percentiles ---


def test_r2_the_cleared_tier_writes_no_mean(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """99 rows at 50000 and one at 4,237,000. The mean was 92000 beside percentiles that
    were all 50000, so the one large amount could be worked out to two figures."""
    amounts = ["50000"] * 100
    amounts[37] = "4237000"
    columns = {"loan_id": loan_ids(100), "sanctioned_amount": amounts}
    made = inspect(tmp_path, capfd, columns)
    assert made.cleared() == {"sanctioned_amount"}
    numeric = made.entry("sanctioned_amount")["values"]["numeric"]
    assert set(numeric) == {"quantiles"}
    assert set(numeric["quantiles"].values()) == {50000.0}
    payload = json.loads(made.payload("sanctioned_amount"))
    assert {n for _, n in numbers_in(payload) if n > 100} == {50000.0}
    assert "92000" not in made.everything() and "4237000" not in made.everything()


# --- R3: an email with a long local part is one span ---


@pytest.mark.parametrize("length", [64, 65, 100, 300])
def test_r3_an_email_with_a_long_local_part_is_one_span(length: int) -> None:
    for local in ("a" * length, ("asha.rao_" * length)[:length]):
        token = f"{local}@example.com"
        text = f"mail {token} today"
        spans = SCANNER.scan(text)
        assert [(s.pii_class, text[s.start : s.end]) for s in spans] == [("email", token)], length


# --- R4: the protected words cannot be emptied by config ---


def test_r4_config_can_add_protected_words_and_cannot_take_the_core_away(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert {"gender", "female", "caste", "religion", "minority", "disability"} <= set(
        PROTECTED_HEADER_WORDS_CORE
    )
    emptied = config_with(
        tmp_path,
        {
            RECOGNISERS_FILE: [
                (
                    "  protected_header_words: [gender,",
                    "  protected_header_words: [orphan]\n  words_before: [gender,",
                )
            ]
        },
    )
    words = load_recognisers(load_config(emptied)).clearing.protected_header_words
    assert set(PROTECTED_HEADER_WORDS_CORE) <= set(words) and "orphan" in words
    rng = random.Random(104)
    flags = [rng.choice(["Y", "N"]) for _ in range(ROWS)]
    made = inspect(tmp_path / "run", capfd, {"loan_id": loan_ids(), "is_female": flags}, emptied)
    meta = made.columns["is_female"]
    assert meta["pii_cleared"] is False and "protected_attribute" in meta["pii_basis"]
    assert meta["protected"] is True
