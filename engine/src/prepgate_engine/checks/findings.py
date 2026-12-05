# SPDX-License-Identifier: Apache-2.0
"""`findings.json`: what the checks found, written the same way every time.

A finding is counts, row numbers, column names and words written in config or in code.
The writer holds every finding against that rule before anything is written, so a new
field that carries a value cannot slip in unnoticed:
- the keys of a finding are a fixed set;
- a column name must be a name of the frame, which ingest made safe;
- `detail` holds whole numbers, yes or no, lists of whole numbers, and role ids. No
  other text and no decimal number, so no statistic of a column fits in it.

The file holds no run id and no clock time. The same file and the same config give the
same bytes.

Row numbers are source rows: counted from 1, title rows and the header included, as a
spreadsheet shows them. At most `sample_rows` are kept per finding, the lowest ones.

Rows flagged as totals are left out of every row and cell count (spec decision D29).
The file says so once, at the top level: how many, and their row numbers. The writer
refuses a file in which any check but the total rows check names one of them.
"""

import json

from prepgate_engine.checks.engine import (
    REASONS,
    REASONS_WITH_OK,
    STATUS_NOT_EVALUABLE,
    STATUS_NOT_RUN,
    STATUS_OK,
    TOTAL_ROWS_CHECK,
    CheckRun,
    Finding,
)
from prepgate_engine.checks.registry import NOT_BUILT
from prepgate_engine.checks.view import ROLE_OUTCOME
from prepgate_engine.config import LoadedConfig
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.settings import CHECKS_FILE, DICTIONARY_FILE, INGEST_FILE, PARSING_FILE

FINDINGS_NAME = "findings.json"
# 1.1: `total_rows_left_out` was added, and no count, denominator or row sample but
# STR-004's holds a row flagged as a total (spec decision D29).
SCHEMA_VERSION = "1.1"
FINDING_KEYS = frozenset(
    {
        "check_id",
        "name",
        "dimension",
        "family",
        "severity",
        "unit",
        "status",
        "reason",
        "column",
        "columns",
        "positions",
        "role",
        "roles",
        "role_basis",
        "count",
        "denominator",
        "pass_share",
        "sample_rows",
        "sample_rows_truncated",
        "detail",
    }
)
_CONFIG_FILES = {
    "checks": CHECKS_FILE,
    "parsing": PARSING_FILE,
    "dictionary": DICTIONARY_FILE,
    "ingest": INGEST_FILE,
}
_STATUSES = (STATUS_OK, STATUS_NOT_RUN, STATUS_NOT_EVALUABLE)


def _pass_share(finding: Finding, decimals: int) -> float | None:
    result = finding.result
    if result.status != STATUS_OK or result.count is None or not result.denominator:
        return None
    if result.flag:
        return 1.0 if result.count == 0 else 0.0
    return round(max(0.0, 1 - result.count / result.denominator), decimals)


def finding_json(finding: Finding, run: CheckRun) -> dict[str, object]:
    entry, result, columns = finding.entry, finding.result, finding.columns
    sample: list[int] | None = None
    truncated = False
    if result.rows is not None:
        sample = sorted(result.rows)[: run.catalogue.sample_rows]
        truncated = (result.count or 0) > len(sample)
    roles = [ROLE_OUTCOME if entry.all_of == (ROLE_OUTCOME,) else column.role for column in columns]
    return {
        "check_id": entry.id,
        "name": entry.name,
        "dimension": entry.dimension,
        "family": entry.family,
        "severity": entry.severity,
        "unit": entry.unit,
        "status": result.status,
        "reason": result.reason,
        "column": columns[0].name if columns else None,
        "columns": [column.name for column in columns],
        "positions": [column.position for column in columns],
        "role": roles[0] if roles else None,
        "roles": roles,
        "role_basis": finding.role_basis,
        "count": result.count,
        "denominator": result.denominator,
        "pass_share": _pass_share(finding, run.catalogue.pass_share_decimals),
        "sample_rows": sample,
        "sample_rows_truncated": truncated,
        "detail": dict(sorted(result.detail.items())),
    }


def _detail_allowed(value: object, role_ids: frozenset[str]) -> bool:
    if isinstance(value, bool) or type(value) is int:
        return True
    if isinstance(value, list):
        return all(type(item) is int for item in value) or all(
            isinstance(item, str) and item in role_ids for item in value
        )
    return False


def _whole_or_none(value: object) -> bool:
    return value is None or (type(value) is int and value >= 0)


def check_finding(item: dict[str, object], run: CheckRun, names: frozenset[str]) -> None:
    """Refuse a finding that holds anything its schema does not allow."""
    detail = item.get("detail")
    sample = item.get("sample_rows")
    first_row, last_row = run.data_start_row, run.data_start_row + run.data_rows - 1
    allowed = (
        set(item) == FINDING_KEYS
        and item["status"] in _STATUSES
        and (item["reason"] is None or item["reason"] in REASONS)
        and (item["status"] == STATUS_OK) == (item["reason"] in REASONS_WITH_OK)
        and isinstance(item["columns"], list)
        and all(name in names for name in item["columns"])
        and all(role is None or role in run.role_ids for role in item["roles"])  # type: ignore[union-attr]
        and _whole_or_none(item["count"])
        and _whole_or_none(item["denominator"])
        and isinstance(detail, dict)
        and all(_detail_allowed(value, run.role_ids) for value in detail.values())
        and (
            sample is None
            or (
                isinstance(sample, list)
                and len(sample) <= run.catalogue.sample_rows
                and all(type(row) is int and first_row <= row <= last_row for row in sample)
            )
        )
    )
    if not allowed:
        raise EngineError(ErrorCode.FINDINGS_SHAPE_INVALID)


def total_rows_left_out(run: CheckRun, findings: list[dict[str, object]]) -> dict[str, object]:
    """How many rows were left out of the row and cell counts as totals, and where they
    are. Row numbers only. Refused when a row is outside the data, or when a finding of
    any other check names a row that was left out."""
    left_out = run.total_rows_left_out
    first_row, last_row = run.data_start_row, run.data_start_row + run.data_rows - 1
    in_the_data = left_out == sorted(set(left_out)) and all(
        type(row) is int and first_row <= row <= last_row for row in left_out
    )
    named_elsewhere = any(
        item["check_id"] != TOTAL_ROWS_CHECK and set(item["sample_rows"] or ()) & set(left_out)  # type: ignore[call-overload]
        for item in findings
    )
    if not in_the_data or named_elsewhere:
        raise EngineError(ErrorCode.FINDINGS_SHAPE_INVALID)
    return {"count": len(left_out), "source_rows": list(left_out)}


def findings_document(run: CheckRun, config: LoadedConfig) -> dict[str, object]:
    # The names a finding may hold are the names of the frame, which ingest made safe.
    names = frozenset(column.name for column in run.columns)
    findings = [finding_json(finding, run) for finding in run.findings]
    for item in findings:
        check_finding(item, run, names)
    statuses = [finding.result.status for finding in run.findings]
    by_check: dict[str, set[str]] = {}
    for finding in run.findings:
        by_check.setdefault(finding.entry.id, set()).add(finding.result.status)
    bases = [finding.role_basis for finding in run.findings]
    return {
        "schema_version": SCHEMA_VERSION,
        "stage": run.stage.value,
        "config": {
            label: {"version": config.files[path].version, "sha256": config.files[path].sha256}
            for label, path in _CONFIG_FILES.items()
        },
        "rows": {
            "data_rows": run.data_rows,
            "data_start_row": run.data_start_row,
            "row_number": "source_row",
            "sample_rows_max": run.catalogue.sample_rows,
        },
        "roles": {
            "min_band_for_suggestions": run.min_band,
            "findings_on_confirmed_roles": bases.count("confirmed"),
            "findings_on_suggested_roles": bases.count("suggested"),
            "findings_on_detected_classes": bases.count("detected"),
        },
        "total_rows_left_out": total_rows_left_out(run, findings),
        "coverage": coverage(run),
        "summary": {
            "checks_in_config": len(run.catalogue.entries),
            "checks_ran": sum(STATUS_OK in found for found in by_check.values()),
            "checks_not_run": sum(found == {STATUS_NOT_RUN} for found in by_check.values()),
            "checks_not_evaluable": sum(
                STATUS_OK not in found and STATUS_NOT_EVALUABLE in found
                for found in by_check.values()
            ),
            "findings": len(findings),
            "findings_ok": statuses.count(STATUS_OK),
            "findings_not_run": statuses.count(STATUS_NOT_RUN),
            "findings_not_evaluable": statuses.count(STATUS_NOT_EVALUABLE),
            "findings_with_failures": sum(
                finding.result.status == STATUS_OK and bool(finding.result.count)
                for finding in run.findings
            ),
        },
        "findings": findings,
    }


def coverage(run: CheckRun) -> dict[str, object]:
    """How many role-bound checks examined each column, and which columns none did.

    A check that goes by role says `not_run` only when no column at all holds its roles.
    A column with no role, or with a role no check lists, would otherwise leave no trace:
    no finding names it. This block names it. Names, positions and counts only.
    """
    bound = [
        entry.id
        for entry in run.catalogue.entries
        if entry.applies_to == "roles" and entry.id not in NOT_BUILT
    ]
    examined: dict[int, set[str]] = {column.position: set() for column in run.columns}
    for finding in run.findings:
        if finding.entry.id in bound and finding.result.status != STATUS_NOT_RUN:
            for column in finding.columns:
                examined[column.position].add(finding.entry.id)
    per_column = [
        {
            "column": column.name,
            "position": column.position,
            "role_bound_checks": len(examined[column.position]),
        }
        for column in run.columns
    ]
    return {
        "role_bound_checks": len(bound),
        "columns": per_column,
        "columns_examined_by_no_role_bound_check": [
            {"column": item["column"], "position": item["position"]}
            for item in per_column
            if item["role_bound_checks"] == 0
        ],
    }


def findings_bytes(run: CheckRun, config: LoadedConfig) -> bytes:
    document = findings_document(run, config)
    return (json.dumps(document, sort_keys=True, indent=2) + "\n").encode("utf-8")


def quality_flags(run: CheckRun) -> dict[str, list[str]]:
    """Per column: the ids of the checks that found a failure in it, in catalogue order."""
    flags: dict[str, list[str]] = {}
    for finding in run.findings:
        if finding.result.status != STATUS_OK or not finding.result.count:
            continue
        for column in finding.columns:
            found = flags.setdefault(column.name, [])
            if finding.entry.id not in found:
                found.append(finding.entry.id)
    return flags
