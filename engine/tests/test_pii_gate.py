# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-1: the recall and precision gate. Spec AC 6, design section 8, tests 16 to 20.

Criterion A: the gate passes on the generator's whole `ci` set and on the demo tape,
with the thresholds of `config/pii/gate.yaml`. Criterion B: with one recogniser switched
off it fails. The test reads the manifests. The engine's `run` never does.
"""

import hashlib
import json
import random
from pathlib import Path

import pytest

from helpers import REPO_CONFIG, config_with
from prepgate_engine import cli
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.pii.config import GATE_FILE, RECOGNISERS_FILE
from prepgate_engine.pii.gate import REPORT_NAME, report_bytes, run_gate

CONFIG = load_config(REPO_CONFIG)
ROWS = 200


def inspect(source: Path, out: Path, config: Path = REPO_CONFIG, *extra: str) -> None:
    arguments = [
        "run",
        *("--input", str(source), "--out", str(out), "--config", str(config)),
        *("--phase", "inspect", "--workspace", "ws-gate", "--as-of", "2026-10-31"),
        *extra,
    ]
    assert cli.main(arguments) == 0


def rows_of(report: dict) -> dict[tuple[str, str], dict]:
    return {(row["class"], row["level"]): row for row in report["rows"]}


def why(report: dict, key: str) -> dict[tuple[str, str, str], int]:
    return {(i["class"], i["level"], i["reason"]): i["count"] for i in report[key]}


# --- a hand-built file and manifest: every count below can be read off the fixture ---


def hand_built(folder: Path) -> tuple[Path, Path]:
    rng = random.Random(5)
    first = ["Asha", "Ravi", "Meena", "Imran", "Divya", "Vijay", "Anita", "Kiran", "Latha", "Manoj"]
    last = ["Rao", "Iyer", "Khan", "Nair", "Patel", "Singh", "Das", "Menon", "Reddy", "Bose", "Roy"]
    firms = ["Traders", "Motors", "Textiles", "Foods", "Agencies", "Stores", "Mills", "Exports"]
    remarks = ["customer asked for a call back", "promise to pay next week", "not reachable today"]
    spans: list[dict] = []
    lines = ["loan_id,pan_no,customer_name,nominee,loan_account_no,col_6,remarks"]
    for n in range(ROWS):
        pan = f"ABCP{rng.choice('KLMN')}{rng.randint(1000, 9999)}{rng.choice('ABCD')}"
        name = f"{rng.choice(first)} {rng.choice(last)}"
        firm = f"{rng.choice(last)} {rng.choice(first)} {rng.choice(firms)}"
        account = str(rng.randint(2, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(11))
        text = rng.choice(remarks)
        source_row = n + 2
        if n < 10:  # a planted mobile, found
            text = "call 9876543210 today"
            spans.append({"col": 7, "row": source_row, "class": "mobile", "gated": True,
                          "start": 5, "end": 15})  # fmt: skip
        elif n < 14:  # the manifest says the span is wider than what the scanner takes
            text = "pan ABCPK1234L-2 noted"
            spans.append({"col": 7, "row": source_row, "class": "pan", "gated": True,
                          "start": 4, "end": 16})  # fmt: skip
        elif n < 17:  # a planted email in a form no pattern takes
            text = "mail asha at example dot com"
            spans.append({"col": 7, "row": source_row, "class": "email", "gated": True,
                          "start": 5, "end": 28})  # fmt: skip
        elif n < 22:  # a reference number nothing can tell from a mobile
            text = "ref 7000012345 raised"
            spans.append({"col": 7, "row": source_row, "kind": "lookalike", "start": 4, "end": 14,
                          "lookalike_kind": "reference_10_digits_starting_6_to_9"})  # fmt: skip
        elif n < 24:  # a mobile the manifest does not list
            text = "also 9123456780 given"
        elif n < 30:  # a name inside the text: planted, never gated
            text = "met Asha Rao at home"
            spans.append({"col": 7, "row": source_row, "class": "name_in_text", "gated": False,
                          "start": 4, "end": 12})  # fmt: skip
        flag = rng.choice(["Y", "N"])
        lines.append(f"L{n:05d},{pan},{name},{flag},{account},{firm},{text}")
    data = ("\n".join(lines) + "\n").encode("utf-8")
    folder.mkdir(parents=True)
    source = folder / "hand.csv"
    source.write_bytes(data)
    (folder / "hand.spans.jsonl").write_text("".join(json.dumps(s) + "\n" for s in spans))

    def column(position: int, truth: dict) -> dict:
        return {"position": position, "truth": truth, "cells": {"non_null": ROWS}}

    manifest = {
        "file": {
            "name": "hand.csv",
            "sha256": hashlib.sha256(data).hexdigest(),
            "as_of_date": "2026-10-31",
            "sheet": None,
            "data_start_row": 2,
        },
        "side_files": [{"name": "hand.spans.jsonl"}],
        "columns": [
            column(1, {"kind": "clean"}),
            column(2, {"kind": "pii", "class": "pan"}),
            column(3, {"kind": "pii", "class": "name"}),
            column(4, {"kind": "pii", "class": "name"}),
            column(5, {"kind": "lookalike", "lookalike_kind": "loan_number_12_digits_random"}),
            column(6, {"kind": "lookalike", "lookalike_kind": "organisation_name"}),
            column(7, {"kind": "free_text"}),
        ],
    }
    manifest_path = folder / "hand.manifest.json"
    manifest_path.write_text(json.dumps(manifest))
    return source, manifest_path


def test_gate_counts_match_a_hand_built_manifest(tmp_path: Path) -> None:
    source, manifest = hand_built(tmp_path / "in")
    inspect(source, tmp_path / "out")
    report = run_gate([(tmp_path / "out", manifest)], CONFIG)
    rows = rows_of(report)

    pan = rows[("pan", "columns")]
    assert (pan["planted"], pan["found"], pan["missed"], pan["false_alarms"]) == (1, 1, 0, 0)
    cells = rows[("pan", "structured_cells")]
    assert (cells["planted"], cells["found"], cells["recall"]) == (ROWS, ROWS, 1.0)

    # One name column is found. The other holds flags, so it is not tagged: a miss.
    # A column of firm names under a meaningless header is tagged as names: a false alarm.
    name = rows[("name", "columns")]
    assert (name["planted"], name["found"], name["missed"], name["false_alarms"]) == (2, 1, 1, 1)
    assert (name["recall"], name["precision"]) == (0.5, 0.5)
    assert name["gated_recall"] and name["gated_precision"] and not name["passed"]

    mobile = rows[("mobile", "text_spans")]
    assert (mobile["planted"], mobile["found"], mobile["false_alarms"]) == (10, 10, 7)
    assert mobile["precision"] == round(10 / 17, 6) and mobile["gated_precision"] is False
    pooled = rows[("mobile", "cells_and_spans")]
    assert pooled["precision"] == round(10 / 17, 6) and not pooled["passed"]
    assert rows[("pan", "text_spans")]["missed"] == 4
    assert rows[("email", "text_spans")]["missed"] == 3

    assert why(report, "missed_why") == {
        ("name", "columns", "column_not_tagged"): 1,
        ("pan", "text_spans", "partial_cover"): 4,
        ("email", "text_spans", "format_not_supported"): 3,
    }
    assert why(report, "false_alarm_why") == {
        ("name", "columns", "lookalike:organisation_name"): 1,
        ("mobile", "text_spans", "lookalike:reference_10_digits_starting_6_to_9"): 5,
        ("mobile", "text_spans", "unlabelled"): 2,
    }
    assert report["not_gated"] == [{"item": "name_in_text", "outcome": "not_masked", "count": 6}]
    assert report["lookalikes"] == {"columns": 2, "spans": 5}
    assert report["passed"] is False
    assert set(report["failures"]) == {
        "below_threshold:name:columns",
        "below_threshold:pan:text_spans",
        "below_threshold:email:text_spans",
        "below_threshold:mobile:cells_and_spans",
    }
    assert report["clearing"]["of_those_cleared"] == 0
    assert report["evidence_checked"] is False


def test_gate_report_holds_counts_and_code_words_only(tmp_path: Path) -> None:
    source, manifest = hand_built(tmp_path / "in")
    inspect(source, tmp_path / "out")
    text = report_bytes(run_gate([(tmp_path / "out", manifest)], CONFIG)).decode("utf-8")
    cells = {
        cell.lower() for line in source.read_text().splitlines()[1:] for cell in line.split(",")
    }
    assert len(cells) > 500
    assert not [cell for cell in cells if len(cell) >= 6 and cell in text.lower()]
    assert "9876543210" not in text and "abcpk1234l" not in text.lower()


def test_gate_cli_writes_the_report_and_exits_by_the_result(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source, manifest = hand_built(tmp_path / "in")
    inspect(source, tmp_path / "out")
    capfd.readouterr()
    arguments = ["gate", "--bundle", str(tmp_path / "out"), "--manifest", str(manifest)]
    assert cli.main([*arguments, "--config", str(REPO_CONFIG)]) == 1
    said = json.loads(capfd.readouterr().out)
    assert said["status"] == "failed" and said["report"] == REPORT_NAME
    written = json.loads((tmp_path / "out" / REPORT_NAME).read_text())
    assert written["passed"] is False and written["failures"] == said["failures"]
    # Relaxed thresholds, from config alone, turn the same counts into a pass.
    relaxed = config_with(
        tmp_path,
        {
            GATE_FILE: [
                ("pattern_text_spans_min: 0.99", "pattern_text_spans_min: 0.0"),
                ("name_address_columns_min: 0.95", "name_address_columns_min: 0.5"),
                ("columns_min: 0.95", "columns_min: 0.5"),
                ("pattern_cells_and_spans_min: 0.95", "pattern_cells_and_spans_min: 0.5"),
            ]
        },
    )
    report = tmp_path / "relaxed.json"
    assert cli.main([*arguments, "--config", str(relaxed), "--report", str(report)]) == 0
    assert json.loads(capfd.readouterr().out)["status"] == "passed"
    assert json.loads(report.read_text())["passed"] is True


def test_gate_thresholds_come_from_config(tmp_path: Path) -> None:
    source, manifest = hand_built(tmp_path / "in")
    inspect(source, tmp_path / "out")
    strict = load_config(
        config_with(
            tmp_path,
            {
                GATE_FILE: [
                    ("pattern_structured_cells_min: 0.99", "pattern_structured_cells_min: 1.0")
                ]
            },
        )
    )
    assert (
        rows_of(run_gate([(tmp_path / "out", manifest)], strict))[("pan", "structured_cells")][
            "threshold_recall"
        ]
        == 1.0
    )
    assert (
        rows_of(run_gate([(tmp_path / "out", manifest)], CONFIG))[("pan", "structured_cells")][
            "threshold_recall"
        ]
        == 0.99
    )


def test_gate_refuses_a_bundle_of_another_file_or_another_config(tmp_path: Path) -> None:
    source, manifest = hand_built(tmp_path / "in")
    inspect(source, tmp_path / "out")
    other = json.loads(manifest.read_text())
    other["file"]["sha256"] = "0" * 64
    wrong = tmp_path / "in" / "wrong.manifest.json"
    wrong.write_text(json.dumps(other))
    with pytest.raises(EngineError) as caught:
        run_gate([(tmp_path / "out", wrong)], CONFIG)
    assert caught.value.code is ErrorCode.GATE_BUNDLE_MISMATCH
    edited = load_config(
        config_with(
            tmp_path,
            {
                RECOGNISERS_FILE: [
                    ("lookalike_min_shape_cells: 30", "lookalike_min_shape_cells: 31")
                ]
            },
        )
    )
    with pytest.raises(EngineError) as caught:
        run_gate([(tmp_path / "out", manifest)], edited)
    assert caught.value.code is ErrorCode.GATE_BUNDLE_MISMATCH
    with pytest.raises(EngineError) as caught:
        run_gate([(tmp_path / "nowhere", manifest)], CONFIG)
    assert caught.value.code is ErrorCode.GATE_INPUT_INVALID


# --- criterion A: the generator's sets ---


def pairs(folder: Path, bundles: dict[str, Path]) -> list[tuple[Path, Path]]:
    return [
        (bundle, (folder / name).with_suffix(".manifest.json")) for name, bundle in bundles.items()
    ]


def table(report: dict) -> str:
    lines = []
    for row in report["rows"]:
        lines.append(
            f"MEASURED gate {row['class']:<12} {row['level']:<16} planted {row['planted']:>7} "
            f"found {row['found']:>7} missed {row['missed']:>4} "
            f"false alarms {row['false_alarms']:>5} "
            f"recall {row['recall']} precision {row['precision']}"
        )
    for key in ("missed_why", "false_alarm_why", "not_gated", "undecidable", "clearing"):
        lines.append(f"MEASURED gate {key}: {json.dumps(report[key], sort_keys=True)}")
    return "\n".join(lines)


def test_gate_passes_on_the_fixture_set(ci_dir: Path, ci_bundles: dict[str, Path]) -> None:
    """Criterion A on the whole `ci` set, with the evidence minimums."""
    report = run_gate(pairs(ci_dir, ci_bundles), CONFIG, require_evidence=True)
    print(table(report))
    assert report["failures"] == [] and report["passed"] is True
    rows = rows_of(report)
    assert rows[("name", "columns")]["planted"] >= 40
    assert rows[("address", "columns")]["planted"] >= 40
    for class_id in ("pan", "aadhaar", "mobile", "email", "ifsc", "bank_account"):
        assert rows[(class_id, "columns")]["planted"] >= 20
        assert rows[(class_id, "structured_cells")]["recall"] >= 0.99
    for class_id in ("pan", "aadhaar", "mobile", "email", "ifsc"):
        assert rows[(class_id, "text_spans")]["planted"] >= 200
        assert rows[(class_id, "text_spans")]["recall"] >= 0.99
        assert rows[(class_id, "cells_and_spans")]["precision"] >= 0.95
    assert report["lookalikes"]["columns"] >= 20 and report["lookalikes"]["spans"] >= 200
    # The precision numbers mean something: look-alikes were there to be taken, and some were.
    assert sum(item["count"] for item in report["false_alarm_why"]) > 50
    assert len(report["undecidable"]) == 2
    assert report["clearing"]["of_those_cleared"] == 0


def test_gate_fails_when_too_little_is_planted(ci_dir: Path, ci_bundles: dict[str, Path]) -> None:
    """Zero found of zero planted is not a pass. One corpus tape is not a fixture set."""
    one = {"corpus_01.csv": ci_bundles["corpus_01.csv"]}
    alone = run_gate(pairs(ci_dir, one), CONFIG, require_evidence=True)
    assert alone["passed"] is False
    assert "too_few_planted_columns:name" in alone["failures"]
    assert "too_few_planted_spans:mobile" in alone["failures"]
    assert not [f for f in alone["failures"] if f.startswith("below_threshold")]
    assert run_gate(pairs(ci_dir, one), CONFIG)["passed"] is True


CONTROLS = {
    # The mobile pattern is taken out of the text scan: no mobile inside a remark is found.
    "mobile_out_of_the_text_scan": (
        "  classes: [email, pan, aadhaar, mobile, ifsc, bank_account]",
        "  classes: [email, pan, aadhaar, ifsc, bank_account]",
        "below_threshold:mobile:text_spans",
    ),
    # The PAN recogniser loses its header hints and its value rule can never be met.
    "pan_columns_never_tagged": (
        "    header_hints: [pan, pan card, pancard, permanent account number]",
        "    header_hints: [zzz]\n    switched_off: 1",
        "below_threshold:pan:structured_cells",
    ),
    # Names are never tagged from a header.
    "name_hints_removed": (
        "    header_hints: [name, customer, client, beneficiary, payee, borrower,",
        "    header_hints: [zzz, customerzz, clientzz, beneficiaryzz, payeezz, borrowerzz,",
        "below_threshold:name:columns",
    ),
}


@pytest.mark.parametrize("case", sorted(CONTROLS))
def test_gate_goes_red_when_a_recogniser_is_off(ci_dir: Path, tmp_path: Path, case: str) -> None:
    """Criterion B. A gate that has never failed proves nothing."""
    old, new, failure = CONTROLS[case]
    edits = [(old, new)]
    if case == "pan_columns_never_tagged":
        edits.append(("tag_without_header_hint: 0.90", "tag_without_header_hint: 1.01"))
    config_dir = config_with(tmp_path, {RECOGNISERS_FILE: edits})
    made: list[tuple[Path, Path]] = []
    for number in (1, 2, 3):
        source = ci_dir / f"corpus_{number:02d}.csv"
        inspect(source, tmp_path / f"out{number}", config_dir)
        made.append((tmp_path / f"out{number}", source.with_suffix(".manifest.json")))
    report = run_gate(made, load_config(config_dir))
    assert report["passed"] is False and failure in report["failures"]
    if case == "pan_columns_never_tagged":
        # Fix round 1, S5: no PAN column found is a failure of its own.
        assert "below_threshold:pan:columns" in report["failures"]
    # The same three tapes pass with the recogniser on.
    assert run_gate(made_with_repo_config(ci_dir, tmp_path), CONFIG)["passed"] is True


def made_with_repo_config(ci_dir: Path, tmp_path: Path) -> list[tuple[Path, Path]]:
    made: list[tuple[Path, Path]] = []
    for number in (1, 2, 3):
        source = ci_dir / f"corpus_{number:02d}.csv"
        inspect(source, tmp_path / f"repo{number}")
        made.append((tmp_path / f"repo{number}", source.with_suffix(".manifest.json")))
    return made


@pytest.mark.slow
def test_gate_passes_on_the_demo_set(demo_dir: Path, demo_bundles: dict[str, Path]) -> None:
    """Criterion A on the demo tape and the demo workbook, each on its own."""
    for name, bundle in demo_bundles.items():
        report = run_gate(pairs(demo_dir, {name: bundle}), CONFIG)
        print(f"MEASURED gate file {name}")
        print(table(report))
        assert report["failures"] == [] and report["passed"] is True, name
        assert report["clearing"]["of_those_cleared"] == 0
    retail = rows_of(
        run_gate(pairs(demo_dir, {k: v for k, v in demo_bundles.items() if "nbfc" in k}), CONFIG)
    )
    assert retail[("mobile", "text_spans")]["planted"] == 312
    assert retail[("mobile", "text_spans")]["found"] == 312


def test_gate_report_is_byte_identical_on_two_runs(
    ci_dir: Path, ci_bundles: dict[str, Path]
) -> None:
    some = {
        name: ci_bundles[name] for name in ("corpus_04.csv", "defects_2k.csv", "messy_layout.xlsx")
    }
    first = report_bytes(run_gate(pairs(ci_dir, some), CONFIG))
    again = report_bytes(run_gate(list(reversed(pairs(ci_dir, some))), CONFIG))
    assert first == again
    assert b"run_id" not in first and b'"ts"' not in first
