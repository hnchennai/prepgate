# SPDX-License-Identifier: Apache-2.0
"""The Inspect CLI end to end: run inputs, sheet choice, outputs, refusals, Apply re-read.

Spec AC 1, 2, 3 (engine side), scenario 9, and criteria B, I and J of slice 2a-i.
Inline tapes are made up. Larger ones come from the synthetic generator.
"""

import hashlib
import io
import json
import struct
import zipfile
from pathlib import Path

import pytest
import xlsxwriter

from helpers import REPO_CONFIG, config_with
from prepgate_engine import cli
from prepgate_engine.lineage import verify_chain
from prepgate_engine.settings import INGEST_FILE

TAPE = (
    b"loan_id,pan,amount,converted_flag\n"
    b"L-1,MARKERPAN1,100,Y\nL-2,MARKERPAN2,250,N\nL-3,MARKERPAN3,75,Y\n"
)
OWNER = "MARKER-OWNER Asha Rao"
DATASET = "MARKER-DATASET October book"


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "tape.csv").write_bytes(TAPE)
    return tmp_path


def args(workdir: Path, *extra: str, phase: str = "inspect", name: str = "tape.csv",
         config: Path = REPO_CONFIG, as_of: str | None = "2026-10-31") -> list[str]:  # fmt: skip
    base = [
        "run",
        *("--input", str(workdir / "in" / name)),
        *("--out", str(workdir / "out")),
        *("--config", str(config)),
        *("--phase", phase),
        *("--workspace", "ws-test"),
    ]
    if as_of is not None and phase == "inspect":
        base += ["--as-of", as_of]
    return [*base, *extra]


def bundle(workdir: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted((workdir / "out").iterdir())}


def left_in_out(workdir: Path) -> list[str]:
    out = workdir / "out"
    return sorted(path.name for path in out.iterdir()) if out.exists() else []


def last_error(capfd: pytest.CaptureFixture[str]) -> str:
    return capfd.readouterr().err.splitlines()[-1]


def workbook(sheets: tuple[str, ...]) -> bytes:
    buffer = io.BytesIO()
    book = xlsxwriter.Workbook(buffer, {"in_memory": True})
    for number, name in enumerate(sheets, start=1):
        sheet = book.add_worksheet(name)
        for column, header in enumerate(("loan_id", "amount", "note")):
            sheet.write_string(0, column, header)
        sheet.write_string(1, 0, f"S{number}-1")
        sheet.write_number(1, 1, 100 * number)
        sheet.write_string(1, 2, "x")
    book.close()
    return buffer.getvalue()


def ole2(names: list[str]) -> bytes:
    """A minimal OLE2 compound file. See test_ingest_sniff.py for the layout."""
    header = bytearray(512)
    header[0:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    struct.pack_into("<H", header, 30, 9)
    directory = bytearray()
    for name in names:
        entry = bytearray(128)
        encoded = (name + "\x00").encode("utf-16-le")
        entry[0 : len(encoded)] = encoded
        struct.pack_into("<H", entry, 64, len(encoded))
        directory += entry
    return bytes(header) + bytes(directory) + bytes(512 - len(directory) % 512)


# --- a good run ---


def test_inspect_writes_profile_columns_run_inputs_lineage_and_manifest(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(
        args(
            workdir,
            *("--outcome", "converted_flag", "--outcome-meaning", "converted"),
            *("--dataset-name", DATASET, "--source-system", "LMS", "--owner", OWNER),
            *("--use-case", "credit_model", "--use-case", "collections_bot"),
        )
    )
    captured = capfd.readouterr()
    assert code == 0, captured.err
    files = bundle(workdir)
    assert sorted(files) == [
        "columns.json",
        "findings.json",
        "lineage.jsonl",
        "manifest.json",
        "profile.json",
        "run_inputs.json",
    ]
    result = json.loads(captured.out)
    assert (result["profile"], result["columns"], result["run_inputs"], result["findings"]) == (
        "profile.json",
        "columns.json",
        "run_inputs.json",
        "findings.json",
    )
    assert captured.out.count("\n") == 1, "one result line and nothing else on stdout"

    columns = json.loads(files["columns.json"])
    assert list(columns) == ["amount", "converted_flag", "loan_id", "pan"]
    pan = columns["pan"]
    assert pan["role"] is None, "nothing is confirmed in this slice"
    assert pan["role_suggestion"]["role"] == "pan"
    assert pan["pii_cleared"] is False and pan["position"] == 2
    assert pan["masking_action"] is None and pan["pii_class"] is None
    assert columns["converted_flag"]["outcome"] is True
    assert [name for name, meta in columns.items() if meta["outcome"]] == ["converted_flag"]

    inputs = json.loads(files["run_inputs.json"])
    assert inputs == {
        "as_of_date": "2026-10-31",
        "sheet_name": None,
        "sheet_index": None,
        "outcome_column": "converted_flag",
        "outcome_meaning": "converted",
        "dataset_name": DATASET,
        "source_system": "LMS",
        "owner": OWNER,
        "use_cases": ["credit_model", "collections_bot"],
        "delimiter": None,
        "header_row": None,
        # Slice 5a: optional dataset metadata for the evidence pack, not given here.
        "purpose": None,
        "retention": None,
        "synthetic": False,
    }
    manifest = json.loads(files["manifest.json"])
    assert sorted(manifest["files"]) == [
        "columns.json",
        "findings.json",
        "lineage.jsonl",
        "profile.json",
        "run_inputs.json",
    ]
    assert manifest["files"]["profile.json"]["sha256"] == (
        hashlib.sha256(files["profile.json"]).hexdigest()
    )
    assert cli.main(["verify-lineage", str(workdir / "out" / "lineage.jsonl")]) == 0

    # What a person typed is in run_inputs.json only. Cell values are nowhere.
    elsewhere = (
        captured.out
        + captured.err
        + "".join(data.decode() for name, data in files.items() if name != "run_inputs.json")
    )
    assert "MARKER-OWNER" not in elsewhere and "MARKER-DATASET" not in elsewhere
    everything = elsewhere + files["run_inputs.json"].decode()
    assert "MARKERPAN" not in everything
    assert "tape.csv" not in everything


def test_run_inputs_can_come_from_one_json_file(workdir: Path) -> None:
    given = {
        "as_of_date": "2026-10-31",
        "outcome_column": "converted_flag",
        "outcome_meaning": "churned",
        "owner": OWNER,
        "use_cases": ["rag_llm"],
    }
    path = workdir / "inputs.json"
    path.write_text(json.dumps(given))
    assert cli.main(args(workdir, "--inputs", str(path), as_of=None)) == 0
    saved = json.loads(bundle(workdir)["run_inputs.json"])
    assert {key: saved[key] for key in given} == given


def test_two_inspect_runs_give_byte_identical_profile_and_columns(
    ci_dir: Path, tmp_path: Path
) -> None:
    """Criterion I. Same file, same config: the same bytes. Run ids and clocks stay out."""
    outputs = []
    for attempt in ("first", "second"):
        work = tmp_path / attempt
        (work / "in").mkdir(parents=True)
        (work / "in" / "defects_2k.csv").write_bytes((ci_dir / "defects_2k.csv").read_bytes())
        extra = ("--outcome", "Converted Flag", "--outcome-meaning", "converted")
        assert cli.main(args(work, *extra, name="defects_2k.csv")) == 0
        outputs.append(bundle(work))
    for name in ("profile.json", "columns.json", "run_inputs.json"):
        assert outputs[0][name] == outputs[1][name], name
    assert outputs[0]["lineage.jsonl"] != outputs[1]["lineage.jsonl"], "run ids differ there"


# --- refusals of run inputs ---


@pytest.mark.parametrize("as_of", [None, "31-10-2026", "2026-13-01", "MARKER-TYPED-TEXT", ""])
def test_inspect_needs_a_real_as_of_date_and_never_echoes_what_was_typed(
    workdir: Path, capfd: pytest.CaptureFixture[str], as_of: str | None
) -> None:
    extra = () if as_of is None else ("--as-of", as_of)
    assert cli.main(args(workdir, *extra, as_of=None)) == 1
    captured = capfd.readouterr()
    assert "[AS_OF_DATE_INVALID]" in captured.err.splitlines()[-1]
    assert "MARKER" not in captured.err and captured.out == ""
    assert not (workdir / "out").exists(), "a refused run creates nothing"


@pytest.mark.parametrize(
    "extra",
    [
        ("--owner", "x" * 121),
        ("--dataset-name", "two\nlines"),
        ("--use-case", "MARKER-USE-CASE"),
        ("--outcome", "converted_flag"),  # a column with no meaning
        ("--outcome-meaning", "converted"),  # a meaning with no column
        ("--outcome", "converted_flag", "--outcome-meaning", "MARKER-MEANING"),
        ("--sheet", "a", "--sheet-index", "1"),
        ("--sheet-index", "0"),
        ("--delimiter", "MARKER-DELIMITER"),
        ("--header-row", "0"),
    ],
)
def test_a_bad_run_input_is_refused_before_anything_is_created(
    workdir: Path, capfd: pytest.CaptureFixture[str], extra: tuple[str, ...]
) -> None:
    assert cli.main(args(workdir, *extra)) in (1, 2)
    captured = capfd.readouterr()
    assert "[RUN_INPUT_INVALID]" in captured.err or "[USAGE]" in captured.err
    assert "MARKER" not in captured.err and "xxxx" not in captured.err
    assert not (workdir / "out").exists()


def test_inputs_file_with_an_unknown_key_or_bad_json_is_refused(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    path = workdir / "inputs.json"
    for text in ('{"as_of_date": "2026-10-31", "MARKER_KEY": 1}', "not json MARKER", "[1, 2]"):
        path.write_text(text)
        assert cli.main(args(workdir, "--inputs", str(path), as_of=None)) == 1
        captured = capfd.readouterr()
        assert "[RUN_INPUT_INVALID]" in captured.err.splitlines()[-1]
        assert "MARKER" not in captured.err
    assert cli.main(args(workdir, "--inputs", str(path), "--owner", "x")) == 1
    assert "[RUN_INPUT_INVALID]" in last_error(capfd), "the file or the flags, not both"
    assert cli.main(args(workdir, "--inputs", str(workdir / "none.json"), as_of=None)) == 1
    assert "[RUN_INPUT_INVALID]" in last_error(capfd)


def test_inputs_file_nested_too_deep_is_refused_as_a_bad_run_input(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Fix round 1, N1. Deep nesting makes the JSON reader raise RecursionError."""
    path = workdir / "inputs.json"
    path.write_text("[" * 30000 + "]" * 30000)
    assert cli.main(args(workdir, "--inputs", str(path), as_of=None)) == 1
    assert "[RUN_INPUT_INVALID]" in last_error(capfd)
    assert not (workdir / "out").exists()


def test_unknown_outcome_column_fails_the_run_and_is_not_echoed(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    extra = ("--outcome", "MARKER-NO-SUCH-COLUMN", "--outcome-meaning", "converted")
    assert cli.main(args(workdir, *extra)) == 1
    captured = capfd.readouterr()
    assert "[OUTCOME_COLUMN_NOT_FOUND]" in captured.err.splitlines()[-1]
    assert captured.err.splitlines()[-1].endswith("Nothing was stored.")
    assert left_in_out(workdir) == [], "a refused file leaves the output folder empty"
    assert "MARKER" not in captured.err + captured.out
    assert json.loads(captured.out) == {
        "status": "refused",
        "code": "OUTCOME_COLUMN_NOT_FOUND",
        "phase": "inspect",
    }


# --- sheets, and files that are refused (spec AC 2, scenario 9) ---


def test_multi_sheet_workbook_is_refused_without_a_choice_and_loads_with_one(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (workdir / "in" / "book.xlsx").write_bytes(workbook(("first", "second")))
    assert cli.main(args(workdir, name="book.xlsx")) == 1
    error = last_error(capfd)
    assert "[SHEET_CHOICE_REQUIRED]" in error and "2 worksheets" in error
    assert left_in_out(workdir) == []

    assert cli.main(["sheets", "--input", str(workdir / "in" / "book.xlsx"),
                     "--config", str(REPO_CONFIG)]) == 0  # fmt: skip
    listed = json.loads(capfd.readouterr().out)
    assert listed == {
        "format": "xlsx",
        "sheets": [
            {"index": 1, "name": "first", "name_shown": True, "visible": True},
            {"index": 2, "name": "second", "name_shown": True, "visible": True},
        ],
    }

    by_name = workdir / "by-name"
    (by_name / "in").mkdir(parents=True)
    (by_name / "in" / "book.xlsx").write_bytes(workbook(("first", "second")))
    assert cli.main(args(by_name, "--sheet", "second", name="book.xlsx")) == 0
    profile = json.loads(bundle(by_name)["profile.json"])
    assert (profile["file"]["sheet_index"], profile["file"]["other_sheets"]) == (2, 1)
    assert json.loads(bundle(by_name)["run_inputs.json"])["sheet_name"] == "second"

    by_index = workdir / "by-index"
    (by_index / "in").mkdir(parents=True)
    (by_index / "in" / "book.xlsx").write_bytes(workbook(("first", "second")))
    assert cli.main(args(by_index, "--sheet-index", "1", name="book.xlsx")) == 0
    assert json.loads(bundle(by_index)["profile.json"])["file"]["sheet_index"] == 1


def test_sheets_command_lists_worksheets_with_safe_names(
    workdir: Path, ci_dir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    def sheets(path: Path) -> dict:
        assert cli.main(["sheets", "--input", str(path), "--config", str(REPO_CONFIG)]) == 0
        return json.loads(capfd.readouterr().out)

    assert [s["name"] for s in sheets(ci_dir / "messy_layout.xlsx")["sheets"]] == [
        "loan_tape",
        "Notes",
    ]
    assert sheets(workdir / "in" / "tape.csv") == {"format": "csv", "sheets": []}
    unsafe = workdir / "in" / "unsafe.xlsx"
    unsafe.write_bytes(workbook(("9000000001", "ok")))
    assert sheets(unsafe)["sheets"][0] == {
        "index": 1,
        "name": "sheet_1",
        "name_shown": False,
        "visible": True,
    }
    assert cli.main(["sheets", "--input", str(workdir / "nope.xlsx"),
                     "--config", str(REPO_CONFIG)]) == 1  # fmt: skip
    assert "[INPUT_NOT_FOUND]" in last_error(capfd)


def xlsm() -> bytes:
    buffer = io.BytesIO(workbook(("loans",)))
    with zipfile.ZipFile(buffer, "a") as archive:
        archive.writestr("xl/vbaProject.bin", b"\x00")
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [
        (
            "locked.xlsx",
            ole2(["Root Entry", "EncryptedPackage", "EncryptionInfo"]),
            "WORKBOOK_ENCRYPTED",
        ),
        ("old.xls", ole2(["Root Entry", "Workbook"]), "UNSUPPORTED_FILE_TYPE"),
        ("macros.xlsm", xlsm(), "UNSUPPORTED_FILE_TYPE"),
        ("wide.csv", "x,y\n1,2\n".encode("utf-16"), "ENCODING_UNSUPPORTED"),
        ("empty.csv", b"", "FILE_EMPTY"),
        ("headerless.csv", b"L-1,250000,27-11-2026\nL-2,125000,28-11-2026\n", "HEADER_NOT_FOUND"),
    ],
)
def test_a_file_that_cannot_be_read_is_refused_with_a_fixed_message(
    workdir: Path, capfd: pytest.CaptureFixture[str], name: str, content: bytes, code: str
) -> None:
    (workdir / "in" / name).write_bytes(content)
    assert cli.main(args(workdir, name=name)) == 1
    captured = capfd.readouterr()
    last = captured.err.splitlines()[-1]
    assert f"[{code}]" in last and last.endswith("Nothing was stored.")
    assert json.loads(captured.out) == {"status": "refused", "code": code, "phase": "inspect"}
    assert captured.out.count("\n") == 1, "one result line and nothing else on stdout"
    assert left_in_out(workdir) == [], "nothing was stored: not even a lineage file"
    logged = [json.loads(line) for line in captured.err.splitlines() if line.startswith("{")]
    assert [entry["code"] for entry in logged if entry["event"] == "file_refused"] == [code]


def test_a_refused_file_leaves_the_folder_as_it_was_and_a_second_run_into_it_works(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Fix round 1, S1. "Nothing was stored" is now true of the output folder too."""
    headerless = b"Asha Rao,Pune,Maharashtra\nRavi Iyer,Chennai,Tamil Nadu\n"
    (workdir / "in" / "names.csv").write_bytes(headerless)
    assert cli.main(args(workdir, name="names.csv")) == 1
    assert not (workdir / "out").exists(), "the folder the run made is gone again"

    (workdir / "out").mkdir()
    assert cli.main(args(workdir, name="names.csv")) == 1
    assert (workdir / "out").is_dir() and left_in_out(workdir) == [], (
        "a folder that was there stays"
    )
    capfd.readouterr()

    assert cli.main(args(workdir)) == 0, "the same folder takes a good run afterwards"
    assert json.loads(capfd.readouterr().out)["status"] == "ok"
    assert "profile.json" in bundle(workdir)
    assert verify_chain(workdir / "out" / "lineage.jsonl").ok
    operations = [json.loads(line)["operation"] for line in
                  bundle(workdir)["lineage.jsonl"].decode().splitlines()]  # fmt: skip
    assert "step_failed" not in operations, "nothing of the refused run is in the new log"


def test_a_failure_that_is_not_a_refused_file_keeps_its_lineage_record(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Fix round 1, S1, the other half: any other failure is recorded as before."""
    from prepgate_engine.context import Phase, RunContext
    from prepgate_engine.ingest.step import IngestStep
    from prepgate_engine.pipeline import Pipeline

    class Breaks:
        name = "profile"
        phase = Phase.INSPECT

        def run(self, ctx: RunContext) -> RunContext:
            raise ValueError("MARKER-IN-MESSAGE")

    assert cli.main(args(workdir), pipeline=Pipeline([IngestStep(), Breaks()])) == 1
    captured = capfd.readouterr()
    assert captured.out == "", "no result line: the run was not refused, it failed"
    assert left_in_out(workdir) == ["lineage.jsonl"], "the record stays, with no manifest"
    events = [json.loads(line) for line in bundle(workdir)["lineage.jsonl"].decode().splitlines()]
    assert events[-1]["operation"] == "step_failed"
    assert events[-1]["parameters"] == {"code": "UNEXPECTED_ERROR", "exc_type": "ValueError"}
    assert "MARKER" not in captured.err + bundle(workdir)["lineage.jsonl"].decode()


def test_file_over_the_size_cap_is_refused_with_its_size_and_the_limit(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Scenario 9 with small numbers: a 3 MB file against a 1 MB cap."""
    config = config_with(workdir, {INGEST_FILE: [("max_bytes: 52428800", "max_bytes: 1048576")]})
    (workdir / "in" / "big.csv").write_bytes(b"a,b\n" + b"1,2\n" * (3 * 1024 * 256))
    assert cli.main(args(workdir, name="big.csv", config=config)) == 1
    last = last_error(capfd)
    assert "[FILE_TOO_LARGE]" in last
    assert last.endswith("This file is 4 MB. The limit is 1 MB. Nothing was stored.")


# --- Apply reads the raw file itself ---


def test_apply_reads_the_raw_file_again_with_the_inputs_inspect_saved(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (workdir / "in" / "book.xlsx").write_bytes(workbook(("first", "second")))
    assert cli.main(args(workdir, "--sheet", "second", name="book.xlsx")) == 0
    inspect_files = bundle(workdir)
    assert cli.main(args(workdir, phase="apply", name="book.xlsx")) == 0
    capfd.readouterr()
    files = bundle(workdir)
    events = [json.loads(line) for line in files["lineage.jsonl"].decode().splitlines()]
    apply_events = events[len(inspect_files["lineage.jsonl"].decode().splitlines()) :]
    # Changed in slice 3a-2: Apply no longer stops after reading the file. It still
    # starts by reading it again, exactly as Inspect did.
    assert [e["operation"] for e in apply_events][:6] == [
        "phase_started",
        "file_loaded",
        "preamble_rows_left_out",
        "column_loaded",
        "column_loaded",
        "column_loaded",
    ]
    assert apply_events[1]["parameters"]["sheet_index"] == 2, "the saved sheet choice was used"
    assert apply_events[-1]["operation"] == "phase_completed"
    assert apply_events[-1]["parameters"]["steps"][:2] == ["ingest", "detect_pii"]
    for name in ("profile.json", "findings.json", "run_inputs.json"):
        assert files[name] == inspect_files[name], "Apply edits nothing Inspect wrote"
    # The final `columns.json` replaces the draft. The new files hold masked cells and
    # counts: the masked export in the upload's format, the dataset, two findings files,
    # and since slice 4a the readiness scores.
    assert set(files) - set(inspect_files) == {
        "dataset.parquet",
        "masked.xlsx",
        "findings_before.json",
        "findings_after.json",
        "scores.json",
        # Slice 5a: the evidence pack.
        "evidence_pack.pdf",
    }
    assert verify_chain(workdir / "out" / "lineage.jsonl").ok
    assert cli.main(["verify-lineage", str(workdir / "out" / "lineage.jsonl")]) == 0


def test_apply_takes_no_run_inputs_and_refuses_changed_ones(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(args(workdir)) == 0
    before = bundle(workdir)
    assert cli.main(args(workdir, "--owner", "someone", phase="apply")) == 1
    assert "[RUN_INPUT_INVALID]" in last_error(capfd)
    assert bundle(workdir) == before

    saved = workdir / "out" / "run_inputs.json"
    saved.write_text(saved.read_text().replace("2026-10-31", "2025-10-31"))
    assert cli.main(args(workdir, phase="apply")) == 1
    assert "[APPLY_INPUTS_CHANGED]" in last_error(capfd)
    saved.unlink()
    assert cli.main(args(workdir, phase="apply")) == 1
    assert "[APPLY_INPUTS_CHANGED]" in last_error(capfd)
