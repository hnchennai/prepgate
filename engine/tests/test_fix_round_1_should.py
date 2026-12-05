# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-1, fix round 1, the should-fix items: S2 to S7.

Header scan gaps, the limits config cannot move, the cost of one cell, the gate report,
review flags, and ID checks that follow detection. Every value is made up.
"""

import hashlib
import json
import random
import time
from pathlib import Path

import polars as pl
import pytest

from helpers import REPO_CONFIG, config_with, ingest_context
from prepgate_engine import cli
from prepgate_engine.checks import run_checks
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.step import IngestStep, cell_kinds, ingest_report
from prepgate_engine.pii.config import GATE_FILE, RECOGNISERS_FILE, load_recognisers
from prepgate_engine.pii.gate import run_gate
from prepgate_engine.pii.headers import header_hint
from prepgate_engine.pii.step import DetectPiiStep, check_clearable_roles, scan_column
from prepgate_engine.pii.text_scanner import NativeScanner
from prepgate_engine.profile.step import ProfileStep
from prepgate_engine.settings import PROFILE_FILE, load_dictionary, load_profile_settings
from test_fix_round_1 import ROWS, Bundle, inspect, loan_ids, pooled_amounts
from test_pii_gate import hand_built, rows_of
from test_pii_gate import inspect as gate_inspect

CONFIG = load_config(REPO_CONFIG)
RECOGNISERS = load_recognisers(CONFIG)
DICTIONARY = load_dictionary(CONFIG)
SCANNER = NativeScanner(RECOGNISERS)


# --- S2: header cells that carry an ID in a form the scan did not read ---

HIDDEN_HEADERS = {
    "pan_one_character_apart": ("A B C P K 1 2 3 4 L", "abcpk1234l"),
    "pan_with_dots_between": ("A.B.C.P.K.1.2.3.4.L", "abcpk1234l"),
    "email_with_at_and_dot": ("ravi at example dot com", "raviatexampledotcom"),
    "email_with_at_and_dot_and_underscores": ("asha_rao_at_mail_dot_in", "asharaoatmaildotin"),
    "digits_spelled_as_words": ("nine eight seven six five", "nineeightsevensixfive"),
    "three_single_letters": ("K R S", "krs"),
    "initials_and_a_word": ("R K S Iyer", "rksiyer"),
}
STILL_SHOWN = [
    "Loan A/c No",
    "Balance at Month End",
    "dpd_0_30",
    "overdue_0_30_days",
    "Rate of Interest",
    "No of EMIs Paid",
    "Sanction Amount (Rs)",
]


def header_run(tmp_path: Path, capfd: pytest.CaptureFixture[str], headers: list[str]) -> Bundle:
    columns = {
        header: [f"V{n:04d}{place}" for n in range(150)] for place, header in enumerate(headers)
    }
    return inspect(tmp_path, capfd, columns)


@pytest.mark.parametrize("case", sorted(HIDDEN_HEADERS))
def test_s2_a_header_that_carries_an_id_in_another_form_is_hidden(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], case: str
) -> None:
    text, needle = HIDDEN_HEADERS[case]
    made = header_run(tmp_path, capfd, ["loan_id", "sanction_amount", text, "branch", "status"])
    names = [column["name"] for column in made.profile["columns"]]
    assert names == ["loan_id", "sanction_amount", "column_003", "branch", "status"]
    assert made.profile["structure"]["unsafe_headers"] == [3]
    everything = "".join(char for char in made.everything().lower() if char.isalnum())
    assert needle not in everything
    assert text.lower() not in made.everything().lower()


def test_s2_ordinary_headers_are_still_shown(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    made = header_run(tmp_path, capfd, ["loan_id", "sanction_amount", *STILL_SHOWN])
    names = [column["name"] for column in made.profile["columns"]]
    assert names == ["loan_id", "sanction_amount", *STILL_SHOWN]
    assert made.profile["structure"]["unsafe_headers"] == []


# --- S3: limits that config cannot move ---

REFUSED_EDITS = {
    "pattern_cells_above_zero": ("max_pattern_cells: 0", "max_pattern_cells: 1"),
    "text_made_clearable": ("boolean, category, code]", "boolean, category, code, text]"),
    "free_text_made_clearable": ("boolean, category, code]", "boolean, category, code, free_text]"),
    "id_made_clearable": ("boolean, category, code]", "boolean, category, code, id]"),
    "no_clearable_role": ("clearable_roles: [sanctioned_amount", "clearable_roles: []\n  was: [x"),
    "medium_band": ("role_min_band: high", "role_min_band: medium"),
    "birth_age_raised": ("birth_date_min_age_years: 15", "birth_date_min_age_years: 40"),
    "old_date_share_raised": ("old_date_max_share: 0.02", "old_date_max_share: 0.5"),
    "digit_run_raised": ("long_digit_run_min_digits: 10", "long_digit_run_min_digits: 30"),
    "id_ratio_raised": ("id_like_distinct_ratio: 0.5", "id_like_distinct_ratio: 0.99"),
    "id_length_share_raised": ("id_like_one_length_share: 0.9", "id_like_one_length_share: 1.0"),
    "statistics_floor_lowered": ("statistics_min_cells: 100", "statistics_min_cells: 5"),
    "cell_cap_raised": ("max_cell_chars: 2000", "max_cell_chars: 5000000"),
    "at_sign_cap_raised": ("max_at_signs_per_cell: 20", "max_at_signs_per_cell: 5000"),
}


@pytest.mark.parametrize("case", sorted(REFUSED_EDITS))
def test_s3_a_config_that_would_switch_off_fail_closed_is_refused(
    tmp_path: Path, case: str
) -> None:
    config = load_config(config_with(tmp_path, {RECOGNISERS_FILE: [REFUSED_EDITS[case]]}))
    with pytest.raises(EngineError) as caught:
        load_recognisers(config)
    assert caught.value.code is ErrorCode.CONFIG_VALUE_INVALID


@pytest.mark.parametrize("role", ["customer_id", "name", "gender", "pin_code", "no_such_role"])
def test_s3_a_role_that_expects_an_id_or_is_pii_or_protected_cannot_be_made_clearable(
    tmp_path: Path, role: str
) -> None:
    edit = ("clearable_roles: [sanctioned_amount", f"clearable_roles: [{role}, sanctioned_amount")
    config = load_config(config_with(tmp_path, {RECOGNISERS_FILE: [edit]}))
    with pytest.raises(EngineError) as caught:
        check_clearable_roles(load_recognisers(config), load_dictionary(config))
    assert caught.value.code is ErrorCode.CONFIG_VALUE_INVALID
    check_clearable_roles(RECOGNISERS, DICTIONARY)


def test_s3_a_percentile_near_the_ends_is_refused(tmp_path: Path) -> None:
    for old, new in (("[0.05, 0.25", "[0.01, 0.25"), ("0.75, 0.95]", "0.75, 0.99]")):
        folder = config_with(tmp_path / new[1:5], {PROFILE_FILE: [(old, new)]})
        with pytest.raises(EngineError) as caught:
            load_profile_settings(load_config(folder))
        assert caught.value.code is ErrorCode.CONFIG_VALUE_INVALID


def test_s3_a_pattern_that_backtracks_without_end_is_refused_in_bounded_time(
    tmp_path: Path,
) -> None:
    """A group of one or more, repeated one or more times, before a character that is not
    there. Python `re` doubles its work with every character."""
    old = "    text: '{B}[A-Za-z]{4}0[A-Za-z0-9]{6}{B}'"
    new = "    text: '(?:[A-Za-z]+)+[0-9]{B}'"
    config = load_config(config_with(tmp_path, {RECOGNISERS_FILE: [(old, new)]}))
    started = time.perf_counter()
    with pytest.raises(EngineError) as caught:
        load_recognisers(config)
    assert caught.value.code is ErrorCode.CONFIG_VALUE_INVALID
    assert time.perf_counter() - started < 20


# --- S4: the cost of one cell is bounded, and an email span covers its whole token ---


def test_s4_a_megabyte_cell_of_at_signs_is_counted_and_not_scanned() -> None:
    cell = "a@" * 500_000
    frame = pl.DataFrame({"remarks": [cell] * 100 + ["call 9876543210 today"] * 20})
    started = time.perf_counter()
    made = scan_column(frame, "remarks", RECOGNISERS, SCANNER)
    seconds = time.perf_counter() - started
    print(f"MEASURED 100 cells of 1 MB of at signs: {seconds:.2f} s")
    assert made.too_long == 100 and len(made.spans) == 20
    assert seconds < 10, "it took 46 seconds before"


def test_s4_a_short_cell_with_many_at_signs_is_counted_too() -> None:
    frame = pl.DataFrame({"remarks": ["a.a.a@" * 300, "mail asha@example.com please"]})
    made = scan_column(frame, "remarks", RECOGNISERS, SCANNER)
    assert made.too_long == 1 and list(made.spans) == [1]
    assert SCANNER.scan("a.a.a@" * 300) == [], "the scanner itself does not start on such a cell"
    assert SCANNER.scan("x" * 5000 + " 9876543210") == []


def test_s4_a_column_with_a_cell_too_long_to_scan_is_suggested_for_redaction(
    tmp_path: Path,
) -> None:
    rng = random.Random(61)
    remarks = [
        rng.choice(["customer asked for a call back next week", "promise to pay on the fifth"])
        for _ in range(ROWS)
    ]
    remarks[3] = "spoke to borrower and noted alternate number 9876543210"
    remarks[9] = "x@" * 3000
    lines = ["loan_id,sanctioned_amount,collector_remarks"]
    lines += [f"LN{n:07d},{(n % 9 + 1) * 25000},{text}" for n, text in enumerate(remarks)]
    ctx = ingest_context(tmp_path, ("\n".join(lines) + "\n").encode())
    IngestStep().run(ctx)
    DetectPiiStep().run(ctx)
    meta = ctx.columns["collector_remarks"]
    assert meta.pii_class == "free_text" and meta.pii_stats["cells_too_long_to_scan"] == 1
    assert (meta.suggested_action, meta.needs_review) == ("redact", True)
    assert meta.pii_stats["cells_with_mobile"] == 1


def test_s4_an_email_span_covers_the_whole_token_back_to_the_white_space() -> None:
    local = "a.very.long.local.part." * 5 + "asha"
    assert len(local) > 64
    text = f"mail {local}@example.com today"
    spans = SCANNER.scan(text)
    assert [(span.pii_class, text[span.start : span.end]) for span in spans] == [
        ("email", f"{local}@example.com")
    ]
    # A character the pattern does not take as part of an email is still part of the token.
    text = "write to o'brien/asha@example.com now"
    spans = SCANNER.scan(text)
    assert [text[span.start : span.end] for span in spans] == ["o'brien/asha@example.com"]


# --- S5: the gate report ---


def edited_manifest(folder: Path, change) -> tuple[Path, Path]:  # type: ignore[no-untyped-def]
    source, manifest_path = hand_built(folder)
    manifest = json.loads(manifest_path.read_text())
    change(manifest)
    manifest_path.write_text(json.dumps(manifest))
    return source, manifest_path


def test_s5_a_pattern_class_column_row_is_gated_like_its_cells(tmp_path: Path) -> None:
    def miss(manifest: dict) -> None:
        # The manifest says the loan id column is IFSC codes. The engine will not find it.
        manifest["columns"][0]["truth"] = {"kind": "pii", "class": "ifsc"}

    source, manifest = edited_manifest(tmp_path / "in", miss)
    gate_inspect(source, tmp_path / "out")
    report = run_gate([(tmp_path / "out", manifest)], CONFIG)
    row = rows_of(report)[("ifsc", "columns")]
    assert (row["planted"], row["found"]) == (1, 0)
    assert row["gated_recall"] is True and row["threshold_recall"] == 0.99
    assert row["passed"] is False and "below_threshold:ifsc:columns" in report["failures"]


def test_s5_text_only_figures_are_given_beside_the_pooled_ones(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source, manifest = hand_built(tmp_path / "in")
    gate_inspect(source, tmp_path / "out")
    report = run_gate([(tmp_path / "out", manifest)], CONFIG)
    text_only = {item["class"]: item for item in report["text_only"]}
    assert set(text_only) == {"pan", "aadhaar", "mobile", "email", "ifsc"}
    mobile = text_only["mobile"]
    assert (mobile["recall"], mobile["precision"]) == (1.0, round(10 / 17, 6))
    assert mobile["pooled_precision"] == round(10 / 17, 6)
    assert mobile["precision_gated"] is False
    capfd.readouterr()
    arguments = ["gate", "--bundle", str(tmp_path / "out"), "--manifest", str(manifest)]
    assert cli.main([*arguments, "--config", str(REPO_CONFIG)]) == 1
    said = json.loads(capfd.readouterr().out)
    assert said["text_only"] == report["text_only"]


def test_s5_a_column_found_under_another_class_is_listed_as_a_label_error(tmp_path: Path) -> None:
    def relabel(manifest: dict) -> None:
        manifest["columns"][1]["truth"] = {"kind": "pii", "class": "ifsc"}  # the PAN column

    source, manifest = edited_manifest(tmp_path / "in", relabel)
    gate_inspect(source, tmp_path / "out")
    report = run_gate([(tmp_path / "out", manifest)], CONFIG)
    row = rows_of(report)[("ifsc", "columns")]
    assert (row["planted"], row["found"], row["found_under_other_class"]) == (1, 1, 1)
    assert report["label_errors"] == [
        {"class": "ifsc", "engine_class": "pan", "level": "columns", "count": 1},
        {"class": "ifsc", "engine_class": "pan", "level": "structured_cells", "count": 200},
    ]
    assert report["found_means"] == "masked_under_any_class"


def test_s5_no_text_of_the_manifest_reaches_the_report(tmp_path: Path) -> None:
    odd = "Asha Rao 9876501234"

    def poison(manifest: dict) -> None:
        manifest["columns"][0]["truth"] = {"kind": "pii", "class": odd}
        manifest["columns"][4]["truth"]["lookalike_kind"] = odd
        manifest["columns"][5]["truth"] = {"kind": odd}

    source, manifest_path = edited_manifest(tmp_path / "in", poison)
    spans = tmp_path / "in" / "hand.spans.jsonl"
    records = [json.loads(line) for line in spans.read_text().splitlines()]
    for record in records:
        if record.get("class") == "name_in_text":
            record["class"] = odd
        if record.get("kind") == "lookalike":
            record["lookalike_kind"] = odd
    spans.write_text("".join(json.dumps(record) + "\n" for record in records))
    gate_inspect(source, tmp_path / "out")
    report = run_gate([(tmp_path / "out", manifest_path)], CONFIG)
    text = json.dumps(report)
    assert "Asha" not in text and "9876501234" not in text and "hand.csv" not in text
    assert {"item": "unknown", "outcome": "not_masked", "count": 6} in report["not_gated"]
    assert ("mobile", "text_spans", "lookalike:unknown") in {
        (i["class"], i["level"], i["reason"]) for i in report["false_alarm_why"]
    }
    assert report["files"] == [{"sha256": hashlib.sha256(source.read_bytes()).hexdigest()}]
    assert ("unknown", "columns", "column_not_tagged") in {
        (i["class"], i["level"], i["reason"]) for i in report["missed_why"]
    }


def test_s5_the_report_is_written_inside_or_beside_the_bundle_only(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source, manifest = hand_built(tmp_path / "in")
    gate_inspect(source, tmp_path / "work" / "out")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    arguments = ["gate", "--bundle", str(tmp_path / "work" / "out"), "--manifest", str(manifest)]
    arguments += ["--config", str(REPO_CONFIG)]
    capfd.readouterr()
    assert cli.main([*arguments, "--report", str(elsewhere / "report.json")]) == 1
    refused = capfd.readouterr()
    assert "USAGE" in refused.out + refused.err and "below_threshold" not in refused.out
    assert not (elsewhere / "report.json").exists()
    assert cli.main([*arguments, "--report", str(tmp_path / "work" / "beside.json")]) == 1
    assert cli.main([*arguments, "--report", str(tmp_path / "work" / "out" / "in.json")]) == 1
    assert (tmp_path / "work" / "beside.json").is_file()
    assert (tmp_path / "work" / "out" / "in.json").is_file()


# --- S6: name hints, review flags, a PAN with spaces inside it ---


@pytest.mark.parametrize(
    ("header", "hinted"),
    [
        ("Customer", "name"),
        ("Client", "name"),
        ("Beneficiary", "name"),
        ("Payee", "name"),
        ("Nominee", "name"),
        ("Customer ID", None),
        ("customer_mobile", "mobile"),
        ("A C No", "bank_account"),
        ("a/c number", "bank_account"),
        ("SB A C", "bank_account"),
        ("Loan A C No", None),
    ],
)
def test_s6_name_words_and_the_account_abbreviation_are_read(
    header: str, hinted: str | None
) -> None:
    assert header_hint(header, RECOGNISERS, DICTIONARY).hinted == hinted


def test_s6_name_like_text_and_account_like_digits_with_no_class_ask_for_review(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    rng = random.Random(71)
    first = ["Asha", "Ravi", "Meena", "Imran", "Divya", "Vijay", "Anita", "Kiran", "Latha", "Manoj"]
    last = ["Rao", "Iyer", "Khan", "Nair", "Patel", "Singh", "Das", "Menon", "Reddy", "Bose"]
    columns = {
        "loan_id": loan_ids(),
        "sanctioned_amount": pooled_amounts(rng),
        # Three staff names under a header the hint list does not know.
        "verified_by": [rng.choice(["Asha Rao", "Ravi Iyer", "Imran Khan"]) for _ in range(ROWS)],
        "sourced_through": [f"{rng.choice(first)} {rng.choice(last)}" for _ in range(ROWS)],
        "receipt_no": [str(rng.randint(10**13, 10**14 - 1)) for _ in range(ROWS)],
        "product": [rng.choice(["Home Loan", "Gold Loan", "Car Loan"]) for _ in range(ROWS)],
    }
    made = inspect(tmp_path, capfd, columns)
    for name in ("verified_by", "sourced_through"):
        meta = made.columns[name]
        assert (meta["pii_class"], meta["pii_cleared"], meta["needs_review"]) == (None, False, True)
        assert "name_like_shape" in meta["pii_basis"], name
    receipt = made.columns["receipt_no"]
    assert (receipt["pii_class"], receipt["needs_review"]) == (None, True)
    assert "account_like_digits" in receipt["pii_basis"]
    # A two-word category under a role the dictionary knows is explained by its role.
    assert "name_like_shape" not in made.columns["product"]["pii_basis"]


@pytest.mark.parametrize("header", ["pan_no", "col_3"])
def test_s6_a_pan_column_typed_with_spaces_or_hyphens_is_tagged(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], header: str
) -> None:
    rng = random.Random(72)

    def pan(spaced: bool) -> str:
        letters = "".join(rng.choice("ABCDEFGH") for _ in range(3)) + "P" + rng.choice("KLMN")
        digits = f"{rng.randint(1000, 9999)}"
        end = rng.choice("ABCD")
        if not spaced:
            return letters + digits + end
        gap = rng.choice([" ", "-"])
        return f"{letters}{gap}{digits}{gap}{end}"

    cells = [pan(spaced=n % 2 == 0) for n in range(ROWS)]
    made = inspect(tmp_path, capfd, {"loan_id": loan_ids(), header: cells})
    meta = made.columns[header]
    assert (meta["pii_class"], meta["pii_cleared"], meta["needs_review"]) == ("pan", False, True)
    assert meta["pii_stats"]["cells_shape"] == ROWS // 2
    assert meta["pii_stats"]["cells_damaged_shape"] == ROWS // 2


# --- S7: an ID format check runs where detection found the class ---


def test_s7_an_id_format_check_runs_on_a_column_detection_tagged(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    rng = random.Random(81)
    pans = [
        "".join(rng.choice("ABCDEFGH") for _ in range(3))
        + "P"
        + rng.choice("KLMN")
        + f"{rng.randint(1000, 9999)}"
        + rng.choice("ABCD")
        for _ in range(ROWS)
    ]
    pans[4] = "ABCDK1234L"  # the fourth letter is not a holder type
    mobiles = [
        str(rng.choice([6, 7, 8, 9])) + f"{rng.randint(0, 10**9 - 1):09d}" for _ in range(ROWS)
    ]
    mobiles[2] = mobiles[7]  # one number under two customers
    columns = {
        "loan_id": loan_ids(),
        "customer_id": [f"C{n:06d}" for n in range(ROWS)],
        "col_3": pans,
        "col_4": mobiles,
    }
    made = inspect(tmp_path, capfd, columns)
    assert made.columns["col_3"]["pii_class"] == "pan"
    assert made.columns["col_4"]["pii_class"] == "mobile"
    pan = made.finding("VAL-020")
    assert (pan["status"], pan["column"], pan["role_basis"]) == ("ok", "col_3", "detected")
    assert (pan["count"], pan["denominator"], pan["sample_rows"]) == (1, ROWS, [6])
    assert pan["role"] is None
    mobile = made.finding("VAL-022")
    assert (mobile["status"], mobile["column"], mobile["role_basis"]) == ("ok", "col_4", "detected")
    shared = made.finding("UNQ-003")
    assert (shared["status"], shared["columns"], shared["count"]) == (
        "ok",
        ["col_4", "customer_id"],
        2,
    )
    assert shared["role_basis"] == "detected"
    coverage = json.loads(made.texts["findings.json"])["coverage"]["columns"]
    covered = {item["column"]: item["role_bound_checks"] for item in coverage}
    assert covered["col_3"] >= 1 and covered["col_4"] >= 2


ID_CHECKS = ("VAL-020", "VAL-021", "VAL-022", "VAL-023", "VAL-024", "VAL-025", "VAL-026", "UNQ-003")


@pytest.mark.slow
def test_s7_the_workbook_equals_the_manifest_for_all_eight_with_the_engines_own_roles(
    demo_dir: Path, tmp_path: Path
) -> None:
    """No reviewed roles. On the workbook the PAN header gives a medium-band role, so
    VAL-020 did not run. Detection tags the column, and the check follows it."""
    from checks_helpers import manifest_inputs
    from helpers import read_manifest
    from test_checks_manifest import exact_differences

    source = demo_dir / "psb_mis_extract.xlsx"
    manifest = read_manifest(source)
    ctx = ingest_context(tmp_path, source, inputs=manifest_inputs(manifest))
    for step in (IngestStep(), DetectPiiStep(), ProfileStep()):
        step.run(ctx)
    assert ctx.frame is not None
    run = run_checks(
        ctx.frame,
        ctx.columns,
        ctx.config,
        ctx.run_inputs,
        "inspect",
        report=ingest_report(ctx),
        kinds=cell_kinds(ctx),
        all_rows=True,
    )
    ran = {f.entry.id: f for f in run.findings if f.entry.id in ID_CHECKS}
    assert {check_id: f.result.status for check_id, f in ran.items()} == dict.fromkeys(
        ID_CHECKS, "ok"
    )
    assert ran["VAL-020"].role_basis == "detected"
    assert exact_differences((manifest, run, source), ID_CHECKS) == []


def test_gate_vocabulary_comes_from_config() -> None:
    from prepgate_engine.pii.config import load_gate_settings

    gate = load_gate_settings(CONFIG)
    assert "organisation_name" in gate.lookalike_kinds and "name_in_text" in gate.not_gated_items
    assert CONFIG.files[GATE_FILE].version
