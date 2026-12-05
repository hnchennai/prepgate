# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-1, fix round 1: the cases the security review reproduced, one test each.

The clearing decision let personal data into `profile.json` and `findings.json` through a
cleared column. Every case here is a file written in the test. Each asserts that the
column is not cleared, and that the value in question is in no output at all.

Every value is made up. Dates of birth and ten-digit numbers are built from counters.
"""

import json
import random
import re
from pathlib import Path

import pytest

from helpers import REPO_CONFIG
from prepgate_engine import cli
from test_leak import FENCED_CHECKS, number_text, numbers_in, strings_in

ROWS = 400
AS_OF = "2026-10-31"


def csv_bytes(columns: dict[str, list[str]]) -> bytes:
    headers = list(columns)
    height = len(columns[headers[0]])
    assert all(len(cells) == height for cells in columns.values())
    lines = [",".join(headers)]
    for row in range(height):
        lines.append(",".join('"' + columns[header][row] + '"' for header in headers))
    return ("\n".join(lines) + "\n").encode("utf-8")


class Bundle:
    """What one Inspect wrote and printed."""

    def __init__(self, texts: dict[str, str]) -> None:
        self.texts = texts
        self.columns: dict[str, dict] = json.loads(texts["columns.json"])
        self.profile: dict = json.loads(texts["profile.json"])
        self.findings: list[dict] = json.loads(texts["findings.json"])["findings"]

    def entry(self, name: str) -> dict:
        return next(column for column in self.profile["columns"] if column["name"] == name)

    def cleared(self) -> set[str]:
        return {name for name, meta in self.columns.items() if meta["pii_cleared"]}

    def finding(self, check_id: str) -> dict:
        return next(item for item in self.findings if item["check_id"] == check_id)

    def everything(self) -> str:
        return "\n".join(self.texts.values())

    def payload(self, name: str) -> str:
        """What the cleared tier wrote for one column: its values and its fenced details."""
        parts = [json.dumps(self.entry(name).get("values"))]
        parts += [
            json.dumps(item["detail"])
            for item in self.findings
            if item["check_id"] in FENCED_CHECKS and name in item["columns"]
        ]
        return "[" + ",".join(parts) + "]"


def inspect(
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    columns: dict[str, list[str]],
    config: Path = REPO_CONFIG,
) -> Bundle:
    (tmp_path / "in").mkdir(parents=True)
    (tmp_path / "in" / "tape.csv").write_bytes(csv_bytes(columns))
    code = cli.main(
        [
            "run",
            *("--input", str(tmp_path / "in" / "tape.csv")),
            *("--out", str(tmp_path / "out")),
            *("--config", str(config)),
            *("--phase", "inspect", "--workspace", "ws-fix", "--as-of", AS_OF),
        ]
    )
    captured = capfd.readouterr()
    assert code == 0
    texts = {path.name: path.read_text() for path in sorted((tmp_path / "out").iterdir())}
    texts["stdout"], texts["stderr"] = captured.out, captured.err
    return Bundle(texts)


def loan_ids(rows: int = ROWS) -> list[str]:
    return [f"LN{n:07d}" for n in range(1, rows + 1)]


def loan_dates(rng: random.Random, rows: int = ROWS) -> list[str]:
    return [f"{rng.randint(13, 28):02d}/{rng.randint(1, 12):02d}/2025" for _ in range(rows)]


def birth_dates(rng: random.Random, rows: int = ROWS) -> list[str]:
    made = [
        f"{rng.randint(13, 28):02d}/{rng.randint(1, 12):02d}/{rng.randint(1962, 1999)}"
        for _ in range(rows)
    ]
    made[7] = "14/02/1961"  # the earliest one: the minimum the review saw written out
    return made


def pooled_amounts(rng: random.Random, rows: int = ROWS, pool: int = 120) -> list[str]:
    """Amounts that repeat, with five to seven digits and no round ones. A column of them
    is a quantity: not near-unique, and of several lengths."""
    values = sorted({rng.randint(30001, 4999999) | 1 for _ in range(pool)})
    return [str(rng.choice(values)) for _ in range(rows)]


EARLIEST_BIRTH = ("1961-02-14", "19610214", "14021961", "1961-02", "196102")


# --- B1: a header or a role never switches off what the values say ---


@pytest.mark.parametrize("header", ["dt", "disbursement_date", "disbursal_date"])
def test_b1_birth_dates_under_a_loan_date_header_are_not_cleared(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], header: str
) -> None:
    rng = random.Random(11)
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), header: birth_dates(rng)})
    meta = made.columns[header]
    assert meta["pii_cleared"] is False
    assert made.entry(header)["tier"] == "value_free" and "values" not in made.entry(header)
    assert not [text for text in EARLIEST_BIRTH if text in made.everything()]
    assert not [item for item in made.findings if header in item["columns"] and item["detail"]]


def test_b1_two_percent_birth_dates_inside_a_loan_date_column_block_clearing(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    rng = random.Random(12)
    dates = loan_dates(rng)
    born = birth_dates(rng)
    for row in range(8):  # 8 of 400 is 2%
        dates[row * 40 + 7] = born[row * 40 + 7]
    assert dates[7] == "14/02/1961"
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), "disbursal_date": dates})
    meta = made.columns["disbursal_date"]
    assert meta["pii_cleared"] is False and "old_dates" in meta["pii_basis"]
    assert "values" not in made.entry("disbursal_date")
    assert not [text for text in EARLIEST_BIRTH if text in made.everything()]


def test_b1_a_loan_date_column_with_no_old_date_is_still_cleared(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """The control: the rule is about old dates, not about every date column."""
    rng = random.Random(13)
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), "disbursal_date": loan_dates(rng)})
    assert made.cleared() == {"disbursal_date"}


def test_b1_gender_words_are_a_gender_column_whatever_the_header_says(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    rng = random.Random(14)
    words = [rng.choice(["M", "F", "Male", "Female"]) for _ in range(ROWS)]
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), "product": words})
    meta = made.columns["product"]
    assert (meta["pii_class"], meta["pii_cleared"]) == ("quasi_gender", False)
    assert "values" not in made.entry("product")


# --- B2: an identifier is not a quantity. No role, no clearing ---


def test_b2_identifiers_that_read_as_numbers_are_not_cleared(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    columns = {
        "loan_id": loan_ids(),
        "customer_id": [str(40000019 + 37 * n) for n in range(ROWS)],
        "ref_no": [str(51000023 + 41 * n) for n in range(ROWS)],
        "cif": [str(62000029 + 43 * n) for n in range(ROWS)],
        "emp_no": [str(1000 + 7 * n) for n in range(ROWS)],
    }
    made = inspect(tmp_path, capfd, columns)
    assert made.cleared() == set()
    for name in ("customer_id", "ref_no", "cif", "emp_no"):
        assert made.entry(name)["tier"] == "value_free" and "values" not in made.entry(name)
    everything = made.everything()
    for name in ("customer_id", "ref_no", "cif"):
        low, high = columns[name][0], columns[name][-1]
        assert low not in everything and high not in everything, name


def test_b2_a_column_with_no_known_role_is_never_cleared(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Every type: a number, a date, a flag, a short category."""
    rng = random.Random(21)
    columns = {
        "loan_id": loan_ids(),
        "col_2": pooled_amounts(rng),
        "some_day": loan_dates(rng),
        "is_ok": [rng.choice(["Y", "N"]) for _ in range(ROWS)],
        "kind": [rng.choice(["ALPHA", "BRAVO", "DELTA"]) for _ in range(ROWS)],
        "extra_no": [str(rng.randint(300, 900)) for _ in range(ROWS)],
        "sanctioned_amount": pooled_amounts(rng),
        "tenure": [str(rng.choice([12, 24, 36, 48])) for _ in range(ROWS)],
    }
    made = inspect(tmp_path, capfd, columns)
    assert made.cleared() == {"sanctioned_amount", "tenure"}, "the two with a known role"
    for name in ("col_2", "some_day", "is_ok", "kind", "extra_no"):
        assert "role_unknown" in made.columns[name]["pii_basis"], name


def test_b2_near_unique_numbers_of_one_length_are_not_cleared_under_any_role(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    ids = [str(70000031 + 53 * n) for n in range(ROWS)]
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), "sanctioned_amount": ids})
    meta = made.columns["sanctioned_amount"]
    assert meta["pii_cleared"] is False and "id_like_numbers" in meta["pii_basis"]
    assert ids[0] not in made.everything() and ids[-1] not in made.everything()


# --- B3: an ID written like a number, inside a number column ---

FORMATTED = {
    "mobile_with_lakh_commas": ("9,87,65,01,234", "9876501234"),
    "mobile_after_a_currency_word": ("INR9876501234", "9876501234"),
    "aadhaar_with_lakh_commas": ("2,34,56,78,90,124", "234567890124"),
    "aadhaar_with_thousand_commas": ("234,567,890,124", "234567890124"),
}


@pytest.mark.parametrize("case", sorted(FORMATTED))
def test_b3_a_formatted_id_in_an_amount_column_blocks_clearing(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], case: str
) -> None:
    cell, digits = FORMATTED[case]
    rng = random.Random(31)
    amounts = pooled_amounts(rng)
    amounts[50] = amounts[250] = cell
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), "sanctioned_amount": amounts})
    meta = made.columns["sanctioned_amount"]
    assert meta["pii_cleared"] is False
    # Changed in slice 3a-2 fix round 1 (S1): the scanners also read a copy of each cell
    # with a run of ten digits set apart from letters glued to it. `INR9876501234` then
    # reads as a mobile number, a pattern hit, which blocks clearing on its own.
    glued = case == "mobile_after_a_currency_word"
    assert ("pattern_hits" if glued else "long_digit_run") in meta["pii_basis"]
    assert "values" not in made.entry("sanctioned_amount")
    assert digits not in made.everything()
    assert not [n for _, n in numbers_in(made.profile) if digits in number_text(n)]


@pytest.mark.parametrize("cell", ["19850312", "12031985"], ids=["yyyymmdd", "ddmmyyyy"])
def test_b3_eight_digit_cells_that_read_as_old_dates_block_clearing(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], cell: str
) -> None:
    rng = random.Random(32)
    amounts = pooled_amounts(rng)
    for row in range(0, ROWS, 40):  # 10 of 400 is 2.5%
        amounts[row] = cell
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), "sanctioned_amount": amounts})
    meta = made.columns["sanctioned_amount"]
    assert meta["pii_cleared"] is False and "old_dates" in meta["pii_basis"]
    assert cell not in made.everything()


# --- B4: the cleared tier never shows one row's value ---


def two_figures(value: float) -> bool:
    return value == 0 or float(f"{value:.1e}") == float(value)


def test_b4_a_three_row_file_shows_no_statistic(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    columns = {
        "loan_id": ["LN0000001", "LN0000002", "LN0000003"],
        "sanctioned_amount": ["731253", "268417", "449871"],
        "disbursal_date": ["17/03/2025", "21/07/2025", "26/09/2025"],
    }
    made = inspect(tmp_path, capfd, columns)
    everything = made.everything()
    assert not [cell for cell in columns["sanctioned_amount"] if cell in everything]
    assert not [day for day in ("2025-03-17", "2025-07-21", "2025-09-26") if day in everything]
    for name in ("sanctioned_amount", "disbursal_date"):
        values = made.entry(name).get("values")
        assert values is None or (values["numeric"] is None and values["dates"] is None)
    assert not [i for i in made.findings if i["check_id"] in FENCED_CHECKS and i["detail"]]


def test_b4_numbers_show_five_rounded_percentiles_and_no_extreme(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    rng = random.Random(41)
    amounts = pooled_amounts(rng)
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), "sanctioned_amount": amounts})
    assert made.cleared() == {"sanctioned_amount"}
    numeric = made.entry("sanctioned_amount")["values"]["numeric"]
    # Fix round 2, R2: the mean is gone. This test asked for it in round 1.
    assert set(numeric) == {"quantiles"}
    assert list(numeric["quantiles"]) == ["p05", "p25", "p50", "p75", "p95"]
    assert all(two_figures(value) for value in numeric["quantiles"].values())
    low, high = min(amounts, key=int), max(amounts, key=int)
    payload = made.payload("sanctioned_amount")
    shown = {number_text(n) for _, n in numbers_in(json.loads(payload))}
    assert not [text for text in shown if low in text or high in text]
    outliers = made.finding("OUT-001")["detail"]
    assert set(outliers) == {"median_amount_rounded", "log_spread_thousandths"}
    assert all(two_figures(value) for value in outliers.values())


def test_b4_dates_show_months_only(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    rng = random.Random(42)
    dates = loan_dates(rng)
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), "disbursal_date": dates})
    assert made.cleared() == {"disbursal_date"}
    shown = made.entry("disbursal_date")["values"]["dates"]
    assert set(shown) == {"quantiles"}
    assert list(shown["quantiles"]) == ["p05", "p25", "p50", "p75", "p95"]
    assert all(re.fullmatch(r"2025-(0[1-9]|1[0-2])", text) for text in shown["quantiles"].values())
    latest = made.finding("TIM-001")["detail"]
    assert set(latest) == {"lag_months", "latest_yyyymm"}
    assert latest["latest_yyyymm"] == 202512 and latest["lag_months"] == 10
    payload = made.payload("disbursal_date")
    assert not re.search(r"\d{4}-\d{2}-\d{2}", payload), "no day of any date"
    assert not [n for _, n in numbers_in(json.loads(payload)) if n > 20000000], "no yyyymmdd"
    assert not [s for s in strings_in(json.loads(payload)) if re.fullmatch(r"\d{8}", s)]


def test_b4_under_a_hundred_cells_there_is_no_statistic_and_no_fenced_detail(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    rng = random.Random(43)
    amounts = pooled_amounts(rng)
    dates = loan_dates(rng)
    flags = [rng.choice(["Y", "N"]) for _ in range(ROWS)]
    for row in range(ROWS):
        if row % 5:  # 80 of 400 are left
            amounts[row] = dates[row] = flags[row] = ""
    columns = {
        "loan_id": loan_ids(),
        "sanctioned_amount": amounts,
        "disbursal_date": dates,
        "settlement_flag": flags,
    }
    made = inspect(tmp_path, capfd, columns)
    for name in ("sanctioned_amount", "disbursal_date", "settlement_flag"):
        values = made.entry(name).get("values")
        if values is not None:
            assert values["numeric"] is None and values["dates"] is None, name
            assert values["top_values"] is None, name
    assert not [i for i in made.findings if i["check_id"] in FENCED_CHECKS and i["detail"]]
    gaps = made.finding("TIM-003")
    assert (gaps["denominator"], gaps["pass_share"]) == (None, None)


# --- S1: protected attributes under other headers ---


@pytest.mark.parametrize(
    "header",
    ["is_female", "female_flag", "minority_flag", "disability", "hindu", "caste_cat"],
)
def test_s1_a_protected_word_in_the_header_blocks_clearing_and_sets_the_flag(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], header: str
) -> None:
    rng = random.Random(51)
    cells = [rng.choice(["Y", "N"]) for _ in range(ROWS)]
    if header == "caste_cat":
        cells = [rng.choice(["GEN", "OBC", "SC", "ST"]) for _ in range(ROWS)]
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), header: cells})
    meta = made.columns[header]
    assert meta["pii_cleared"] is False and "protected_attribute" in meta["pii_basis"]
    assert meta["protected"] is True
    assert "values" not in made.entry(header)


# --- the property: no long value of a cleared column is in the profile or the findings ---


def digit_forms(cell: str) -> set[str]:
    """How a cell of a number or date column could be written out, digits only."""
    forms = {re.sub(r"\D", "", cell)}
    day = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", cell)
    if day:
        d, m, y = day.groups()
        forms |= {y + m + d, d + m + y}
    return {form for form in forms if len(form) >= 6}


@pytest.mark.parametrize("seed", range(8))
def test_property_no_long_cell_of_a_cleared_number_or_date_column_is_written_out(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], seed: int
) -> None:
    rng = random.Random(900 + seed)
    rows = rng.choice([120, 300, 700])
    pool = rng.choice([40, 90, 200])
    columns = {
        "loan_id": loan_ids(rows),
        "sanctioned_amount": pooled_amounts(rng, rows, pool),
        "emi_amount": [f"{cell}.{rng.randint(11, 99)}" for cell in pooled_amounts(rng, rows, pool)],
        "outstanding_principal": pooled_amounts(rng, rows, pool),
        "disbursal_date": loan_dates(rng, rows),
        "sanction_date": loan_dates(rng, rows),
        "tenure": [str(rng.choice([12, 18, 24, 36, 48, 60])) for _ in range(rows)],
    }
    made = inspect(tmp_path, capfd, columns)
    looked = 0
    for name in sorted(made.cleared()):
        kind = made.entry(name)["inferred_type"]
        if kind not in ("integer", "decimal", "amount", "date"):
            continue
        cells = set().union(*(digit_forms(cell) for cell in columns[name]))
        payload = json.loads(made.payload(name))
        written = {re.sub(r"\D", "", number_text(n)) for _, n in numbers_in(payload)}
        written |= {re.sub(r"\D", "", text) for text in strings_in(payload)}
        hits = [form for form in cells if any(form in text for text in written)]
        assert hits == [], f"{len(hits)} value(s) of a cleared column were written out"
        looked += bool(cells)
    assert looked >= 2, "the property was held against something"
