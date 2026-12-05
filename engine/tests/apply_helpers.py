# SPDX-License-Identifier: Apache-2.0
"""Shared pieces of the Apply tests (slice 3a-2). Synthetic data only."""

import io
import json
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import polars as pl
import pytest

from helpers import REPO_CONFIG, ingest_context, read_manifest
from prepgate_engine import cli
from prepgate_engine.ingest.step import IngestStep
from prepgate_engine.pipeline import Pipeline
from prepgate_engine.run_inputs import RunInputs, parse_as_of

# Made-up workspace keys. Never a real one: the secret store makes its own.
KEY_HEX = "8f3a1c5e7b9d2046a1c3e5f708192a3b4c5d6e7f8091a2b3c4d5e6f70f1e2d3c"
OTHER_KEY_HEX = "0f1e2d3c4b5a69788796a5b4c3d2e1f00112233445566778899aabbccddeeff0"
WORKSPACE = "ws-apply"
APPLY_FILES = [
    "columns.json",
    "dataset.parquet",
    # Slice 5a: the evidence pack.
    "evidence_pack.pdf",
    "findings.json",
    "findings_after.json",
    "findings_before.json",
    "lineage.jsonl",
    "manifest.json",
    "masked.csv",
    "profile.json",
    "run_inputs.json",
    # Slice 4a: the score step writes readiness per use case.
    "scores.json",
]
TOKEN = r"[A-Z]{3}_(?:INVALID_)?[a-z2-7]{12}"
type Edit = Callable[[dict[str, dict]], None]


@dataclass
class Done:
    out: Path
    code: int
    stdout: str
    stderr: str

    def json(self, name: str) -> dict:
        return json.loads((self.out / name).read_text(encoding="utf-8"))

    @property
    def columns(self) -> dict[str, dict]:
        return self.json("columns.json")

    @property
    def events(self) -> list[dict]:
        lines = (self.out / "lineage.jsonl").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    @property
    def apply_events(self) -> list[dict]:
        events = self.events
        start = max(
            i
            for i, e in enumerate(events)
            if e["operation"] == "phase_started" and e["parameters"]["phase"] == "apply"
        )
        return events[start:]

    def masked(self, separator: str = ",") -> pl.DataFrame:
        """The masked export as text cells, header row as the column names."""
        path = self.out / "masked.csv"
        if path.exists():
            return pl.read_csv(path, infer_schema=False, separator=separator)
        from python_calamine import CalamineWorkbook

        rows = CalamineWorkbook.from_path(self.out / "masked.xlsx").get_sheet_by_index(0)
        grid = rows.to_python(skip_empty_area=False)
        head, body = grid[0], grid[1:]
        return pl.DataFrame(
            {
                str(name): [None if row[i] == "" else str(row[i]) for row in body]
                for i, name in enumerate(head)
            },
            schema={str(name): pl.String for name in head},
        )

    def dataset(self) -> pl.DataFrame:
        return pl.read_parquet(self.out / "dataset.parquet")


def set_key(monkeypatch: pytest.MonkeyPatch, key_hex: str = KEY_HEX, ws: str = WORKSPACE) -> None:
    monkeypatch.setenv("PREPGATE_WORKSPACE_KEY_" + ws.upper().replace("-", "_"), key_hex)


def source_args(source: Path) -> list[str]:
    """The Inspect flags a generator fixture needs, from its manifest."""
    manifest = source.with_suffix(".manifest.json")
    if not manifest.exists():
        return ["--as-of", "2026-10-31"]
    facts = read_manifest(source)["file"]
    arguments = ["--as-of", facts["as_of_date"]]
    if facts["sheet"]:
        arguments += ["--sheet", facts["sheet"]]
    if facts["outcome"]:
        arguments += ["--outcome", facts["outcome"]["column"]]
        arguments += ["--outcome-meaning", facts["outcome"]["meaning"]]
    return arguments


def inspect(source: Path, out: Path, ws: str = WORKSPACE, config: Path = REPO_CONFIG) -> None:
    arguments = [
        "run",
        *("--input", str(source), "--out", str(out), "--config", str(config)),
        *("--phase", "inspect", "--workspace", ws),
        *source_args(source),
    ]
    assert cli.main(arguments) == 0


def apply(
    source: Path,
    out: Path,
    capfd: pytest.CaptureFixture[str],
    *,
    edit: Edit | None = None,
    ws: str = WORKSPACE,
    config: Path = REPO_CONFIG,
    pipeline: Pipeline | None = None,
) -> Done:
    """Apply onto a finished Inspect. `edit` changes a copy of `columns.json`, as a
    person would on the review screen, and that copy is passed with `--columns`."""
    arguments = [
        "run",
        *("--input", str(source), "--out", str(out), "--config", str(config)),
        *("--phase", "apply", "--workspace", ws),
    ]
    if edit is not None:
        columns = json.loads((out / "columns.json").read_text(encoding="utf-8"))
        edit(columns)
        reviewed = out.parent / f"reviewed-{out.name}.json"
        reviewed.write_text(json.dumps(columns), encoding="utf-8")
        arguments += ["--columns", str(reviewed)]
    capfd.readouterr()
    code = cli.main(arguments, pipeline=pipeline)
    captured = capfd.readouterr()
    return Done(out, code, captured.out, captured.err)


def run_both(
    source: Path,
    work: Path,
    capfd: pytest.CaptureFixture[str],
    *,
    edit: Edit | None = None,
    ws: str = WORKSPACE,
    config: Path = REPO_CONFIG,
    pipeline: Pipeline | None = None,
) -> Done:
    out = work / "out"
    inspect(source, out, ws, config)
    return apply(source, out, capfd, edit=edit, ws=ws, config=config, pipeline=pipeline)


def write_tape(folder: Path, text: str, name: str = "tape.csv") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(text.encode("utf-8"))
    return path


def ingested(path: Path, work: Path, like: Path | None = None) -> pl.DataFrame:
    """The frame ingest makes of a file. `like` is the upload whose run inputs to use."""
    manifest = (like or path).with_suffix(".manifest.json")
    inputs = RunInputs(as_of_date=parse_as_of("2026-10-31"))
    if manifest.exists():
        facts = read_manifest(like or path)["file"]
        sheet = facts["sheet"] if path.suffix == ".xlsx" and like is None else None
        inputs = RunInputs(as_of_date=parse_as_of(facts["as_of_date"]), sheet_name=sheet)
    ctx = ingest_context(work, path, inputs=inputs)
    Pipeline([IngestStep()]).run(ctx)
    assert ctx.frame is not None
    return ctx.frame


def every_text(done: Done) -> str:
    """Every character the run wrote, with compressed files opened up: the bundle files,
    the strings inside the Parquet file and the workbook, standard output and the log."""
    parts = [done.stdout, done.stderr]
    for path in sorted(p for p in done.out.rglob("*") if p.is_file()):
        data = path.read_bytes()
        parts.append(data.decode("latin-1"))
        if path.suffix == ".parquet":
            frame = pl.read_parquet(path)
            parts.append("\n".join(frame.columns))
            parts.extend(
                "\n".join(cell for cell in frame.get_column(name).to_list() if cell is not None)
                for name in frame.columns
            )
        elif path.suffix == ".xlsx":
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                parts.extend(archive.read(member).decode("utf-8") for member in archive.namelist())
    return "\n".join(parts)
