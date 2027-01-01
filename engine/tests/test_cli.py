# SPDX-License-Identifier: Apache-2.0
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import REPO_CONFIG
from prepgate_engine import __version__, cli
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.lineage import verify_chain
from prepgate_engine.pipeline import Pipeline

# Slice 2a-i: the default pipeline now reads the file, so these runs need the engine's
# real config folder and, for Inspect, an as-of date.
FIXTURE_CONFIG = REPO_CONFIG
CONFIG_FILES = {
    "checks/checks.yaml",
    "dictionary/loan_tape.yaml",
    "ingest/ingest.yaml",
    "parsing/parsing.yaml",
    "pii/gate.yaml",
    "pii/masking.yaml",
    "pii/recognisers.yaml",
    "profile/profile.yaml",
    # Slice 4a: one readiness file per use case.
    "readiness/collections_bot.yaml",
    "readiness/credit_model.yaml",
    "readiness/rag_llm.yaml",
    # Slice 5a: the pack's regulatory mapping and classification, raw file retention.
    "regulatory/classification.yaml",
    "regulatory/cross-references.yaml",
    "regulatory/rbi-dg-draft-2026-07.yaml",
    "retention/raw_file.yaml",
    "standardise/safe_fixes.yaml",
}
INSPECT_FILES = [
    "columns.json",
    "findings.json",
    "lineage.jsonl",
    "manifest.json",
    "profile.json",
    "run_inputs.json",
]
# Inspect of the two-column tape: phase start, file, title rows, two columns, phase end.
# Slice 3a-1: detection adds one event per column and a summary to Inspect.
# Slice 3b-1: the residual preview adds one event per column and a summary too.
INSPECT_EVENTS = 12
# Slice 3a-2: Apply is the whole second phase now. On the two-column tape: phase start,
# 4 events of reading the file, 3 of detection, 4 of the review (roles, an action per
# column, a summary), 2 check runs, the standardise summary, 3 of the mask step (one per
# column and the residual scan), the export, "raw file not deleted" and phase end.
# It was 6 while Apply only read the file again. Slice 4a adds the score step: one verdict
# per use case (3), the collections mark on the export, and "scores written". 21 before.
# Slice 5a: the raw file record moves from export to its own step (same count) and the
# pack adds "pack written". 26 before.
APPLY_EVENTS = 27
MARKER = "MARKER-CELL-VALUE-IN-AN-EXCEPTION"
INPUT_BYTES = b"loan_id,amount\nL-1,100\nL-2,MARKER-INPUT-CELL\n"


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "tape.csv").write_bytes(INPUT_BYTES)
    return tmp_path


def run_args(workdir: Path, phase: str = "inspect", **overrides: str) -> list[str]:
    values = {
        "input": str(workdir / "in" / "tape.csv"),
        "out": str(workdir / "out"),
        "config": str(FIXTURE_CONFIG),
        "phase": phase,
        "workspace": "ws-test",
    }
    if phase == "inspect":
        values["as-of"] = "2026-10-31"
    values.update(overrides)
    return ["run", *[part for key, value in values.items() for part in (f"--{key}", value)]]


def events(workdir: Path) -> list[dict[str, object]]:
    return [
        json.loads(line) for line in (workdir / "out" / "lineage.jsonl").read_text().splitlines()
    ]


def test_run_writes_lineage_and_manifest(workdir: Path, capfd: pytest.CaptureFixture[str]) -> None:
    assert cli.main(run_args(workdir)) == 0

    out = workdir / "out"
    assert sorted(p.name for p in out.iterdir()) == INSPECT_FILES
    assert verify_chain(out / "lineage.jsonl").ok
    operations = [(e["step"], e["operation"]) for e in events(workdir)]
    assert operations == [
        ("runner", "phase_started"),
        ("ingest", "file_loaded"),
        ("ingest", "preamble_rows_left_out"),
        ("ingest", "column_loaded"),
        ("ingest", "column_loaded"),
        # Slice 3a-1: one event per column for what detection decided, and a summary.
        ("detect_pii", "pii_not_cleared"),
        ("detect_pii", "pii_not_cleared"),
        ("detect_pii", "pii_summary"),
        # Slice 3b-1: what the residual scan of Apply would redact, per column.
        ("residual_preview", "residual_previewed"),
        ("residual_preview", "residual_previewed"),
        ("residual_preview", "residual_preview_summary"),
        ("runner", "phase_completed"),
    ]
    registered = events(workdir)[1]
    assert registered["column"] is None
    # The event that registers the raw file keeps the placeholder's two parameters.
    assert registered["parameters"]["sha256"] == hashlib.sha256(INPUT_BYTES).hexdigest()
    assert registered["parameters"]["size_bytes"] == len(INPUT_BYTES)
    assert registered["config_hashes"].keys() == CONFIG_FILES
    manifest = json.loads((out / "manifest.json").read_text())
    assert sorted(manifest["files"]) == [name for name in INSPECT_FILES if name != "manifest.json"]
    assert manifest["config_hashes"] == registered["config_hashes"]

    captured = capfd.readouterr()
    result = json.loads(captured.out)
    assert result["status"] == "ok"
    assert result["run_id"] == registered["run_id"]
    everything = captured.out + captured.err + "".join(p.read_text() for p in out.iterdir())
    assert "MARKER-INPUT-CELL" not in everything, "the cells are read and stay in memory"
    assert "tape.csv" not in everything, "the file name stays out of the bundle and the logs"


# --- F4: one output folder holds one run: Inspect once, then Apply once ---


def refused(capfd: pytest.CaptureFixture[str], code: str) -> bool:
    return f"[{code}]" in capfd.readouterr().err.splitlines()[-1]


def snapshot(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def test_inspect_then_apply_is_one_run_and_one_chain(workdir: Path) -> None:
    assert cli.main(run_args(workdir, phase="inspect")) == 0
    assert cli.main(run_args(workdir, phase="apply")) == 0
    out = workdir / "out"
    # Apply reads the raw file again, detects again, masks and exports.
    assert verify_chain(out / "lineage.jsonl").events == INSPECT_EVENTS + APPLY_EVENTS
    assert len({e["run_id"] for e in events(workdir)}) == 1
    applied = [e["operation"] for e in events(workdir)[INSPECT_EVENTS:]]
    assert applied[0] == "phase_started" and applied[-1] == "phase_completed"
    assert applied.count("column_loaded") == 2
    count = json.loads((out / "manifest.json").read_text())["lineage_event_count"]
    assert count == INSPECT_EVENTS + APPLY_EVENTS
    assert cli.main(["verify-lineage", str(out / "lineage.jsonl")]) == 0


def test_inspect_into_an_existing_empty_folder_is_fine(workdir: Path) -> None:
    (workdir / "out").mkdir()
    assert cli.main(run_args(workdir)) == 0


def test_second_file_into_a_used_folder_is_refused(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """The reproduced case: tape.csv, then tape2.csv, same --out."""
    (workdir / "in" / "tape2.csv").write_bytes(b"loan_id,amount\nL-9,900\n")
    assert cli.main(run_args(workdir)) == 0
    before = snapshot(workdir / "out")

    assert cli.main(run_args(workdir, input=str(workdir / "in" / "tape2.csv"))) == 1

    assert refused(capfd, "OUTPUT_NOT_EMPTY")
    assert snapshot(workdir / "out") == before


def test_second_inspect_of_the_same_file_is_refused(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(run_args(workdir)) == 0
    before = snapshot(workdir / "out")
    assert cli.main(run_args(workdir)) == 1
    assert refused(capfd, "OUTPUT_NOT_EMPTY")
    assert snapshot(workdir / "out") == before


def test_inspect_into_a_folder_with_a_stray_file_is_refused(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (workdir / "out").mkdir()
    (workdir / "out" / "stale.json").write_text("{}")
    assert cli.main(run_args(workdir)) == 1
    assert refused(capfd, "OUTPUT_NOT_EMPTY")
    assert snapshot(workdir / "out") == {"stale.json": b"{}"}


def test_apply_without_an_inspect_is_refused(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(run_args(workdir, phase="apply")) == 1
    assert refused(capfd, "APPLY_NEEDS_INSPECT")
    assert not (workdir / "out").exists(), "a refused Apply creates nothing"


def test_apply_with_another_file_is_refused(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (workdir / "in" / "tape2.csv").write_bytes(b"loan_id,amount\nL-9,900\n")
    assert cli.main(run_args(workdir)) == 0
    before = snapshot(workdir / "out")
    other = str(workdir / "in" / "tape2.csv")
    assert cli.main(run_args(workdir, phase="apply", input=other)) == 1
    assert refused(capfd, "APPLY_INPUT_MISMATCH")
    assert snapshot(workdir / "out") == before


def test_second_apply_is_refused(workdir: Path, capfd: pytest.CaptureFixture[str]) -> None:
    assert cli.main(run_args(workdir)) == 0
    assert cli.main(run_args(workdir, phase="apply")) == 0
    before = snapshot(workdir / "out")
    assert cli.main(run_args(workdir, phase="apply")) == 1
    assert refused(capfd, "APPLY_ALREADY_RUN")
    assert snapshot(workdir / "out") == before


class ExplodingApply:
    name = "mask"
    phase = Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        raise ValueError(MARKER)


def test_apply_after_a_failed_apply_is_refused(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(run_args(workdir)) == 0
    assert cli.main(run_args(workdir, phase="apply"), pipeline=Pipeline([ExplodingApply()])) == 1
    assert cli.main(run_args(workdir, phase="apply")) == 1
    assert refused(capfd, "APPLY_ALREADY_RUN")


def test_apply_after_a_failed_inspect_is_refused(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(run_args(workdir), pipeline=Pipeline([Exploding()])) == 1
    assert cli.main(run_args(workdir, phase="apply")) == 1
    assert refused(capfd, "APPLY_NEEDS_INSPECT")


@pytest.mark.parametrize("damage", ["cut_tail", "edit_line", "no_manifest", "stale_manifest"])
def test_apply_onto_a_damaged_inspect_is_refused(
    workdir: Path, capfd: pytest.CaptureFixture[str], damage: str
) -> None:
    assert cli.main(run_args(workdir)) == 0
    lineage = workdir / "out" / "lineage.jsonl"
    manifest = workdir / "out" / "manifest.json"
    lines = lineage.read_text().splitlines()
    if damage == "cut_tail":
        lineage.write_text("".join(line + "\n" for line in lines[:-1]))
    elif damage == "edit_line":
        lineage.write_text(
            "".join(line + "\n" for line in [lines[0].replace("0", "1"), *lines[1:]])
        )
    elif damage == "no_manifest":
        manifest.unlink()
    else:
        manifest.write_text(
            manifest.read_text().replace('"lineage_event_count": 12', '"lineage_event_count": 11')
        )
    before = snapshot(workdir / "out")

    assert cli.main(run_args(workdir, phase="apply")) == 1
    assert refused(capfd, "APPLY_NEEDS_INSPECT")
    assert snapshot(workdir / "out") == before


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"input": "missing.csv"}, "INPUT_NOT_FOUND"),
        ({"config": "missing-config"}, "CONFIG_DIR_MISSING"),
        ({"workspace": "../escape"}, "WORKSPACE_ID_INVALID"),
    ],
)
def test_expected_failures_exit_non_zero_with_a_safe_message(
    workdir: Path, capfd: pytest.CaptureFixture[str], overrides: dict[str, str], code: str
) -> None:
    assert cli.main(run_args(workdir, **overrides)) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert f"[{code}]" in captured.err.splitlines()[-1]
    assert not (workdir / "out" / "manifest.json").exists()


def test_config_without_version_fails_the_run(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    config = Path(shutil.copytree(FIXTURE_CONFIG, workdir / "config"))
    (config / "checks" / "no_version.yaml").write_text("checks: []\n")
    assert cli.main(run_args(workdir, config=str(config))) == 1
    refused, last = capfd.readouterr().err.splitlines()[-2:]
    assert "[CONFIG_VERSION_MISSING]" in last
    assert json.loads(refused)["config_file"] == "checks/no_version.yaml"


def test_output_folder_that_holds_the_input_is_refused(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(run_args(workdir, out=str(workdir / "in"))) == 1
    assert "[OUTPUT_HOLDS_INPUT]" in capfd.readouterr().err
    assert sorted(p.name for p in (workdir / "in").iterdir()) == ["tape.csv"]


class Exploding:
    name = "check"
    phase = Phase.INSPECT

    def run(self, ctx: RunContext) -> RunContext:
        raise ValueError(MARKER)


def assert_marker_nowhere(workdir: Path, printed: str) -> None:
    written = "".join(p.read_text() for p in (workdir / "out").rglob("*") if p.is_file())
    assert MARKER not in printed + written
    assert "Traceback" not in printed


def test_step_that_raises_leaves_no_message_anywhere(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(run_args(workdir), pipeline=Pipeline([Exploding()])) == 1

    captured = capfd.readouterr()
    assert_marker_nowhere(workdir, captured.out + captured.err)
    last = captured.err.splitlines()[-1]
    assert "[UNEXPECTED_ERROR]" in last and "check" in last and "ValueError" in last
    assert not (workdir / "out" / "manifest.json").exists(), "a failed run has no manifest"
    assert events(workdir)[-1]["operation"] == "step_failed"
    assert verify_chain(workdir / "out" / "lineage.jsonl").ok


def test_failure_outside_any_step_is_guarded_too(
    workdir: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError(MARKER)

    monkeypatch.setattr(cli, "write_manifest", broken)
    assert cli.main(run_args(workdir)) == 1
    captured = capfd.readouterr()
    assert_marker_nowhere(workdir, captured.out + captured.err)
    assert "[UNEXPECTED_ERROR]" in captured.err.splitlines()[-1]
    assert "RuntimeError" in captured.err


def test_run_prints_the_head_hash_as_the_outside_anchor(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(run_args(workdir)) == 0
    result = json.loads(capfd.readouterr().out)
    manifest = json.loads((workdir / "out" / "manifest.json").read_text())
    assert result["lineage_head_hash"] == events(workdir)[-1]["hash"]
    assert result["lineage_event_count"] == INSPECT_EVENTS
    assert manifest["lineage_head_hash"] == result["lineage_head_hash"]
    assert manifest["lineage_event_count"] == INSPECT_EVENTS


@pytest.fixture
def finished(workdir: Path, capfd: pytest.CaptureFixture[str]) -> Path:
    assert cli.main(run_args(workdir)) == 0
    capfd.readouterr()
    return workdir / "out" / "lineage.jsonl"


def test_verify_lineage_checks_the_manifest_beside_the_file_by_default(
    finished: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    head = json.loads(finished.read_text().splitlines()[-1])["hash"]
    assert cli.main(["verify-lineage", str(finished)]) == 0
    assert capfd.readouterr().out.strip() == f"OK 12 events, head {head}"


def test_deleting_the_last_line_fails_plain_verify_lineage(
    finished: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Spec AC 12: deleting any line is reported. The last one too."""
    lines = finished.read_text().splitlines()
    finished.write_text("".join(line + "\n" for line in lines[:-1]))
    assert cli.main(["verify-lineage", str(finished)]) == 1
    assert (
        capfd.readouterr().out.strip() == "BROKEN the log does not match the manifest: event_count"
    )


def test_verify_lineage_reports_the_first_broken_line(
    finished: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    lines = finished.read_text().splitlines()
    finished.write_text("".join(line + "\n" for line in [lines[0], lines[2]]))
    assert cli.main(["verify-lineage", str(finished)]) == 1
    assert capfd.readouterr().out.strip() == "BROKEN line 2 seq_mismatch"


def test_verify_lineage_without_a_manifest_says_the_tail_is_unchecked(
    finished: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (finished.parent / "manifest.json").unlink()
    assert cli.main(["verify-lineage", str(finished)]) == 3
    said = capfd.readouterr().out
    assert said.startswith("CHAIN OK 12 events. TAIL NOT CHECKED")

    assert cli.main(["verify-lineage", str(finished), "--chain-only"]) == 0
    assert capfd.readouterr().out.strip() == "OK 12 events, chain only, tail not checked"


def test_verify_lineage_with_a_named_manifest(
    finished: Path, workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    kept = workdir / "kept-manifest.json"
    shutil.move(finished.parent / "manifest.json", kept)
    assert cli.main(["verify-lineage", str(finished), "--manifest", str(kept)]) == 0
    assert cli.main(["verify-lineage", str(finished), "--manifest", str(workdir / "no.json")]) == 1
    assert "manifest_unreadable" in capfd.readouterr().out


def test_verify_lineage_missing_file(workdir: Path, capfd: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["verify-lineage", str(workdir / "nope.jsonl")]) == 1
    assert "[LINEAGE_NOT_FOUND]" in capfd.readouterr().err


def test_bad_phase_is_a_usage_error(workdir: Path) -> None:
    assert cli.main(run_args(workdir, phase="sideways")) == 2


def test_console_script_is_installed() -> None:
    script = Path(sys.executable).parent / "prepgate-engine"
    done = subprocess.run([str(script), "--version"], capture_output=True, text=True, check=False)
    assert done.returncode == 0
    assert done.stdout.strip() == f"prepgate-engine {__version__}"


def test_interrupt_outside_a_step_exits_130_without_text(
    workdir: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt(MARKER)

    monkeypatch.setattr(cli, "write_manifest", interrupted)
    assert cli.main(run_args(workdir)) == 130
    captured = capfd.readouterr()
    assert_marker_nowhere(workdir, captured.out + captured.err)
    assert "[INTERRUPTED] (KeyboardInterrupt)" in captured.err.splitlines()[-1]
