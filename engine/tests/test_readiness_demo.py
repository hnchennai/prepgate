# SPDX-License-Identifier: Apache-2.0
"""Slice 4a, criterion F: readiness of the two demo files with the default config.

Slow: builds the generator's demo set. It prints what it measured, so the numbers can be
read from the test run (`-s`). The asserts hold the facts the spec states, not a tuned
config.
"""

import json
from pathlib import Path

import pytest

from apply_helpers import KEY_HEX
from helpers import REPO_CONFIG, read_manifest
from prepgate_engine import cli
from prepgate_engine.readiness import SCORES_NAME

WS = "ws-ready-demo"


def _summary(document: dict) -> list[str]:
    lines = []
    for item in document["results"]:
        after, before = item["score"]["after"], item["score"]["before"]
        lines.append(
            f"MEASURED {item['use_case']}: {item['verdict']} before {before['score']} "
            f"after {after['score']} reasons {item['verdict_reasons']}"
        )
        for found in item["gates"]:
            lines.append(
                f"MEASURED   gate {found['id']} met={found['met']} measured={found['measured']} "
                f"threshold={found['threshold']} reason={found['reason']}"
            )
        top = [(lost["check_id"], lost["points"]) for lost in after["lost_points"][:3]]
        lines.append(f"MEASURED   top losses after {top}")
        lines.append(f"MEASURED   warnings {[w['id'] for w in item['warnings']]}")
    return lines


def _run(source: Path, out: Path) -> dict:
    facts = read_manifest(source)["file"]
    base = ["--input", str(source), "--out", str(out), "--config", str(REPO_CONFIG)]
    flags = ["--as-of", facts["as_of_date"]]
    if facts["sheet"]:
        flags += ["--sheet", facts["sheet"]]
    flags += ["--outcome", facts["outcome"]["column"]]
    flags += ["--outcome-meaning", facts["outcome"]["meaning"]]
    assert cli.main(["run", *base, "--phase", "inspect", "--workspace", WS, *flags]) == 0
    assert cli.main(["run", *base, "--phase", "apply", "--workspace", WS]) == 0
    return json.loads((out / SCORES_NAME).read_text(encoding="utf-8"))


@pytest.mark.slow
def test_f_demo_tape_and_workbook_readiness_with_the_default_config(
    demo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PREPGATE_WORKSPACE_KEY_" + WS.upper().replace("-", "_"), KEY_HEX)
    tape = _run(demo_dir / "nbfc_retail_100k.csv", tmp_path / "tape")
    book = _run(demo_dir / "psb_mis_extract.xlsx", tmp_path / "book")
    print(
        "\n".join(
            ["MEASURED demo tape", *_summary(tape), "MEASURED demo workbook", *_summary(book)]
        )
    )

    # The tape: the residual scan redacts loan numbers that pass the Aadhaar checksum by
    # chance (spec D33). Those cells count against the unique key in the export.
    columns = json.loads((tmp_path / "tape" / "columns.json").read_text())
    credit = next(item for item in tape["results"] if item["use_case"] == "credit_model")
    key = next(found for found in credit["gates"] if found["id"] == "unique_loan_key")
    (column,) = key["columns"]
    assert (
        key["detail"]["keys_lost_in_export"]
        == columns[column["column"]]["mask_stats"]["cells_redacted"]
    )

    # The workbook: spec scenario 3. Excel damage costs the credit model points, with a
    # link to EXD-001.
    credit = next(item for item in book["results"] if item["use_case"] == "credit_model")
    lost = {item["check_id"]: item["points"] for item in credit["score"]["after"]["lost_points"]}
    assert lost.get("EXD-001", 0) > 0


CORE_ROLES = {
    "loan_account_no": "loan_id",
    "product_code": "product",
    "disbursal_date": "disbursal_date",
    "sanctioned_amount": "sanctioned_amount",
    "roi": "interest_rate",
    "tenure_months": "tenure",
}


@pytest.mark.slow
def test_m1_the_demo_tape_passes_every_credit_gate_after_review(
    demo_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec D36. A person keeps `loan_account_no` with a reason, so the residual scan's
    Aadhaar look-alikes stay, and confirms the core-field roles. Every credit gate is
    then met."""
    monkeypatch.setenv("PREPGATE_WORKSPACE_KEY_" + WS.upper().replace("-", "_"), KEY_HEX)
    source, out = demo_dir / "nbfc_retail_100k.csv", tmp_path / "tape"
    facts = read_manifest(source)["file"]
    base = ["--input", str(source), "--out", str(out), "--config", str(REPO_CONFIG)]
    flags = ["--as-of", facts["as_of_date"], "--outcome", facts["outcome"]["column"]]
    flags += ["--outcome-meaning", facts["outcome"]["meaning"]]
    assert cli.main(["run", *base, "--phase", "inspect", "--workspace", WS, *flags]) == 0
    columns = json.loads((out / "columns.json").read_text(encoding="utf-8"))
    for name, role in CORE_ROLES.items():
        columns[name]["role"] = role
    columns["loan_account_no"].update(
        masking_action="keep", keep_reason="Loan account number, it names no person"
    )
    reviewed = tmp_path / "reviewed.json"
    reviewed.write_text(json.dumps(columns), encoding="utf-8")
    args = ["run", *base, "--phase", "apply", "--workspace", WS, "--columns", str(reviewed)]
    assert cli.main(args) == 0
    document = json.loads((out / SCORES_NAME).read_text(encoding="utf-8"))
    print("\n".join(["MEASURED demo tape after review", *_summary(document)]))
    credit = next(item for item in document["results"] if item["use_case"] == "credit_model")
    assert [found["id"] for found in credit["gates"] if not found["met"]] == []
    # Fix round 2: the mask step counts the kept hits by class, and they are all the
    # chance checksum look-alikes of a loan number.
    kept = json.loads((out / "columns.json").read_text())["loan_account_no"]["mask_stats"]
    by_class = {k: v for k, v in kept.items() if k.startswith("residual_cells_")}
    print(f"MEASURED loan_account_no kept hits by class: {by_class}")
    assert set(by_class) <= {"residual_cells_aadhaar", "residual_cells_mobile"} and by_class
    assert {found["role_basis"] for found in credit["gates"] if found["id"] == "core_fields"} == {
        "confirmed"
    }
    assert credit["verdict"] in ("ready", "ready_with_fixes")

    # Slice 5a, decision 6: the pack of this reviewed run draws in under 30 seconds and
    # stays a reasonable size. Timed from lineage: the head it was drawn at, then its event.
    from datetime import datetime

    from pack_helpers import PACK, pages

    events = [json.loads(line) for line in (out / "lineage.jsonl").read_text().splitlines()]
    (written,) = [e for e in events if e["step"] == "pack"]
    took = datetime.fromisoformat(written["timestamp"]) - datetime.fromisoformat(
        events[written["seq"] - 1]["timestamp"]
    )
    data = (out / PACK).read_bytes()
    print(
        f"MEASURED demo pack: {written['parameters']['pages']} pages, {len(data)} bytes, "
        f"{took.total_seconds():.1f} s"
    )
    assert took.total_seconds() < 30
    assert len(data) < 2_000_000 and written["parameters"]["pages"] == len(pages(data)) < 80
