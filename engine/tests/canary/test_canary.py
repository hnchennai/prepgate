# SPDX-License-Identifier: Apache-2.0
"""Spec AC 14 and constitution section 4: sentinels never leave the engine's memory.

Later slices extend this file to the masked export, the profile and the PDF.
"""

import dataclasses
import json
import shutil
import subprocess
import sys
from pathlib import Path

import polars as pl
import pytest

from canary.sentinels import CANARY_FIXTURE, SENTINELS, assert_no_sentinels, find_sentinels
from helpers import REPO_CONFIG, config_with
from prepgate_engine import cli
from prepgate_engine.checks import REGISTRY
from prepgate_engine.checks.engine import Probe, Result
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.ingest.step import IngestStep
from prepgate_engine.pipeline import Pipeline
from prepgate_engine.profile.step import ProfileStep
from prepgate_engine.settings import INGEST_FILE, PROFILE_FILE

CONSOLE_SCRIPT = Path(sys.executable).parent / "prepgate-engine"


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    (tmp_path / "in").mkdir()
    shutil.copy(CANARY_FIXTURE, tmp_path / "in" / "canary_tape.csv")
    return tmp_path


def run_args(workdir: Path, *extra: str, config: Path = REPO_CONFIG) -> list[str]:
    return [
        "run",
        *("--input", str(workdir / "in" / "canary_tape.csv")),
        *("--out", str(workdir / "out")),
        *("--config", str(config)),
        *("--phase", "inspect"),
        *("--workspace", "ws-canary"),
        *("--as-of", "2026-10-31"),
        *extra,
    ]


# --- The harness itself. A leak test that cannot fail proves nothing. ---


def test_every_sentinel_is_planted_in_the_fixture() -> None:
    planted = {name for _, name in find_sentinels([CANARY_FIXTURE])}
    assert planted == set(SENTINELS)


@pytest.mark.parametrize("name", list(SENTINELS))
def test_helper_catches_each_sentinel_in_text_bytes_files_and_folders(
    tmp_path: Path, name: str
) -> None:
    value = SENTINELS[name]
    (tmp_path / "nested").mkdir()
    leaked_file = tmp_path / "nested" / "leak.log"
    leaked_file.write_text(f'{{"event": "bad", "detail": "{value.swapcase()}"}}')

    for source in (f"x {value} y", value.upper(), value.encode(), leaked_file, tmp_path):
        with pytest.raises(AssertionError, match="canary sentinels leaked"):
            assert_no_sentinels([source])


def test_helper_passes_clean_sources(tmp_path: Path) -> None:
    (tmp_path / "clean.json").write_text('{"rows": 3}')
    assert_no_sentinels(["nothing here", b"nor here", tmp_path])


# --- The runs ---


INSPECT_FILES = [
    "columns.json",
    "findings.json",
    "lineage.jsonl",
    "manifest.json",
    "profile.json",
    "run_inputs.json",
]


def test_successful_run_leaks_nothing(workdir: Path) -> None:
    """A real Inspect: the fixture is read, typed, profiled and matched to roles."""
    done = subprocess.run(
        [str(CONSOLE_SCRIPT), *run_args(workdir)], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    out = workdir / "out"
    assert sorted(p.name for p in out.iterdir()) == INSPECT_FILES
    assert done.stderr, "the run logs to stderr, so the scan below is not looking at nothing"
    assert '"rows": 7' in (out / "profile.json").read_text(), "the cells were really read"
    # Slice 2a-ii: the checks ran over the sentinel cells and found what is wrong with them.
    findings = json.loads((out / "findings.json").read_text())["findings"]
    counted = {
        (item["check_id"], item["column"]): item["count"] for item in findings if item["count"]
    }
    assert counted[("EXD-001", "aadhaar")] == 1 and counted[("EXD-001", "mobile")] == 1
    assert counted[("CMP-002", "loan_amount")] == 1 and counted[("EXD-004", "loan_amount")] == 1
    assert '"event": "findings_written"' in done.stderr
    assert_no_sentinels([done.stdout, done.stderr, out])


def test_run_with_the_privacy_guards_relaxed_still_leaks_no_value(workdir: Path) -> None:
    """The lowest thresholds config allows make the profile list shapes and counts. Still
    no value in it.

    The canary tape is tiny, so with the real thresholds its shapes are withheld. This
    run forces the shape and distinct-count paths over the sentinel cells.

    Fix round 1, S3: the group size has a floor of 5 in code, so it can no longer be set
    to 1. Five more rows are added to the tape for this run, each with a made-up PAN of
    its own, so that the shape the sentinel PAN shares has five distinct values behind it.
    """
    relaxed = config_with(
        workdir,
        {
            PROFILE_FILE: [
                ("min_group_size: 10", "min_group_size: 5"),
                ("min_rows_for_counts: 100", "min_rows_for_counts: 1"),
            ]
        },
    )
    tape = workdir / "in" / "canary_tape.csv"
    more = "".join(
        f"FILLER-{n},Filler Row,ZZZP{letter}000{n}{letter},,,,1000,\n"
        for n, letter in enumerate("ABCDE", start=1)
    )
    tape.write_text(tape.read_text(encoding="utf-8") + more, encoding="utf-8")
    assert cli.main(run_args(workdir, config=relaxed)) == 0
    out = workdir / "out"
    profile = (out / "profile.json").read_text()
    assert '"shape": "AAAAA9999A"' in profile, "shapes of the sentinel cells were listed"
    assert_no_sentinels([out])


def test_refused_runs_leak_nothing(workdir: Path, capfd: pytest.CaptureFixture[str]) -> None:
    """Three ways Inspect refuses the canary tape after it has read the cells."""
    capped = config_with(workdir, {INGEST_FILE: [("max_rows: 500000", "max_rows: 3")]})
    refusals = [
        (run_args(workdir, "--outcome", SENTINELS["pan"], "--outcome-meaning", "other"),
         "OUTCOME_COLUMN_NOT_FOUND"),
        (run_args(workdir, config=capped), "ROW_CAP_EXCEEDED"),
        # A data row named as the header: its cells must never become column names.
        (run_args(workdir, "--header-row", "2"), "HEADER_NOT_FOUND"),
    ]  # fmt: skip
    for number, (arguments, code) in enumerate(refusals):
        out = workdir / f"out-{number}"
        arguments[arguments.index("--out") + 1] = str(out)
        assert cli.main(arguments) == 1
        captured = capfd.readouterr()
        assert f"[{code}]" in captured.err.splitlines()[-1]
        # Fix round 1, S1: a refused file stores nothing, so no folder is left to search.
        assert not out.exists()
        assert json.loads(captured.out) == {"status": "refused", "code": code, "phase": "inspect"}
        assert_no_sentinels([captured.out, captured.err])


def cast_pan_to_number(frame: pl.DataFrame) -> pl.DataFrame:
    return frame.with_columns(pl.col("pan").cast(pl.Int64))


class DataLibraryFailure:
    """Fails the way a real step would: a Polars error that quotes the cells."""

    name = "check"
    phase = Phase.INSPECT

    def run(self, ctx: RunContext) -> RunContext:
        assert ctx.frame is not None
        ctx.frame = cast_pan_to_number(ctx.frame)
        return ctx


class RaisesEverySentinel:
    name = "check"
    phase = Phase.INSPECT

    def run(self, ctx: RunContext) -> RunContext:
        assert ctx.frame is not None
        row = ctx.frame.row(0)
        raise ValueError(f"could not handle row {row}")


def test_the_polars_error_used_below_really_quotes_a_sentinel() -> None:
    """Precondition for the failed-run test. If Polars stops quoting, pick another failure."""
    frame = pl.read_csv(CANARY_FIXTURE, infer_schema=False)
    with pytest.raises(pl.exceptions.PolarsError) as caught:
        cast_pan_to_number(frame)
    assert find_sentinels([str(caught.value)]) == [("text", "pan")]


@pytest.mark.parametrize("failing_step", [DataLibraryFailure, RaisesEverySentinel])
def test_run_that_fails_mid_way_leaks_nothing(
    workdir: Path, capfd: pytest.CaptureFixture[str], failing_step: type
) -> None:
    pipeline = Pipeline([IngestStep(), ProfileStep(), failing_step()])

    assert cli.main(run_args(workdir), pipeline=pipeline) == 1

    captured = capfd.readouterr()
    out = workdir / "out"
    lineage = (out / "lineage.jsonl").read_text()
    assert '"operation":"step_failed"' in lineage, "the run got as far as the failing step"
    assert '"column":"pan"' in lineage, "the frame with the sentinels was loaded"
    assert "[UNEXPECTED_ERROR] at step check" in captured.err
    assert not (out / "manifest.json").exists()
    assert_no_sentinels([captured.out, captured.err, out])


# --- slice 2a-ii: a run that fails inside the real check step ---


def strict_cast_in_the_pass(view: object, columns: object, params: object) -> Probe:
    """A check whose expression fails when the pass runs. Polars quotes the cells."""
    return Probe(fail=pl.col("c2").cast(pl.Int64) > 0)


def raises_while_building(view: object, columns: object, params: object) -> Probe:
    raise ValueError(f"could not build a check for {list(SENTINELS.values())}")


def puts_a_value_in_its_finding(view: object, columns: object, params: object) -> Probe:
    return Probe(result=Result(count=1, denominator=7, detail={"worst": [SENTINELS["pan"]]}))


@pytest.mark.parametrize(
    ("bad_check", "code"),
    [
        (strict_cast_in_the_pass, "UNEXPECTED_ERROR"),
        (raises_while_building, "UNEXPECTED_ERROR"),
        (puts_a_value_in_its_finding, "FINDINGS_SHAPE_INVALID"),
    ],
)
def test_run_that_fails_inside_the_check_step_leaks_nothing(
    workdir: Path,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    bad_check: object,
    code: str,
) -> None:
    """The default pipeline, with the code of one real check swapped for a failing one."""
    monkeypatch.setitem(
        REGISTRY, "CMP-001", dataclasses.replace(REGISTRY["CMP-001"], build=bad_check)
    )
    assert cli.main(run_args(workdir)) == 1

    captured = capfd.readouterr()
    out = workdir / "out"
    lineage = (out / "lineage.jsonl").read_text()
    assert '"operation":"step_failed"' in lineage and '"step":"check"' in lineage
    assert f"[{code}] at step check" in captured.err or f"[{code}]" in captured.err
    assert '"step": "check"' in captured.err, "the log shows the check step started and failed"
    assert sorted(p.name for p in out.iterdir()) == ["lineage.jsonl", "profile.json"]
    assert captured.out == "", "a failed run reports no result"
    assert_no_sentinels([captured.out, captured.err, out])


def test_the_failures_used_above_really_carry_a_sentinel() -> None:
    """Precondition for the test above. Each failure would leak if its text were shown."""
    frame = pl.read_csv(CANARY_FIXTURE, infer_schema=False).rename({"pan": "c2"})
    with pytest.raises(pl.exceptions.PolarsError) as caught:
        frame.select(strict_cast_in_the_pass(None, None, None).fail)  # type: ignore[arg-type]
    assert find_sentinels([str(caught.value)]) == [("text", "pan")]
    with pytest.raises(ValueError, match="could not build") as raised:
        raises_while_building(None, None, None)
    assert len(find_sentinels([str(raised.value)])) == len(SENTINELS)
    detail = puts_a_value_in_its_finding(None, None, None).result.detail  # type: ignore[union-attr]
    assert find_sentinels([json.dumps(detail)]) == [("text", "pan")]


# --- slice 3a-1: PII detection reads every sentinel, and none of them leaves ---


def test_detection_ran_over_the_sentinels_and_wrote_counts_only(workdir: Path) -> None:
    assert cli.main(run_args(workdir)) == 0
    out = workdir / "out"
    columns = json.loads((out / "columns.json").read_text())
    classes = {name: meta["pii_class"] for name, meta in columns.items()}
    assert classes == {
        "loan_id": None,
        "customer_name": "name",
        "pan": "pan",
        "mobile": "mobile",
        "email": "email",
        "aadhaar": "aadhaar",  # every cell fails the checksum. The header still says so.
        "loan_amount": None,
        "collector_remarks": "free_text",
        "aadhaar_no": "aadhaar",
        "bank_account_no": "bank_account",
        "ifsc_code": "ifsc",
        "residence_address": "address",
    }
    assert [name for name, meta in columns.items() if meta["pii_cleared"]] == ["loan_amount"]
    remarks = columns["collector_remarks"]["pii_stats"]
    # The scanner found the sentinels inside the remarks. Only the counts are kept.
    assert remarks["spans_mobile"] == 2 and remarks["spans_email"] == 1
    assert remarks["spans_aadhaar"] == 1 and remarks["spans_ifsc"] == 1
    assert remarks["spans_bank_account"] == 1 and remarks["spans_pan"] == 0
    assert columns["aadhaar_no"]["pii_stats"]["cells_damaged"] == 1
    lineage = (out / "lineage.jsonl").read_text()
    assert lineage.count('"step":"detect_pii"') == len(columns) + 1
    assert_no_sentinels([out])


class ScannerThatQuotesTheCell:
    name = "native/v1"

    def scan(self, text: str) -> list:
        raise ValueError(f"could not scan {text!r}")


def test_a_scanner_that_fails_on_a_cell_leaks_nothing(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Design section 10, row 2: the text scanner raises with the cell in its message."""
    from prepgate_engine.pii.step import DetectPiiStep

    pipeline = Pipeline([IngestStep(), DetectPiiStep(ScannerThatQuotesTheCell())])
    assert cli.main(run_args(workdir), pipeline=pipeline) == 1
    captured = capfd.readouterr()
    out = workdir / "out"
    assert "[UNEXPECTED_ERROR] at step detect_pii (ValueError)" in captured.err
    assert sorted(p.name for p in out.iterdir()) == ["lineage.jsonl"]
    assert '"operation":"step_failed"' in (out / "lineage.jsonl").read_text()
    assert_no_sentinels([captured.out, captured.err, out])
    with pytest.raises(ValueError, match="could not scan") as raised:
        ScannerThatQuotesTheCell().scan(SENTINELS["mobile"])
    assert find_sentinels([str(raised.value)])


# --- Slice 5a: the evidence pack (spec AC 14, "the PDF") ---


def _apply_with_pack(
    workdir: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str]:
    """Inspect and Apply on the canary tape with every default, the raw file deleted at
    the end. Returns the pack's extracted text and everything the run printed. The PDF is
    compressed, so its bytes alone hide nothing from a byte search: the text is read."""
    from apply_helpers import KEY_HEX
    from pack_helpers import PACK, pages

    monkeypatch.setenv("PREPGATE_WORKSPACE_KEY_WS_CANARY", KEY_HEX)
    assert cli.main(run_args(workdir, "--dataset-name", "Canary tape", "--synthetic")) == 0
    apply = run_args(workdir)[:-2]
    apply[apply.index("inspect")] = "apply"
    assert cli.main([*apply, "--raw-retention", "delete"]) == 0
    captured = capfd.readouterr()
    text = "\n".join(pages((workdir / "out" / PACK).read_bytes()))
    return text, captured.out + captured.err


def test_the_pack_holds_no_sentinel_in_any_form(
    workdir: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    text, printed = _apply_with_pack(workdir, capfd, monkeypatch)
    assert "Pre-flight check. Not a certification." in text, "the text was read"
    assert not (workdir / "in" / "canary_tape.csv").exists(), "the raw file was deleted"
    assert_no_sentinels([text, printed, workdir / "out" / "evidence_pack.pdf"])
    # Squashed: a sentinel split by a line break or a space in the layout is found too.
    squashed = "".join(text.split()).lower()
    assert not [
        name for name, value in SENTINELS.items() if "".join(value.split()).lower() in squashed
    ]


def test_control_a_sentinel_drawn_into_the_pack_is_found_in_its_text(
    workdir: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from prepgate_engine.pack import build

    monkeypatch.setattr(build, "PRODUCT", "PrepGate " + SENTINELS["pan"])
    text, _ = _apply_with_pack(workdir, capfd, monkeypatch)
    assert find_sentinels([text]) == [("text", "pan")]


# --- Slice 0b-1: the local HTTP API (spec AC 14, "API responses", and AC 24) ---


def test_inspect_and_apply_through_the_http_api_leak_nothing(tmp_path: Path) -> None:
    """The server as its own process, the real CLI as its jobs. Every response body, both
    job.json files and everything the server printed are searched."""
    from serve_helpers import new_run, run_folder, server_process

    home = tmp_path / "home"
    home.mkdir()
    inputs = {"as_of_date": "2026-10-31", "dataset_name": "Canary tape", "synthetic": True}
    with server_process(home) as running:
        client = running.client
        run_id = new_run(home, CANARY_FIXTURE, inputs)
        folder = run_folder(home, run_id)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        assert client.wait_for_job(run_id)["state"] == "done"
        after_inspect = (folder / "job.json").read_bytes()
        assert '"rows": 7' in (folder / "bundle" / "profile.json").read_text(), "cells were read"
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        assert client.wait_for_job(run_id)["state"] == "done"
        assert client.request("POST", f"/runs/{run_id}/cancel").status == 409
        out, err, code = running.stop()
    assert code == 0
    assert list((folder / "raw").iterdir()) == [], "Apply deleted the raw file"
    assert '"event": "job_done"' in err, "the scan below is looking at the server's log"
    assert len(client.seen) > 4
    assert_no_sentinels([*client.seen, after_inspect, folder / "job.json", out, err])


def test_control_a_child_that_prints_every_sentinel_reaches_no_response_or_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """The child's stdout and stderr are read for its failure code only. This child
    prints every sentinel to both, and its failure line carries them too."""
    from prepgate_engine.logging_setup import setup_logging
    from serve_helpers import FAKE_CHILD, in_process, new_run, run_folder

    marks = tmp_path / "marks"
    marks.mkdir()
    monkeypatch.setenv("FAKE_CHILD_DIR", str(marks))
    monkeypatch.setenv("FAKE_CHILD_MODE", "noisy_fail")
    # Precondition: the child really prints them.
    done = subprocess.run(
        [sys.executable, str(FAKE_CHILD)], capture_output=True, text=True, check=False
    )
    assert len(find_sentinels([done.stdout])) == len(SENTINELS)
    assert len(find_sentinels([done.stderr])) >= len(SENTINELS)

    setup_logging()
    home = tmp_path / "home"
    with in_process(home, command=[sys.executable, str(FAKE_CHILD)]) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        record = client.wait_for_job(run_id)
    assert record["error_code"] == "RAW_FILE_CHANGED", "the failure line was read"
    captured = capfd.readouterr()
    assert '"event": "job_failed"' in captured.err
    folder = run_folder(home, run_id)
    # Fix round 1: the failed job's raw file went, recorded beside the run.
    assert (folder / "raw_deletion.json").is_file()
    assert_no_sentinels([*client.seen, folder / "job.json", folder / "raw_deletion.json"])
    assert_no_sentinels([captured.out, captured.err])


# --- Slice 3b-1: the review routes (D64). Typed text is checked before it is stored ---

REVIEW_NAMES = ("customer_name", "loan_amount", "collector_remarks", "aadhaar_no")
REVIEW_NAMES += ("bank_account_no", "ifsc_code", "residence_address")


def test_a_sentinel_typed_into_the_review_is_refused_and_lands_nowhere(tmp_path: Path) -> None:
    """The server as its own process, the real CLI as its jobs. A sentinel ID typed into
    a description or a keep reason through `PUT /review` is refused. It is in no
    response, no log line, no file of the run folder that holds no cells, and no lineage
    line. No column name is in any review response or in the server's log either."""
    from serve_helpers import new_run, run_folder, server_process

    home = tmp_path / "home"
    home.mkdir()
    inputs = {"as_of_date": "2026-10-31", "dataset_name": "Canary tape", "synthetic": True}
    typed = [
        f"Owner said so, call {SENTINELS['mobile']}",
        f"Same as {SENTINELS['pan_spaced']}",
        f"Kept, {SENTINELS['twelve_digit_id_hyphenated']}",
        f"Mail {SENTINELS['email']}",
        f"Aadhaar {SENTINELS['aadhaar_valid']}",
        f"Account {SENTINELS['bank_account_spaced']}",
    ]
    with server_process(home) as running:
        client = running.client
        run_id = new_run(home, CANARY_FIXTURE, inputs)
        folder = run_folder(home, run_id)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        assert client.wait_for_job(run_id)["state"] == "done"
        reviews = [client.request("GET", f"/runs/{run_id}/review")]
        assert reviews[0].status == 200
        decision = [c["position"] for c in reviews[0].json["columns"] if c["pii_class"]]
        for text in typed:
            for field in ("description", "keep_reason"):
                draft = {"position": decision[0], field: text}
                if field == "keep_reason":
                    draft["masking_action"] = "keep"
                body = json.dumps({"schema": 1, "columns": [draft]}).encode()
                reply = client.request("PUT", f"/runs/{run_id}/review", body=body)
                assert reply.status == 422, reply.body
                code = "DESCRIPTION_HAS_PII" if field == "description" else "KEEP_REASON_HAS_PII"
                assert reply.json["problems"][0]["code"] == code
                reviews.append(reply)
        assert not (folder / "reviewed_columns.json").exists(), "nothing was stored"
        good = {"position": decision[0], "masking_action": "redact", "description": "Checked"}
        body = json.dumps({"schema": 1, "columns": [good]}).encode()
        reviews.append(client.request("PUT", f"/runs/{run_id}/review", body=body))
        assert reviews[-1].status == 200
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        assert client.wait_for_job(run_id)["state"] == "done"
        reviews.append(client.request("GET", f"/runs/{run_id}/review"))
        out, err, code = running.stop()
    assert code == 0
    assert '"event": "review_saved"' in err, "the scan below is looking at the server's log"
    bundle = folder / "bundle"
    cell_free = [
        folder / "reviewed_columns.json",
        folder / "job.json",
        bundle / "lineage.jsonl",
        bundle / "columns.json",
        bundle / "manifest.json",
    ]
    assert_no_sentinels([*client.seen, out, err, *cell_free])
    for text in typed:
        assert all(text not in part.decode("latin-1") for part in client.seen)
    for name in REVIEW_NAMES:
        assert all(name.encode() not in reply.body for reply in reviews), name
        assert name not in err, name


def test_control_the_review_search_finds_a_name_and_a_sentinel_where_they_are(
    tmp_path: Path,
) -> None:
    """The control of the test above: the names are in the run's columns.json, and a
    sentinel typed into a stored file is found by the same search."""
    stored = tmp_path / "reviewed_columns.json"
    stored.write_text(json.dumps({"x": {"description": SENTINELS["mobile"]}}), encoding="utf-8")
    assert find_sentinels([stored])
    names = CANARY_FIXTURE.read_text(encoding="utf-8").splitlines()[0]
    assert all(name in names for name in REVIEW_NAMES)
