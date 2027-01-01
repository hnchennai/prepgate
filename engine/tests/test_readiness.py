# SPDX-License-Identifier: Apache-2.0
"""Slice 4a: readiness. Gates, the score before and after, cannot-tell lists, config.

Synthetic data only. The bundle of most tests is one real Inspect and Apply of the
generator's `defects_2k.csv`. Unit tests change copies of its files: the scorer reads
files, never the frame.
"""

import copy
import hashlib
import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from apply_helpers import KEY_HEX, source_args
from helpers import REPO_CONFIG, config_with
from prepgate_engine import cli
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.readiness import (
    SCORES_NAME,
    ScoreInputs,
    read_inputs,
    score_readiness,
    scores_bytes,
)
from prepgate_engine.readiness.score import decide_verdict, display_score
from prepgate_engine.settings import load_check_catalogue
from test_banned_words import find_banned

WS = "ws-ready"
TAPE = "defects_2k.csv"
DIRECT_ID_CLASSES = {"pan", "aadhaar", "mobile", "email", "bank_account", "name", "address"}


def _run(arguments: list[str]) -> int:
    return cli.main(arguments)


def _inspect_apply(source: Path, out: Path, *, outcome: bool = True, columns: Path | None = None):
    flags = source_args(source)
    if not outcome:
        at = flags.index("--outcome")
        del flags[at : at + 4]
    base = ["--input", str(source), "--out", str(out), "--config", str(REPO_CONFIG)]
    assert _run(["run", *base, "--phase", "inspect", "--workspace", WS, *flags]) == 0
    extra = ["--columns", str(columns)] if columns else []
    assert _run(["run", *base, "--phase", "apply", "--workspace", WS, *extra]) == 0


@pytest.fixture(scope="module")
def keyed() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PREPGATE_WORKSPACE_KEY_" + WS.upper().replace("-", "_"), KEY_HEX)
        yield


@pytest.fixture(scope="module")
def bundle(ci_dir: Path, tmp_path_factory: pytest.TempPathFactory, keyed: None) -> Path:
    out = tmp_path_factory.mktemp("ready") / "out"
    _inspect_apply(ci_dir / TAPE, out)
    return out


@pytest.fixture(scope="module")
def no_outcome_bundle(ci_dir: Path, tmp_path_factory: pytest.TempPathFactory, keyed: None) -> Path:
    out = tmp_path_factory.mktemp("ready-no-outcome") / "out"
    _inspect_apply(ci_dir / TAPE, out, outcome=False)
    return out


def scores(folder: Path) -> dict:
    return json.loads((folder / SCORES_NAME).read_text(encoding="utf-8"))


def result_of(document: dict, use_case: str) -> dict:
    found = [item for item in document["results"] if item["use_case"] == use_case]
    assert len(found) == 1
    return found[0]


def gate(result: dict, gate_id: str) -> dict:
    found = [item for item in result["gates"] if item["id"] == gate_id]
    assert len(found) == 1, gate_id
    return found[0]


def inputs_of(folder: Path) -> ScoreInputs:
    return read_inputs(lambda name: (folder / name).read_bytes())


def perfect(inputs: ScoreInputs) -> ScoreInputs:
    """The same bundle with every finding that ran passing, and nothing lost in the export.
    The score after is then 100."""
    after = copy.deepcopy(dict(inputs.findings_after))
    before = copy.deepcopy(dict(inputs.findings_before))
    for document in (after, before):
        for item in document["findings"]:
            if item["status"] == "ok" and item["denominator"]:
                item["count"], item["pass_share"] = 0, 1.0
                if item["check_id"] == "VAL-030":
                    item["detail"] = {"distinct_classes": 2}
    columns = copy.deepcopy(dict(inputs.columns))
    for meta in columns.values():
        meta["mask_stats"] = {
            k: v
            for k, v in meta["mask_stats"].items()
            if k not in ("cells_redacted", "residual_pattern_cells")
        }
        if meta["masked_as"] == "cells_redacted":
            meta["masked_as"] = "none"
        meta["leakage_suspect"] = False
    return ScoreInputs(
        findings_before=before,
        findings_after=after,
        columns=columns,
        run_inputs=inputs.run_inputs,
        mask_operations=inputs.mask_operations,
        input_hashes=inputs.input_hashes,
    )


def with_columns(inputs: ScoreInputs, columns: dict) -> ScoreInputs:
    return ScoreInputs(**{**vars(inputs), "columns": columns})


def with_after(inputs: ScoreInputs, after: dict) -> ScoreInputs:
    return ScoreInputs(**{**vars(inputs), "findings_after": after})


def first_column_of_class(columns: dict, classes: set[str]) -> str:
    named = sorted((m["position"], n) for n, m in columns.items() if m["pii_class"] in classes)
    return named[0][1]


# --- the step and the command line ---


def test_apply_writes_scores_json_for_every_use_case_when_none_was_chosen(bundle: Path) -> None:
    document = scores(bundle)
    assert document["use_cases"] == {
        "chosen": [],
        "scored": ["credit_model", "rag_llm", "collections_bot"],
        "basis": "none_chosen_all_scored",
    }
    assert [item["use_case"] for item in document["results"]] == document["use_cases"]["scored"]
    for item in document["results"]:
        assert item["verdict"] in ("ready", "ready_with_fixes", "not_ready")
        assert item["verdict_label"] in ("Ready", "Ready with fixes", "Not ready")
        assert set(item["score"]) >= {"before", "after", "ready_min_score"}
    events = [json.loads(line) for line in (bundle / "lineage.jsonl").read_text().splitlines()]
    done = [e for e in events if e["operation"] == "phase_completed"][-1]
    # Score comes right after export. Slice 5a adds steps after score (raw_file, pack).
    steps = done["parameters"]["steps"]
    assert steps.index("score") == steps.index("export") + 1
    written = [e for e in events if e["step"] == "score" and e["operation"] == "scores_written"]
    assert len(written) == 1 and written[0]["parameters"]["use_cases"] == 3
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert SCORES_NAME in manifest["files"]


def test_scores_json_holds_no_banned_word_and_no_run_id_or_clock(bundle: Path) -> None:
    text = (bundle / SCORES_NAME).read_text(encoding="utf-8")
    assert find_banned(text) == []
    run_id = json.loads((bundle / "lineage.jsonl").read_text().splitlines()[0])["run_id"]
    assert run_id not in text
    assert "timestamp" not in text and "2026-12" not in text


def test_d_two_applies_give_the_same_bytes_and_the_command_gives_them_too(
    ci_dir: Path, bundle: Path, tmp_path: Path, keyed: None
) -> None:
    """Spec AC 18. A second Inspect and Apply of the same file and config, in a fresh
    folder, writes the same scores.json. `score --bundle` writes it again from the bundle's
    files alone, byte for byte."""
    again = tmp_path / "again"
    _inspect_apply(ci_dir / TAPE, again)
    assert (again / SCORES_NAME).read_bytes() == (bundle / SCORES_NAME).read_bytes()
    target = tmp_path / "rescored.json"
    code = _run(
        ["score", "--bundle", str(bundle), "--config", str(REPO_CONFIG), "--out", str(target)]
    )
    assert code == 0
    assert target.read_bytes() == (bundle / SCORES_NAME).read_bytes()


def test_the_command_refuses_a_bundle_whose_findings_were_changed(
    bundle: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    copied = Path(shutil.copytree(bundle, tmp_path / "copied"))
    path = copied / "findings_after.json"
    path.write_text(path.read_text().replace('"count": 0', '"count": 1', 1))
    code = _run(
        [
            "score",
            "--bundle",
            str(copied),
            "--config",
            str(REPO_CONFIG),
            "--out",
            str(tmp_path / "s.json"),
        ]
    )
    assert code == 1
    assert "SCORE_BUNDLE_INVALID" in capfd.readouterr().err
    assert not (tmp_path / "s.json").exists()


def test_the_command_does_not_write_into_the_bundle(bundle: Path) -> None:
    before = (bundle / SCORES_NAME).read_bytes()
    code = _run(
        [
            "score",
            "--bundle",
            str(bundle),
            "--config",
            str(REPO_CONFIG),
            "--out",
            str(bundle / "x.json"),
        ]
    )
    assert code == 1
    assert not (bundle / "x.json").exists()
    assert (bundle / SCORES_NAME).read_bytes() == before


# --- A: a failed gate gives Not ready at any score (spec AC 15) ---


@pytest.fixture
def config():
    return load_config(REPO_CONFIG)


def test_a_failed_gate_gives_not_ready_whatever_the_score(bundle: Path, config) -> None:
    base = perfect(inputs_of(bundle))
    clean = result_of(score_readiness(base, config), "credit_model")
    assert clean["score"]["after"]["score"] == 100.0
    assert [g["id"] for g in clean["gates"] if not g["met"]] == []
    assert clean["verdict"] != "not_ready"

    columns = copy.deepcopy(dict(base.columns))
    kept = first_column_of_class(columns, DIRECT_ID_CLASSES)
    columns[kept].update(
        masking_action="keep", keep_reason="Kept for the audit trail", masked_as="none"
    )
    result = result_of(score_readiness(with_columns(base, columns), config), "credit_model")
    assert result["score"]["after"]["score"] == 100.0, "the score does not see the gate"
    assert result["verdict"] == "not_ready" and result["verdict_label"] == "Not ready"
    failed = [g for g in result["gates"] if not g["met"]]
    assert [g["id"] for g in failed] == ["no_unmasked_direct_identifiers"]
    assert result["gates"][0]["id"] == "no_unmasked_direct_identifiers", "failed gates first"
    assert result["first_failed_gate"] == "no_unmasked_direct_identifiers"
    listed = failed[0]["columns"]
    assert listed == [
        {
            "column": kept,
            "position": columns[kept]["position"],
            "reason": "kept",
            "keep_reason_given": True,
        }
    ]
    text = scores_bytes(score_readiness(with_columns(base, columns), config)).decode()
    assert "Kept for the audit trail" not in text, "the reason's text is never written"
    assert failed[0]["detail"]["rests_on"] == "detection"
    assert failed[0]["detail"]["masking_limits_apply"] is True


def test_a_on_a_real_tape_a_score_above_85_with_one_failed_gate_is_not_ready(bundle: Path) -> None:
    """defects_2k repeats 48 loan ids in 1,995 rows (2.4%), so the unique key gate fails.
    Its score after PrepGate is still above 85. The unit test above has one gate alone."""
    result = result_of(scores(bundle), "credit_model")
    assert result["score"]["after"]["score"] > 85
    assert result["verdict"] == "not_ready"
    key = gate(result, "unique_loan_key")
    assert key["met"] is False and key["reason"] == "above_threshold"
    assert key["detail"]["duplicates"] == 48


# --- B: a weight or threshold in config changes the result, no code change (AC 16) ---


def test_b_a_threshold_and_a_weight_in_config_change_the_result_and_the_hash(
    bundle: Path, tmp_path: Path
) -> None:
    base = perfect(inputs_of(bundle))
    plain = load_config(REPO_CONFIG)
    first = result_of(score_readiness(base, plain), "rag_llm")
    edited_dir = config_with(
        tmp_path,
        {
            "readiness/rag_llm.yaml": [
                ("ready_min_score: 85", "ready_min_score: 100"),
            ]
        },
    )
    edited = load_config(edited_dir)
    second = result_of(score_readiness(base, edited), "rag_llm")
    sha = hashlib.sha256((edited_dir / "readiness/rag_llm.yaml").read_bytes()).hexdigest()
    assert second["config"] == {"file": "readiness/rag_llm.yaml", "version": "0.1.0", "sha256": sha}
    assert first["config"]["sha256"] != sha
    assert second["score"]["ready_min_score"] == 100
    if all(g["met"] for g in second["gates"]):
        assert "score_below_threshold" in second["verdict_reasons"]

    real = inputs_of(bundle)
    before = result_of(score_readiness(real, plain), "credit_model")["score"]["after"]["score"]
    heavier = config_with(
        tmp_path / "w",
        {"readiness/credit_model.yaml": [("TIM-001: {weight: 1}", "TIM-001: {weight: 9}")]},
    )
    after = result_of(score_readiness(real, load_config(heavier)), "credit_model")
    assert after["score"]["after"]["score"] != before


def test_b_the_command_reads_the_edited_config_and_prints_its_hash(
    bundle: Path, tmp_path: Path
) -> None:
    edited_dir = config_with(
        tmp_path,
        {"readiness/credit_model.yaml": [("max_share: 0.005", "max_share: 0.5")]},
    )
    target = tmp_path / "s.json"
    code = _run(
        ["score", "--bundle", str(bundle), "--config", str(edited_dir), "--out", str(target)]
    )
    assert code == 0
    result = result_of(json.loads(target.read_text()), "credit_model")
    assert gate(result, "unique_loan_key")["threshold"] == 0.5
    sha = hashlib.sha256((edited_dir / "readiness/credit_model.yaml").read_bytes()).hexdigest()
    assert result["config"]["sha256"] == sha
    assert target.read_bytes() != (bundle / SCORES_NAME).read_bytes()


def test_b_the_command_refuses_a_check_catalogue_other_than_the_findings_one(
    bundle: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    edited_dir = config_with(
        tmp_path, {"checks/checks.yaml": [("sample_rows: 20", "sample_rows: 19")]}
    )
    code = _run(
        [
            "score",
            "--bundle",
            str(bundle),
            "--config",
            str(edited_dir),
            "--out",
            str(tmp_path / "s"),
        ]
    )
    assert code == 1 and "SCORE_CONFIG_MISMATCH" in capfd.readouterr().err


# --- C: the cannot-tell list of each use case (AC 17) ---


def test_c_each_use_case_carries_its_cannot_tell_list_from_config(bundle: Path) -> None:
    import yaml

    document = scores(bundle)
    for item in document["results"]:
        written = yaml.safe_load(
            (REPO_CONFIG / "readiness" / f"{item['use_case']}.yaml").read_text()
        )
        assert item["cannot_tell"] == written["cannot_tell"]
        assert len(item["cannot_tell"]) >= 3
        assert item["dimensions_cannot_tell"] == ["accuracy", "relevance", "reliability"]


# --- E: scenario 5, no outcome column ---


def test_e_no_outcome_column_gives_credit_model_not_ready_with_that_gate_first(
    no_outcome_bundle: Path,
) -> None:
    """defects_2k also repeats loan ids, so two gates fail. Failed gates come before the
    met ones, in the config's order. The unit test below has the outcome gate alone."""
    result = result_of(scores(no_outcome_bundle), "credit_model")
    assert result["verdict"] == "not_ready"
    met = [found["met"] for found in result["gates"]]
    assert met == sorted(met), "every failed gate is named before any met gate"
    failed = {found["id"]: found["reason"] for found in result["gates"] if not found["met"]}
    assert failed["outcome_named"] == "outcome_not_named"
    assert set(failed) == {
        "unique_loan_key",
        "outcome_named",
        "outcome_filled",
        "outcome_both_classes",
        "core_fields",
    }


def test_e_no_outcome_gives_not_ready_even_at_a_score_of_100(bundle: Path, config) -> None:
    base = perfect(inputs_of(bundle))
    after = copy.deepcopy(dict(base.findings_after))
    for item in after["findings"]:
        if item["check_id"] in ("CMP-003", "VAL-030"):
            item.update(
                status="not_run",
                reason="outcome_not_named",
                count=None,
                denominator=None,
                pass_share=None,
                column=None,
                columns=[],
                positions=[],
                role=None,
                roles=[],
                detail={},
            )
    result = result_of(score_readiness(with_after(base, after), config), "credit_model")
    assert result["score"]["after"]["score"] == 100.0
    assert result["verdict"] == "not_ready"
    assert result["first_failed_gate"] == "outcome_named"
    assert result["gates"][0]["id"] == "outcome_named", "named first, before met gates"
    not_scored = {
        item["check_id"]: item["reason"] for item in result["score"]["after"]["not_scored"]
    }
    assert not_scored["CMP-003"] == "outcome_not_named", "decision 6: listed, not scored"


# --- G: collections, scored before masking, marked for the export ---


def test_g_collections_is_scored_before_masking_and_marks_the_export(bundle: Path) -> None:
    result = result_of(scores(bundle), "collections_bot")
    assert result["export_mark"] == "not_for_live_outreach"
    assert result["findings_stage"] == "before_masking"
    columns = json.loads((bundle / "columns.json").read_text())
    mobile = gate(result, "mobile_valid")
    (column,) = mobile["columns"]
    assert columns[column["column"]]["masked_as"] == "token", "tokens in the export"
    after = json.loads((bundle / "findings_after.json").read_text())
    val = next(f for f in after["findings"] if f["check_id"] == "VAL-022")
    rows = after["rows"]["data_rows"] - after["total_rows_left_out"]["count"]
    assert mobile["measured"] == round((val["denominator"] - val["count"]) / rows, 6)
    events = [json.loads(line) for line in (bundle / "lineage.jsonl").read_text().splitlines()]
    marks = [e for e in events if e["operation"] == "export_marked"]
    assert [m["parameters"] for m in marks] == [
        {"mark": "not_for_live_outreach", "use_case": "collections_bot"}
    ]
    for other in ("credit_model", "rag_llm"):
        assert result_of(scores(bundle), other)["export_mark"] is None


# --- I: every lost point and every failed gate links to a check in the catalogue ---


def test_i_every_lost_point_and_failed_gate_links_to_a_catalogue_check(
    bundle: Path, no_outcome_bundle: Path
) -> None:
    ids = {entry.id for entry in load_check_catalogue(load_config(REPO_CONFIG)).entries}
    lost_seen = failed_seen = 0
    for folder in (bundle, no_outcome_bundle):
        for item in scores(folder)["results"]:
            for stage in ("before", "after"):
                for lost in item["score"][stage]["lost_points"]:
                    assert lost["check_id"] in ids
                    assert lost["points"] > 0
                    lost_seen += 1
            for found in item["gates"]:
                # Fix round 1, S1: a gate links checks where it rests on one, and every
                # gate names its evidence. Lost points always link a check (above).
                assert set(found["check_ids"]) <= ids, found["id"]
                assert found["check_ids"] or found["evidence"], found["id"]
                failed_seen += not found["met"]
    assert lost_seen > 10 and failed_seen > 2


def test_i_a_gate_that_links_a_check_the_catalogue_does_not_have_is_refused(
    bundle: Path, tmp_path: Path
) -> None:
    edited = config_with(
        tmp_path, {"readiness/credit_model.yaml": [("check: UNQ-002", "check: UNQ-099")]}
    )
    with pytest.raises(EngineError) as raised:
        score_readiness(inputs_of(bundle), load_config(edited))
    assert raised.value.code is ErrorCode.CONFIG_VALUE_INVALID


def test_the_loss_shares_add_up_and_name_the_checks(bundle: Path) -> None:
    result = result_of(scores(bundle), "credit_model")
    after = result["score"]["after"]
    total = sum(item["points"] for item in after["lost_points"])
    assert abs((100 - after["score"]) - total) < 0.05
    assert abs(sum(item["share_of_loss"] for item in after["lost_points"]) - 1) < 0.01
    points = [item["points"] for item in after["lost_points"]]
    assert points == sorted(points, reverse=True)


# --- decision 6: a check that did not run ---


def test_a_check_that_did_not_run_is_listed_and_its_gate_fails_with_its_reason(
    bundle: Path, config
) -> None:
    base = perfect(inputs_of(bundle))
    after = copy.deepcopy(dict(base.findings_after))
    for item in after["findings"]:
        if item["check_id"] == "UNQ-002":
            item.update(
                status="not_run",
                reason="role_not_mapped",
                count=None,
                denominator=None,
                pass_share=None,
                column=None,
                columns=[],
                positions=[],
                role=None,
                roles=[],
                role_basis=None,
                detail={"missing_roles": ["loan_id"]},
            )
    result = result_of(score_readiness(with_after(base, after), config), "credit_model")
    key = gate(result, "unique_loan_key")
    assert key["met"] is False and key["reason"] == "role_not_mapped"
    assert result["score"]["after"]["score"] == 100.0, "not run: in no numerator or denominator"
    scored = {item["check_id"] for item in result["score"]["after"]["checks"]}
    assert "UNQ-002" not in scored
    assert {
        "check_id": "UNQ-002",
        "column": None,
        "position": None,
        "reason": "role_not_mapped",
    } in (result["score"]["after"]["not_scored"])


# --- decision 7: VAL-001 is never weighted beside a more specific check ---


def test_val_001_is_left_out_where_a_more_specific_check_is_weighted(bundle: Path, config) -> None:
    result = result_of(scores(bundle), "credit_model")
    after = json.loads((bundle / "findings_after.json").read_text())
    specific = {
        f["column"]
        for f in after["findings"]
        if f["check_id"] in ("VAL-002", "VAL-003") and f["status"] == "ok" and f["denominator"]
    }
    assert specific, "the tape has typed date and number columns"
    covered = {item["column"] for item in result["score"]["after"]["covered"]}
    assert covered == specific
    assert all(item["check_id"] == "VAL-001" for item in result["score"]["after"]["covered"])


def test_a_config_that_drops_a_specific_check_from_the_val_001_rule_is_refused(
    bundle: Path, tmp_path: Path
) -> None:
    edited = config_with(
        tmp_path,
        {"readiness/credit_model.yaml": [("VAL-001: [VAL-002, VAL-003, ", "VAL-001: [VAL-002, ")]},
    )
    with pytest.raises(EngineError) as raised:
        score_readiness(inputs_of(bundle), load_config(edited))
    assert raised.value.code is ErrorCode.CONFIG_VALUE_INVALID


# --- decision 3: role basis ---


def test_gates_record_the_role_basis_suggested_or_confirmed(bundle: Path, config) -> None:
    base = perfect(inputs_of(bundle))
    result = result_of(score_readiness(base, config), "credit_model")
    assert gate(result, "core_fields")["role_basis"] == "suggested"
    after = copy.deepcopy(dict(base.findings_after))
    for item in after["findings"]:
        if item["check_id"] == "CMP-001" and item["role_basis"] == "suggested":
            item["role_basis"] = "confirmed"
    confirmed = result_of(score_readiness(with_after(base, after), config), "credit_model")
    assert gate(confirmed, "core_fields")["role_basis"] == "confirmed"
    assert gate(result, "outcome_named")["role_basis"] == "run_input"


def test_a_core_field_that_is_not_mapped_fails_its_gate_and_names_the_role(
    bundle: Path, config
) -> None:
    base = perfect(inputs_of(bundle))
    after = copy.deepcopy(dict(base.findings_after))
    after["findings"] = [
        f for f in after["findings"] if not (f["check_id"] == "CMP-001" and f["role"] == "tenure")
    ]
    result = result_of(score_readiness(with_after(base, after), config), "credit_model")
    core = gate(result, "core_fields")
    assert core["met"] is False and core["reason"] == "role_not_mapped"
    assert core["detail"]["missing_roles"] == ["tenure"]


# --- decision 4: protected attributes ---


def test_a_protected_attribute_kept_by_default_passes_and_says_so(bundle: Path, config) -> None:
    result = result_of(score_readiness(perfect(inputs_of(bundle)), config), "credit_model")
    found = gate(result, "protected_attributes")
    assert found["met"] is True
    assert found["columns"] and {c["choice"] for c in found["columns"]} == {"default"}
    assert [w["id"] for w in result["warnings"]] == ["protected_kept_by_default"]
    assert result["verdict"] == "ready_with_fixes"
    assert result["verdict_reasons"] == ["warnings"]


def test_a_protected_attribute_a_person_kept_without_a_reason_fails(bundle: Path, config) -> None:
    base = perfect(inputs_of(bundle))
    columns = copy.deepcopy(dict(base.columns))
    name = sorted((m["position"], n) for n, m in columns.items() if m["protected"])[0][1]
    columns[name].update(masking_action="keep", action_source="user", keep_reason=None)
    result = result_of(score_readiness(with_columns(base, columns), config), "credit_model")
    found = gate(result, "protected_attributes")
    assert found["met"] is False and found["reason"] == "protected_choice_missing"


# --- decision 5: the outcome's classes ---


def test_more_than_two_outcome_classes_fail_and_no_value_is_written(bundle: Path, config) -> None:
    base = perfect(inputs_of(bundle))
    after = copy.deepcopy(dict(base.findings_after))
    for item in after["findings"]:
        if item["check_id"] == "VAL-030":
            item.update(count=1, pass_share=0.0, detail={"distinct_classes": 3})
    result = result_of(score_readiness(with_after(base, after), config), "credit_model")
    classes = gate(result, "outcome_both_classes")
    assert classes["met"] is False
    assert classes["reason"] == "outcome_more_classes_than_required"
    # Fix round 1, S6: the capped count VAL-030 writes, the same in both places.
    assert classes["measured"] == 3
    assert classes["detail"] == {
        "distinct_classes": 3,
        "more_than_required": True,
        "classes_required": 2,
    }


# --- the export losses (D33) on the unique key and the core fields ---


def test_redacted_key_cells_count_against_the_unique_key(bundle: Path, config) -> None:
    real = inputs_of(bundle)
    result = result_of(score_readiness(real, config), "credit_model")
    key = gate(result, "unique_loan_key")
    (column,) = key["columns"]
    lost = real.columns[column["column"]]["mask_stats"].get("cells_redacted", 0)
    assert lost > 0, "defects_2k's loan numbers lose cells to the residual scan"
    assert key["detail"]["keys_lost_in_export"] == lost
    assert key["detail"]["duplicates"] == 48


# --- RAG ---


def test_rag_fails_on_free_text_that_may_hold_names_and_on_unconfirmed_roles(bundle: Path) -> None:
    result = result_of(scores(bundle), "rag_llm")
    ids = gate(result, "no_unmasked_direct_identifiers_anywhere")
    assert ids["met"] is False
    assert {c["reason"] for c in ids["columns"]} == {"free_text_may_hold_names"}
    roles = gate(result, "roles_or_descriptions")
    assert roles["met"] is False and roles["reason"] == "below_threshold"
    # On defaults only the outcome named at upload holds a confirmed role (D61 as amended).
    assert roles["detail"]["confirmed"] == 1
    actions = gate(result, "free_text_actions_recorded")
    assert actions["met"] is False and actions["reason"] == "free_text_action_not_recorded"


def test_rag_passes_its_identifier_gate_when_a_person_redacts_the_free_text(
    bundle: Path, config
) -> None:
    base = perfect(inputs_of(bundle))
    columns = copy.deepcopy(dict(base.columns))
    operations = dict(base.mask_operations)
    for name, meta in columns.items():
        if meta["pii_class"] == "free_text":
            meta.update(masking_action="redact", action_source="user", masked_as="redacted")
            operations[name] = "mask_redact"
    redacted = ScoreInputs(**{**vars(with_columns(base, columns)), "mask_operations": operations})
    result = result_of(score_readiness(redacted, config), "rag_llm")
    assert gate(result, "no_unmasked_direct_identifiers_anywhere")["met"] is True
    assert gate(result, "free_text_actions_recorded")["met"] is True


def test_the_scorer_gives_the_same_bytes_twice(bundle: Path, config) -> None:
    inputs = inputs_of(bundle)
    assert scores_bytes(score_readiness(inputs, config)) == scores_bytes(
        score_readiness(inputs, config)
    )
    assert scores_bytes(score_readiness(inputs, config)) == (bundle / SCORES_NAME).read_bytes()


# --- fix round 1, M4: decide on the exact score, show the rounded one ---


def test_m4_a_score_of_84_995_is_below_85_though_it_shows_85() -> None:
    from fractions import Fraction

    just_under = Fraction(84995, 1000)
    assert display_score(just_under) == 85.0
    assert decide_verdict(False, just_under, Fraction(85), False) == (
        "ready_with_fixes",
        ["score_below_threshold"],
    )
    assert decide_verdict(False, Fraction(85), Fraction(85), False) == ("ready", [])
    assert decide_verdict(True, Fraction(100), Fraction(85), False)[0] == "not_ready"


# --- fix round 1, M3: a key that is both a duplicate and redacted counts once ---


def _key_inputs(base: ScoreInputs, examined: int, duplicates: int, redacted: int, both: int):
    after = copy.deepcopy(dict(base.findings_after))
    columns = copy.deepcopy(dict(base.columns))
    key = next(f for f in after["findings"] if f["check_id"] == "UNQ-002")
    key.update(count=duplicates, denominator=examined)
    key["pass_share"] = round(1 - duplicates / examined, 6)
    meta = columns[key["column"]]
    meta["masked_as"] = "cells_redacted"
    meta["mask_stats"] = {
        "cells_redacted": redacted,
        "residual_pattern_cells": redacted,
        "cells_redacted_on_repeated_values": both,
    }
    operations = {**base.mask_operations, key["column"]: "mask_cells_redacted"}
    return ScoreInputs(
        **{**vars(base), "findings_after": after, "columns": columns, "mask_operations": operations}
    )


def test_m3_a_duplicate_key_that_is_also_redacted_is_one_lost_row(bundle: Path, config) -> None:
    """10,000 keys, 30 duplicates, 30 redacted, 15 of them both: 45 rows, 0.0045, met.
    Counted twice it was 0.006 and failed."""
    base = perfect(inputs_of(bundle))
    result = result_of(
        score_readiness(_key_inputs(base, 10000, 30, 30, 15), config), "credit_model"
    )
    key = gate(result, "unique_loan_key")
    assert key["measured"] == 0.0045 and key["met"] is True
    assert {k: key["detail"][k] for k in ("rows_duplicate_only", "rows_redacted_only")} == {
        "rows_duplicate_only": 15,
        "rows_redacted_only": 15,
    }
    assert key["detail"]["rows_duplicate_and_redacted"] == 15
    assert key["detail"]["rows_affected"] == 45


def test_m3_the_mask_step_counts_redacted_cells_on_repeated_keys(
    bundle: Path, ci_dir: Path
) -> None:
    """The count the gate needs, made by the mask step from the frame it masks, checked
    here from the raw file and the masked dataset. UNQ-002's own count is the control."""
    import polars as pl

    columns = json.loads((bundle / "columns.json").read_text())
    after = json.loads((bundle / "findings_after.json").read_text())
    unq = next(f for f in after["findings"] if f["check_id"] == "UNQ-002")
    name = unq["column"]
    stats = columns[name]["mask_stats"]
    raw = pl.read_csv(ci_dir / TAPE, infer_schema=False, truncate_ragged_lines=True)
    left_out = [row - 2 for row in after["total_rows_left_out"]["source_rows"]]
    markers = {"", "na", "-", "null"}
    text = raw.to_series(unq["positions"][0] - 1).str.strip_chars()
    counted = ~pl.int_range(raw.height, eager=True).is_in(left_out)
    filled = text.is_not_null() & ~text.str.to_lowercase().is_in(list(markers)) & counted
    key = pl.select(pl.when(filled).then(text.str.to_uppercase())).to_series()
    repeated = key.is_not_null() & ~key.is_first_distinct()
    assert int(repeated.sum()) == unq["count"], "the replica counts as UNQ-002 does"
    redacted = pl.read_parquet(bundle / "dataset.parquet").get_column(name) == "[REDACTED]"
    assert int(redacted.sum()) == stats["cells_redacted"]
    both = int((repeated & redacted.fill_null(False)).sum())
    assert stats["cells_redacted_on_repeated_values"] == both
    result = result_of(scores(bundle), "credit_model")
    detail = gate(result, "unique_loan_key")["detail"]
    assert detail["rows_duplicate_and_redacted"] == both
    assert detail["rows_affected"] == unq["count"] + stats["cells_redacted"] - both


def test_m3_core_field_fill_counts_missing_and_redacted_cells_once(bundle: Path) -> None:
    """A redacted cell held a value, so it is never a missing one: the two are disjoint."""
    columns = json.loads((bundle / "columns.json").read_text())
    after = json.loads((bundle / "findings_after.json").read_text())
    core = gate(result_of(scores(bundle), "credit_model"), "core_fields")
    for entry in core["columns"]:
        finding = next(
            f
            for f in after["findings"]
            if f["check_id"] == "CMP-001" and f["column"] == entry["column"]
        )
        lost = columns[entry["column"]]["mask_stats"].get("cells_redacted", 0)
        assert entry["cells_lost_in_export"] == lost
        assert entry["missing"] == finding["count"]
        expected = (finding["denominator"] - finding["count"] - lost) / finding["denominator"]
        assert entry["fill_share"] == round(expected, 6)


# --- fix round 1, M2: every gate with a threshold fails just past it and passes at it ---


def _with_count(base: ScoreInputs, check_id: str, role: str, denominator: int, count: int):
    after = copy.deepcopy(dict(base.findings_after))
    found = [f for f in after["findings"] if f["check_id"] == check_id and role in f["roles"]]
    assert len(found) == 1, (check_id, role)
    found[0].update(count=count, denominator=denominator, status="ok", reason=None)
    found[0]["pass_share"] = round(1 - count / denominator, 6)
    return with_after(base, after)


def _rows(base: ScoreInputs) -> int:
    after = base.findings_after
    return after["rows"]["data_rows"] - after["total_rows_left_out"]["count"]


# (use case, gate, check, role, denominator, count at the threshold, count just past it).
# A denominator of None means the data rows: mobile validity is over all data rows (D39).
THRESHOLDS = [
    ("collections_bot", "mobile_valid", "VAL-022", "mobile", None, None, None),
    ("collections_bot", "dpd_outstanding_filled", "CMP-001", "dpd", 1000, 20, 21),
    ("collections_bot", "dpd_outstanding_filled", "CMP-001", "outstanding_principal", 1000, 20, 21),
    ("collections_bot", "dpd_not_negative", "VAL-012", "dpd", 1000, 0, 1),
    ("collections_bot", "outstanding_not_negative", "VAL-013", "outstanding_principal", 1000, 0, 1),
    ("collections_bot", "mobile_not_shared", "UNQ-003", "mobile", 1000, 20, 21),
    ("credit_model", "unique_loan_key", "UNQ-002", "loan_id", 1000, 5, 6),
    ("credit_model", "outcome_filled", "CMP-003", "outcome", 1000, 10, 11),
    ("credit_model", "core_fields", "CMP-001", "loan_id", 1000, 50, 51),
    ("credit_model", "core_fields", "CMP-001", "tenure", 1000, 50, 51),
]


@pytest.mark.parametrize(
    ("use_case", "gate_id", "check_id", "role", "den", "at", "past"), THRESHOLDS
)
def test_m2_a_gate_passes_at_its_threshold_and_fails_just_past_it(
    bundle: Path, config, use_case: str, gate_id: str, check_id: str, role: str, den, at, past
) -> None:
    base = perfect(inputs_of(bundle))
    if den is None:
        den = _rows(base)
        at, past = den // 10, den // 10 + 1
    met = gate(
        result_of(score_readiness(_with_count(base, check_id, role, den, at), config), use_case),
        gate_id,
    )
    assert met["met"] is True, met
    failed_result = result_of(
        score_readiness(_with_count(base, check_id, role, den, past), config), use_case
    )
    failed = gate(failed_result, gate_id)
    assert failed["met"] is False
    assert failed["reason"] in ("below_threshold", "above_threshold")
    assert failed_result["verdict"] == "not_ready"


def test_m2_rag_roles_gate_passes_at_90_percent_and_fails_under_it(bundle: Path, config) -> None:
    base = perfect(inputs_of(bundle))
    ordered = sorted(base.columns.items(), key=lambda item: item[1]["position"])[:40]

    def confirmed(n: int) -> ScoreInputs:
        columns = copy.deepcopy(dict(ordered))
        for _, meta in list(columns.items())[:n]:
            meta["role"] = "product"
        return with_columns(base, columns)

    at = gate(result_of(score_readiness(confirmed(36), config), "rag_llm"), "roles_or_descriptions")
    assert at["met"] is True and at["measured"] == 0.9
    under = gate(
        result_of(score_readiness(confirmed(35), config), "rag_llm"), "roles_or_descriptions"
    )
    assert under["met"] is False and under["reason"] == "below_threshold"


def test_m1_hits_kept_with_a_reason_hold_the_credit_gate_and_fail_the_rag_gate(
    bundle: Path, config
) -> None:
    """Spec D36: a loan number kept with a reason keeps its Aadhaar look-alikes. The credit
    gate names the column and holds. RAG text goes to a model: it fails there."""
    base = perfect(inputs_of(bundle))
    columns = copy.deepcopy(dict(base.columns))
    unq = next(f for f in base.findings_after["findings"] if f["check_id"] == "UNQ-002")
    meta = columns[unq["column"]]
    # Fix round 2: the exemption needs a confirmed non-PII role and chance-explained hits.
    meta.update(masking_action="keep", action_source="user", keep_reason="A loan number")
    meta.update(role="loan_id", pii_class=None)
    meta["mask_stats"] = {"residual_pattern_cells": 7, "residual_cells_aadhaar": 7}
    inputs = with_columns(base, columns)
    credit = gate(
        result_of(score_readiness(inputs, config), "credit_model"), "no_unmasked_direct_identifiers"
    )
    assert credit["met"] is True
    assert credit["detail"]["columns_with_hits_kept_with_reason"] == [
        {
            "column": unq["column"],
            "position": meta["position"],
            "hits": 7,
            "hits_by_class": {"aadhaar": 7},
        }
    ]
    rag = gate(
        result_of(score_readiness(inputs, config), "rag_llm"),
        "no_unmasked_direct_identifiers_anywhere",
    )
    assert rag["met"] is False
    assert {
        "column": unq["column"],
        "position": meta["position"],
        "reason": "residual_hits_kept",
        "keep_reason_given": True,
        "hits_by_class": {"aadhaar": 7},
    } in rag["columns"]


# --- fix round 1, S2: the role basis of a check share gate ---


def _detected_mobile(base: ScoreInputs) -> ScoreInputs:
    after = copy.deepcopy(dict(base.findings_after))
    for item in after["findings"]:
        if item["check_id"] == "VAL-022":
            item.update(role=None, roles=[None], role_basis="detected")
    return with_after(base, after)


def test_s2_a_check_share_gate_records_its_role_basis(bundle: Path, config) -> None:
    base = perfect(inputs_of(bundle))
    mobile = gate(result_of(score_readiness(base, config), "collections_bot"), "mobile_valid")
    assert mobile["met"] is True and mobile["role_basis"] == "suggested"


def test_s2_a_mobile_found_by_detection_alone_is_mapped_only_when_config_accepts_it(
    bundle: Path, config, tmp_path: Path
) -> None:
    detected = _detected_mobile(perfect(inputs_of(bundle)))
    refused = gate(result_of(score_readiness(detected, config), "collections_bot"), "mobile_valid")
    assert refused["met"] is False and refused["reason"] == "role_not_mapped"
    assert refused["detail"]["role_basis_not_accepted"] == ["detected"]
    edited = config_with(
        tmp_path,
        {
            "readiness/collections_bot.yaml": [
                (
                    "min_share: 0.90\n    accept_detected: false",
                    "min_share: 0.90\n    accept_detected: true",
                )
            ]
        },
    )
    accepted = result_of(score_readiness(detected, load_config(edited)), "collections_bot")
    mobile = gate(accepted, "mobile_valid")
    assert mobile["met"] is True and mobile["role_basis"] == "detected"


# --- fix round 1, S6: a mapped role whose check did not run ---


def test_s6_a_mapped_core_field_whose_check_did_not_run_says_so(bundle: Path, config) -> None:
    base = perfect(inputs_of(bundle))
    after = copy.deepcopy(dict(base.findings_after))
    for item in after["findings"]:
        if item["check_id"] == "CMP-001" and item["role"] == "tenure":
            item.update(
                status="not_evaluable",
                reason="type_not_settled",
                count=None,
                denominator=None,
                pass_share=None,
            )
            column = item["column"]
    core = gate(
        result_of(score_readiness(with_after(base, after), config), "credit_model"), "core_fields"
    )
    assert core["met"] is False and core["reason"] == "check_not_run"
    assert core["detail"]["checks_not_run"] == [
        {"role": "tenure", "column": column, "check_reason": "type_not_settled"}
    ]


def test_s6_outcome_classes_take_the_required_count_from_val_030(
    bundle: Path, tmp_path: Path
) -> None:
    edited = config_with(
        tmp_path,
        {
            "readiness/credit_model.yaml": [
                ("kind: outcome_classes\n", "kind: outcome_classes\n    classes_required: 2\n")
            ]
        },
    )
    with pytest.raises(EngineError) as raised:
        score_readiness(inputs_of(bundle), load_config(edited))
    assert raised.value.code is ErrorCode.CONFIG_VALUE_INVALID


# --- fix round 1, S1: gates that rest on no check name their evidence instead ---

NO_CHECK_KINDS = {"protected_choice", "free_text_action", "roles_confirmed_share"}


def test_s1_gates_on_masking_choices_and_roles_link_no_check_and_name_their_evidence(
    bundle: Path,
) -> None:
    seen = set()
    for item in scores(bundle)["results"]:
        for found in item["gates"]:
            assert found["evidence"], found["id"]
            assert all(isinstance(e, str) for e in found["evidence"])
            if found["kind"] in NO_CHECK_KINDS:
                seen.add(found["kind"])
                assert found["check_ids"] == [], found["id"]
                assert any(e.startswith("columns.json:") for e in found["evidence"])
                assert any(e.startswith("lineage.jsonl:review/") for e in found["evidence"])
            else:
                assert found["check_ids"], found["id"]
    assert seen == NO_CHECK_KINDS


# --- fix round 1, S4: a masked PII column weighs in no score but collections' ---

MASKING_CLASSES = DIRECT_ID_CLASSES | {"ifsc"}


def test_s4_masked_pii_columns_are_left_out_of_the_credit_and_rag_scores(bundle: Path) -> None:
    import yaml

    columns = json.loads((bundle / "columns.json").read_text())
    masked = {
        name
        for name, meta in columns.items()
        if meta["pii_class"] in MASKING_CLASSES
        and meta["masked_as"] in ("token", "partial", "redacted", "dropped")
    }
    assert masked
    after = json.loads((bundle / "findings_after.json").read_text())
    document = scores(bundle)
    for use_case in ("credit_model", "rag_llm"):
        config = yaml.safe_load((REPO_CONFIG / "readiness" / f"{use_case}.yaml").read_text())
        weighted = config["score"]["checks"]
        counted = {k for k, v in weighted.items() if v.get("count_masked_pii")}
        roles = {k: set(v.get("roles") or []) for k, v in weighted.items()}
        expected = {
            (f["check_id"], f["column"])
            for f in after["findings"]
            if f["check_id"] in weighted
            and (not roles[f["check_id"]] or roles[f["check_id"]] & set(f["roles"]))
            and f["check_id"] not in counted
            and set(f["columns"]) & masked
            and f["status"] == "ok"
            and f["denominator"]
        }
        result = result_of(document, use_case)["score"]["after"]
        left = {(item["check_id"], item["column"]) for item in result["left_out_masked"]}
        assert expected and expected <= left, use_case
        assert all(item["check_id"] not in counted for item in result["left_out_masked"])
    assert result_of(document, "collections_bot")["score"]["after"]["left_out_masked"] == []
    credit = result_of(document, "credit_model")["score"]["after"]
    truncated = {
        f["column"]
        for f in after["findings"]
        if f["check_id"] == "EXD-003" and f["denominator"] and f["column"] in masked
    }
    assert truncated, "defects_2k truncates its tokenised bank account numbers"
    left = {(item["check_id"], item["column"]) for item in credit["left_out_masked"]}
    assert {("EXD-003", column) for column in truncated} <= left
    assert "EXD-003" not in {item["check_id"] for item in credit["lost_points"]}


# --- fix round 1, S5: what the safe fixes repair shows between before and after ---


def test_s5_the_safe_fixes_raise_the_score_after(bundle: Path) -> None:
    """defects_2k has null markers, mixed date formats and grouping commas stored as
    text. Standardise repairs them losslessly, and those checks now weigh 1."""
    for item in scores(bundle)["results"]:
        before, after = item["score"]["before"]["score"], item["score"]["after"]["score"]
        # Small: the repairs touch few cells (see the fix-round report). Shown, not inflated.
        assert after > before, (item["use_case"], before, after)
        weights = {c["check_id"]: c["weight"] for c in item["score"]["after"]["checks"]}
        assert {weights.get(c) for c in ("CMP-002", "VAL-004", "EXD-004")} == {1}, item["use_case"]


def test_d38_rag_free_text_kept_with_a_reason_passes_and_a_chosen_replace_does_not(
    bundle: Path, config
) -> None:
    base = perfect(inputs_of(bundle))
    columns = copy.deepcopy(dict(base.columns))
    operations = dict(base.mask_operations)
    remarks = [n for n, m in columns.items() if m["pii_class"] == "free_text"]
    assert remarks
    for name in remarks:
        columns[name].update(
            masking_action="keep", action_source="user", keep_reason="Reviewed", masked_as="none"
        )
        operations[name] = "mask_keep"
    kept = ScoreInputs(**{**vars(with_columns(base, columns)), "mask_operations": operations})
    result = result_of(score_readiness(kept, config), "rag_llm")
    assert gate(result, "no_unmasked_direct_identifiers_anywhere")["met"] is True
    assert gate(result, "free_text_actions_recorded")["met"] is True
    for name in remarks:
        columns[name].update(
            masking_action="replace_found", keep_reason=None, masked_as="text_replaced"
        )
        operations[name] = "mask_text_replace"
    chosen = ScoreInputs(**{**vars(with_columns(base, columns)), "mask_operations": operations})
    result = result_of(score_readiness(chosen, config), "rag_llm")
    ids = gate(result, "no_unmasked_direct_identifiers_anywhere")
    assert ids["met"] is False
    assert {c["reason"] for c in ids["columns"]} == {"free_text_may_hold_names"}
    assert gate(result, "free_text_actions_recorded")["met"] is True, "a person chose it"


def test_s3_every_warning_in_scores_json_carries_one_of_the_three_kinds(bundle: Path) -> None:
    kinds = set()
    for item in scores(bundle)["results"]:
        for warning in item["warnings"]:
            assert set(warning) >= {"id", "kind", "measured", "threshold", "check_ids", "columns"}
            kinds.add(warning["kind"])
    assert kinds == {"check_pass_share_below", "protected_choice_default", "leakage_suspects"}


# --- fix round 2: kept residual hits are exempt only for a chance match in a confirmed id ---

REMARK_HITS = {"mobile": 312, "aadhaar": 140, "bank_account": 60, "pan": 40, "email": 40}


def _kept(base: ScoreInputs, name: str, stats: dict, **meta_fields) -> ScoreInputs:
    columns = copy.deepcopy(dict(base.columns))
    columns[name].update(
        masking_action="keep",
        action_source="user",
        keep_reason="Reviewed",
        masked_as="none",
        **meta_fields,
    )
    columns[name]["mask_stats"] = stats
    operations = {**base.mask_operations, name: "mask_keep"}
    return ScoreInputs(**{**vars(with_columns(base, columns)), "mask_operations": operations})


def _credit_ids(inputs: ScoreInputs, config) -> dict:
    return gate(
        result_of(score_readiness(inputs, config), "credit_model"), "no_unmasked_direct_identifiers"
    )


def _loan_column(base: ScoreInputs) -> str:
    return next(f for f in base.findings_after["findings"] if f["check_id"] == "UNQ-002")["column"]


def test_r2_remarks_kept_with_a_reason_fail_the_credit_gate_with_hits_by_class(
    bundle: Path, config
) -> None:
    base = perfect(inputs_of(bundle))
    remarks = next(n for n, m in base.columns.items() if m["pii_class"] == "free_text")
    stats = {
        "residual_pattern_cells": 642,
        **{f"residual_cells_{k}": v for k, v in REMARK_HITS.items()},
    }
    found = _credit_ids(_kept(base, remarks, stats), config)
    assert found["met"] is False
    entry = next(c for c in found["columns"] if c["column"] == remarks)
    assert entry["reason"] == "residual_hits_kept"
    assert entry["hits_by_class"] == REMARK_HITS


def test_r2_a_confirmed_loan_id_with_checksum_look_alikes_passes(bundle: Path, config) -> None:
    base = perfect(inputs_of(bundle))
    loan = _loan_column(base)
    stats = {"residual_pattern_cells": 9, "residual_cells_aadhaar": 9}
    found = _credit_ids(_kept(base, loan, stats, role="loan_id", pii_class=None), config)
    assert found["met"] is True
    assert [c["column"] for c in found["detail"]["columns_with_hits_kept_with_reason"]] == [loan]


def test_r2_a_loan_number_with_only_a_suggested_role_fails(bundle: Path, config) -> None:
    base = perfect(inputs_of(bundle))
    loan = _loan_column(base)
    assert base.columns[loan]["role"] is None and base.columns[loan]["role_suggestion"]
    stats = {"residual_pattern_cells": 9, "residual_cells_aadhaar": 9}
    found = _credit_ids(_kept(base, loan, stats, pii_class=None), config)
    assert found["met"] is False
    assert (
        next(c for c in found["columns"] if c["column"] == loan)["reason"] == "residual_hits_kept"
    )


def test_r2_a_confirmed_non_pii_column_whose_hits_include_an_email_fails(
    bundle: Path, config
) -> None:
    base = perfect(inputs_of(bundle))
    loan = _loan_column(base)
    stats = {"residual_pattern_cells": 10, "residual_cells_aadhaar": 9, "residual_cells_email": 1}
    found = _credit_ids(_kept(base, loan, stats, role="loan_id", pii_class=None), config)
    assert found["met"] is False
    entry = next(c for c in found["columns"] if c["column"] == loan)
    assert entry["hits_by_class"] == {"aadhaar": 9, "email": 1}


def test_r2_hits_no_class_explains_are_never_exempt(bundle: Path, config) -> None:
    """A cell hidden whole for its scan copy, or too long to scan, has no class."""
    base = perfect(inputs_of(bundle))
    loan = _loan_column(base)
    stats = {"residual_pattern_cells": 3, "residual_cells_aadhaar": 2, "residual_cells_unplaced": 1}
    found = _credit_ids(_kept(base, loan, stats, role="loan_id", pii_class=None), config)
    assert found["met"] is False
