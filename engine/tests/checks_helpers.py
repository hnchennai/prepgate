# SPDX-License-Identifier: Apache-2.0
"""Shared builders for the check tests. Every value in a test file is made up."""

import json
from datetime import date
from pathlib import Path

from helpers import AS_OF, REPO_CONFIG, ingest_context, read_manifest
from prepgate_engine.checks import CheckRun, Finding, run_checks
from prepgate_engine.context import RunContext
from prepgate_engine.ingest.step import IngestStep, cell_kinds, ingest_report
from prepgate_engine.profile.step import ProfileStep
from prepgate_engine.run_inputs import RunInputs, parse_as_of
from test_roles import TRUE_ROLE, true_roles


def tape(headers: list[str], rows: list[list[str]]) -> bytes:
    lines = [",".join(headers), *(",".join(row) for row in rows)]
    return ("\n".join(lines) + "\n").encode("utf-8")


def profiled(
    work: Path,
    source: Path | bytes,
    *,
    inputs: RunInputs | None = None,
    config_dir: Path = REPO_CONFIG,
) -> RunContext:
    """Ingest and profile, as Inspect does before the checks."""
    ctx = ingest_context(work, source, inputs=inputs, config_dir=config_dir)
    IngestStep().run(ctx)
    ProfileStep().run(ctx)
    return ctx


def checked(
    work: Path,
    source: Path | bytes,
    *,
    roles: dict[str, str] | None = None,
    outcome: str | None = None,
    meaning: str | None = "converted",
    as_of: date | None = AS_OF,
    config_dir: Path = REPO_CONFIG,
    stage: str = "inspect",
    cleared: tuple[str, ...] = (),
) -> CheckRun:
    """Run every check on a small file. `roles` are confirmed roles, by column name.

    `cleared` names columns to treat as cleared by PII detection. Nothing in the engine
    clears a column yet, so a test sets the flag itself, in memory.
    """
    inputs = RunInputs(
        as_of_date=AS_OF,
        outcome_column=outcome,
        outcome_meaning=meaning if outcome is not None else None,
    )
    ctx = profiled(work, source, inputs=inputs, config_dir=config_dir)
    for name, role in (roles or {}).items():
        ctx.columns[name].role = role
    for name in cleared:
        ctx.columns[name].pii_cleared = True
    if as_of is None:
        ctx.run_inputs = RunInputs()
    assert ctx.frame is not None
    return run_checks(
        ctx.frame,
        ctx.columns,
        ctx.config,
        ctx.run_inputs,
        stage,
        report=ingest_report(ctx),
        kinds=cell_kinds(ctx),
        all_rows=True,
    )


def found(run: CheckRun, check_id: str, column: str | None = None) -> Finding:
    """The one finding of a check, or its finding for one column."""
    hits = [
        finding
        for finding in run.findings
        if finding.entry.id == check_id
        and (column is None or column in [ref.name for ref in finding.columns])
    ]
    assert len(hits) == 1, f"{len(hits)} findings of {check_id}"
    return hits[0]


def tally(run: CheckRun, check_id: str, column: str | None = None) -> tuple:
    result = found(run, check_id, column).result
    return result.status, result.count, result.denominator, result.rows


def manifest_inputs(manifest: dict) -> RunInputs:
    facts = manifest["file"]
    outcome = facts["outcome"] or {}
    return RunInputs(
        as_of_date=parse_as_of(facts["as_of_date"]),
        sheet_name=facts["sheet"],
        outcome_column=outcome.get("column"),
        outcome_meaning=outcome.get("meaning"),
    )


def reviewed_from_manifest(manifest: dict, names: list[str]) -> dict[str, dict[str, str | None]]:
    """A reviewed columns file made from the manifest's true roles.

    The generator names its roles in its own words. `TRUE_ROLE` of the role tests maps
    them to the dictionary's ids. A column whose true role has no dictionary role, or
    could be one of two, gets no confirmed role.
    """
    assert TRUE_ROLE
    reviewed: dict[str, dict[str, str | None]] = {}
    for truth in manifest["columns"]:
        choices = true_roles(truth["role"])
        reviewed[names[truth["position"] - 1]] = {
            "role": next(iter(choices)) if len(choices) == 1 else None
        }
    return reviewed


def checked_against_manifest(
    work: Path, source: Path, *, clear_coverage_date: bool = True
) -> tuple[dict, CheckRun, RunContext]:
    """Run the checks on a generator fixture, with its true roles as confirmed roles.

    The manifest gives TIM-003 its full finding, months in the span included. The engine
    writes that only for a cleared column, so the comparison marks the coverage date
    column as cleared, in memory. Nothing else reads the flag.
    """
    manifest = read_manifest(source)
    ctx = profiled(work, source, inputs=manifest_inputs(manifest))
    assert ctx.frame is not None
    reviewed = reviewed_from_manifest(manifest, ctx.frame.columns)
    for name, entry in reviewed.items():
        ctx.columns[name].role = entry["role"]
        if entry["role"] == "disbursal_date" and clear_coverage_date:
            ctx.columns[name].pii_cleared = True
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
    return manifest, run, ctx


def manifest_rows(source: Path, manifest: dict, check_id: str, positions: list[int]) -> set[int]:
    """The rows the generator planted for one check and target. None of them is a value."""
    side: dict[str, list[int]] = {}
    for item in manifest["side_files"]:
        if item["name"].endswith(".rows.jsonl"):
            for line in source.with_name(item["name"]).read_text(encoding="utf-8").splitlines():
                record = json.loads(line)
                side[record["key"]] = record["rows"]
    rows: set[int] = set()
    for defect in manifest["defects"]:
        if defect["check_id"] != check_id or defect["positions"] != positions:
            continue
        ref = defect["rows"]
        if ref is not None:
            rows.update(ref["values"] if ref["kind"] == "list" else side[ref["key"]])
    return rows
