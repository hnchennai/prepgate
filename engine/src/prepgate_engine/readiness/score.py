# SPDX-License-Identifier: Apache-2.0
"""Readiness per use case: gates, the score before and after, warnings, the verdict.

Spec section 8 and decision D4: verdict first, score second, gates decide the verdict.
- Any gate not met: Not ready.
- Every gate met, and a score below the use case's threshold or a warning: Ready with
  fixes.
- Every gate met, the score at or above it, no warning: Ready.

What it reads: the two findings files of Apply (both made before the mask step), the
final `columns.json`, `run_inputs.json`, and the mask step's events in the lineage log.
Never the data frame. What it writes is value-free: counts, shares, scores, gate results,
check ids, column safe names, and words written in config or in code. Never a cell
value, a statistic of a column, or a reason a person typed (only whether one was given).

The same files and config give the same bytes: no run id, no clock time, every list in a
fixed order, and the score worked out in exact fractions before it is rounded.
"""

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Any

from prepgate_engine import __version__
from prepgate_engine.apply.checks import FINDINGS_AFTER_NAME, FINDINGS_BEFORE_NAME
from prepgate_engine.apply.mask import MASKED_AS, OP_CELLS_REDACTED, OPERATIONS
from prepgate_engine.apply.mask import STEP_NAME as MASK_STEP
from prepgate_engine.config import LoadedConfig
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.lineage import LINEAGE_NAME
from prepgate_engine.pii.actions import (
    DROP,
    KEEP,
    MASKING_CLASSES,
    REDACT,
    SOURCE_USER,
    TOKEN,
)
from prepgate_engine.readiness.config import Gate, UseCase, Weighted, load_use_case
from prepgate_engine.run_inputs import RUN_INPUTS_NAME
from prepgate_engine.settings import CheckCatalogue, load_check_catalogue, load_ingest_settings

SCORES_NAME = "scores.json"
COLUMNS_NAME = "columns.json"
SCHEMA_VERSION = "1.0"
WHAT_THIS_IS = "pre_flight_check_not_a_certification"

READY = "ready"
READY_WITH_FIXES = "ready_with_fixes"
NOT_READY = "not_ready"
LABELS = {READY: "Ready", READY_WITH_FIXES: "Ready with fixes", NOT_READY: "Not ready"}

# The findings both scores read come before the mask step (slice 3a-2): no masked cell.
FINDINGS_STAGE = "before_masking"
SCORE_DECIMALS = 2
SHARE_DECIMALS = 6
LOSS_SHARE_DECIMALS = 4

_INPUT_FILES = (FINDINGS_BEFORE_NAME, FINDINGS_AFTER_NAME, COLUMNS_NAME, RUN_INPUTS_NAME)
# The lineage operation the mask step writes for what it left in a column.
EXPECTED_MASK_OP = {MASKED_AS[action]: op for action, op in OPERATIONS.items()}
EXPECTED_MASK_OP["cells_redacted"] = OP_CELLS_REDACTED
WHOLE_LOSS = ("redacted", "dropped")
RECORDED_ACTIONS = (TOKEN, REDACT, DROP)

# What each kind of gate rests on, by file and field, or by lineage step and operation.
# Written in code: it is what the code reads. A gate on a check adds that check's findings.
EVIDENCE = {
    "direct_identifiers_masked": [
        "columns.json:pii_class",
        "columns.json:masked_as",
        "columns.json:mask_stats",
        "columns.json:keep_reason",
        "lineage.jsonl:mask",
    ],
    "unique_key": ["columns.json:mask_stats", "lineage.jsonl:mask"],
    "outcome_named": ["run_inputs.json:outcome_column"],
    "outcome_filled": ["columns.json:mask_stats", "lineage.jsonl:mask"],
    "outcome_classes": [],
    "roles_filled": ["columns.json:mask_stats", "lineage.jsonl:mask"],
    "protected_choice": [
        "columns.json:protected",
        "columns.json:masking_action",
        "columns.json:action_source",
        "columns.json:keep_reason",
        "lineage.jsonl:review/action_set",
    ],
    "free_text_action": [
        "columns.json:pii_class",
        "columns.json:type",
        "columns.json:masking_action",
        "columns.json:action_source",
        "lineage.jsonl:review/action_set",
    ],
    "roles_confirmed_share": [
        "columns.json:role",
        "columns.json:description",
        "lineage.jsonl:review/roles_confirmed",
        "lineage.jsonl:review/action_set",
    ],
    "check_share": [],
}

BASIS_ORDER = ("detected", "suggested", "run_input", "confirmed")

# Reason codes of a gate. Written in code. A gate on a check that did not run takes that
# check's own reason (decision 6).
REASON_BELOW = "below_threshold"
REASON_ABOVE = "above_threshold"
REASON_ROLE_NOT_MAPPED = "role_not_mapped"
# The role is mapped, and the check that measures the gate did not run on its column.
REASON_CHECK_NOT_RUN = "check_not_run"
REASON_OUTCOME_NOT_NAMED = "outcome_not_named"
REASON_IDS_UNMASKED = "direct_identifier_unmasked"
REASON_PROTECTED = "protected_choice_missing"
REASON_FREE_TEXT = "free_text_action_not_recorded"
REASON_FEWER_CLASSES = "outcome_fewer_classes_than_required"
REASON_MORE_CLASSES = "outcome_more_classes_than_required"


@dataclass(frozen=True)
class ScoreInputs:
    """The bundle files readiness reads, parsed. `mask_operations` maps a column's safe
    name to the lineage operation the mask step wrote for it."""

    findings_before: Mapping[str, Any]
    findings_after: Mapping[str, Any]
    columns: Mapping[str, Any]
    run_inputs: Mapping[str, Any]
    mask_operations: Mapping[str, str]
    input_hashes: Mapping[str, str]


def read_inputs(read: Callable[[str], bytes]) -> ScoreInputs:
    """Read the files through `read` (a storage adapter or a checked bundle reader)."""
    parsed: dict[str, Any] = {}
    hashes: dict[str, str] = {}
    operations: dict[str, str] = {}
    failed = False
    try:
        for name in _INPUT_FILES:
            data = read(name)
            hashes[name] = hashlib.sha256(data).hexdigest()
            parsed[name] = json.loads(data)
        for line in read(LINEAGE_NAME).decode("utf-8").splitlines():
            event = json.loads(line)
            if event.get("step") == MASK_STEP and isinstance(event.get("column"), str):
                operations[event["column"]] = str(event.get("operation"))
        ok = all(isinstance(parsed[name], dict) for name in _INPUT_FILES)
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeDecodeError):
        failed = True
    if failed or not ok:
        raise EngineError(ErrorCode.SCORE_INPUT_INVALID)
    return ScoreInputs(
        findings_before=parsed[FINDINGS_BEFORE_NAME],
        findings_after=parsed[FINDINGS_AFTER_NAME],
        columns=parsed[COLUMNS_NAME],
        run_inputs=parsed[RUN_INPUTS_NAME],
        mask_operations=operations,
        input_hashes=hashes,
    )


def _round(value: Fraction, decimals: int) -> float:
    return float(round(value, decimals))


def display_score(value: Fraction) -> float:
    """The score as shown: two places. The verdict is decided on the exact value."""
    return _round(value, SCORE_DECIMALS)


def _number(value: float) -> int | float:
    """A threshold as written: 85 stays 85, 0.005 stays 0.005."""
    return int(value) if float(value).is_integer() else value


def _exact(weighted: Weighted) -> Fraction:
    return Fraction(Decimal(weighted.weight_text))


def _position(finding: Mapping[str, Any]) -> int | None:
    positions = finding.get("positions") or []
    return positions[0] if positions else None


def _scorable(finding: Mapping[str, Any]) -> bool:
    return (
        finding["status"] == "ok"
        and finding["pass_share"] is not None
        and bool(finding["denominator"])
        and finding["count"] is not None
    )


def _passed(finding: Mapping[str, Any]) -> int:
    """Units that passed. A file-level check has one unit and a pass share of 1 or 0."""
    denominator = int(finding["denominator"])
    if denominator == 1:
        return 1 if finding["pass_share"] >= 1 else 0
    return denominator - min(int(finding["count"]), denominator)


def _by_check(document: Mapping[str, Any]) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for finding in document["findings"]:
        grouped.setdefault(finding["check_id"], []).append(finding)
    return grouped


def _picked(findings: list[Mapping[str, Any]], weighted: Weighted) -> list[Mapping[str, Any]]:
    if weighted.roles is None:
        return findings
    roles = set(weighted.roles)
    return [f for f in findings if roles & {r for r in f["roles"] if r is not None}]


def _missing_reason(findings: list[Mapping[str, Any]]) -> str:
    """Why nothing could be scored or measured: the check's own reason when it gave one."""
    for finding in findings:
        if finding["status"] != "ok" and finding["reason"]:
            return str(finding["reason"])
    return REASON_ROLE_NOT_MAPPED


MASKED_WHOLE = ("token", "partial", "redacted", "dropped")


def masked_pii_columns(columns: Mapping[str, Any]) -> frozenset[str]:
    """Columns of a PII class that the mask step masked whole. A model never reads their
    cells, so a use case may leave their findings out of its score (fix round 1, S4)."""
    return frozenset(
        name
        for name, meta in columns.items()
        if meta.get("pii_class") in MASKING_CLASSES and meta.get("masked_as") in MASKED_WHOLE
    )


def _score(
    use_case: UseCase,
    document: Mapping[str, Any],
    dims: Mapping[str, str],
    masked: frozenset[str] = frozenset(),
):
    grouped = _by_check(document)
    # VAL-001 gives way where a more specific check is weighted and scored (decision 7).
    covered: dict[str, dict[tuple[str | None, int | None], str]] = {}
    for general, specifics in use_case.prefer_specific.items():
        places: dict[tuple[str | None, int | None], str] = {}
        for specific in specifics:
            weighted = use_case.checks.get(specific)
            if weighted is None or weighted.weight <= 0:
                continue
            for finding in _picked(grouped.get(specific, []), weighted):
                if _scorable(finding):
                    places.setdefault((finding["column"], _position(finding)), specific)
        covered[general] = places

    checks: list[dict[str, Any]] = []
    shares: dict[str, Fraction] = {}
    not_scored: list[dict[str, Any]] = []
    left_out: list[dict[str, Any]] = []
    left_out_masked: list[dict[str, Any]] = []
    for check_id, weighted in use_case.checks.items():
        every = grouped.get(check_id, [])
        findings = _picked(every, weighted)
        if not findings:
            not_scored.append(
                {
                    "check_id": check_id,
                    "column": None,
                    "position": None,
                    "reason": _missing_reason(every),
                }
            )
            continue
        passed = examined = used = 0
        for finding in findings:
            place = (finding["column"], _position(finding))
            if not _scorable(finding):
                not_scored.append(
                    {
                        "check_id": check_id,
                        "column": finding["column"],
                        "position": place[1],
                        "reason": finding["reason"] or "no_pass_share",
                    }
                )
                continue
            if (
                use_case.leave_out_masked_pii
                and not weighted.count_masked_pii
                and set(finding["columns"]) & masked
            ):
                left_out_masked.append(
                    {"check_id": check_id, "column": place[0], "position": place[1]}
                )
                continue
            if place in covered.get(check_id, {}):
                left_out.append(
                    {
                        "check_id": check_id,
                        "column": place[0],
                        "position": place[1],
                        "covered_by": covered[check_id][place],
                    }
                )
                continue
            passed += _passed(finding)
            examined += int(finding["denominator"])
            used += 1
        if not examined:
            continue
        share = Fraction(passed, examined)
        shares[check_id] = share
        checks.append(
            {
                "check_id": check_id,
                "weight": _number(weighted.weight),
                "dimension": dims[check_id],
                "rbi_dimension": use_case.dimension_map[dims[check_id]],
                "pass_share": _round(share, SHARE_DECIMALS),
                "units_passed": passed,
                "units_examined": examined,
                "findings": used,
            }
        )

    weights = {c: _exact(use_case.checks[c]) for c in shares if use_case.checks[c].weight > 0}
    total = sum(weights.values(), Fraction(0))
    score: Fraction | None = None
    lost: dict[str, Fraction] = {}
    if total:
        score = 100 * sum((w * shares[c] for c, w in weights.items()), Fraction(0)) / total
        lost = {c: 100 * w * (1 - shares[c]) / total for c, w in weights.items() if shares[c] < 1}
    all_lost = sum(lost.values(), Fraction(0))
    lost_points = [
        {
            "check_id": check_id,
            "points": _round(points, SHARE_DECIMALS),
            "share_of_loss": _round(points / all_lost, LOSS_SHARE_DECIMALS),
            "rbi_dimension": use_case.dimension_map[dims[check_id]],
        }
        for check_id, points in sorted(lost.items(), key=lambda item: (-item[1], item[0]))
    ]
    dimensions = {}
    for name in use_case.measured_dimensions:
        inside = {c: w for c, w in weights.items() if use_case.dimension_map[dims[c]] == name}
        weight = sum(inside.values(), Fraction(0))
        dimensions[name] = {
            "score": (
                _round(
                    100 * sum((w * shares[c] for c, w in inside.items()), Fraction(0)) / weight,
                    SCORE_DECIMALS,
                )
                if weight
                else None
            ),
            "weight_share": _round(weight / total, LOSS_SHARE_DECIMALS) if total else 0.0,
            "lost_points": _round(
                sum((lost.get(c, Fraction(0)) for c in inside), Fraction(0)), SHARE_DECIMALS
            ),
            "checks": sorted(inside),
        }
    return {
        "score": None if score is None else _round(score, SCORE_DECIMALS),
        "checks": checks,
        "lost_points": lost_points,
        "dimensions": dimensions,
        "not_scored": not_scored,
        "covered": left_out,
        "left_out_masked": left_out_masked,
    }, score


# --- gates ---


def _weakest(bases: list[str | None]) -> str | None:
    found = [basis for basis in bases if basis is not None]
    if not found:
        return None
    return min(found, key=lambda basis: BASIS_ORDER.index(basis) if basis in BASIS_ORDER else -1)


def _evidence(gate: Gate) -> list[str]:
    found = [f"findings_after.json:{gate.check}"] if gate.check else []
    exported = gate.params.get("count_export_losses", True)
    return found + [e for e in EVIDENCE[gate.kind] if exported or not e.endswith(("mask", "stats"))]


def _gate(
    gate: Gate,
    *,
    met: bool,
    reason: str | None = None,
    measured: float | int | None = None,
    threshold: float | int | None = None,
    comparison: str | None = None,
    basis: str | None = None,
    columns: list[dict[str, Any]] | None = None,
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": gate.id,
        "name": gate.name,
        "kind": gate.kind,
        "met": met,
        "reason": None if met else reason,
        "measured": measured,
        "threshold": threshold,
        "comparison": comparison,
        "role_basis": basis,
        "check_ids": list(gate.check_ids),
        "evidence": _evidence(gate),
        "columns": columns or [],
        "detail": detail or {},
    }


def _ordered_columns(columns: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    return sorted(columns.items(), key=lambda item: (item[1].get("position") or 0, item[0]))


def _kept_hits(meta: Mapping[str, Any]) -> int:
    stats = meta.get("mask_stats") or {}
    return max(0, int(stats.get("residual_pattern_cells", 0)) - int(stats.get("cells_redacted", 0)))


def _export_loss(meta: Mapping[str, Any], filled: int) -> int:
    """Filled cells the mask step emptied in the export: all of them for a column masked
    whole by redact or drop, else the cells the residual scan redacted one by one."""
    if meta.get("masked_as") in WHOLE_LOSS:
        return filled
    return min(filled, int((meta.get("mask_stats") or {}).get("cells_redacted", 0)))


def _is_free_text(meta: Mapping[str, Any], classes: tuple[str, ...], types: tuple[str, ...]):
    pii = meta.get("pii_class")
    return pii in classes or (pii is None and meta.get("type") in types)


RESIDUAL_CLASS_PREFIX = "residual_cells_"


def _hits_by_class(meta: Mapping[str, Any]) -> dict[str, int]:
    """Kept residual-scan hits per class, as the mask step counts them. `unplaced` is a
    cell hidden for its scan copy or too long to scan: no class explains it."""
    stats = meta.get("mask_stats") or {}
    return {
        key[len(RESIDUAL_CLASS_PREFIX) :]: int(value)
        for key, value in sorted(stats.items())
        if key.startswith(RESIDUAL_CLASS_PREFIX) and int(value) > 0
    }


def _exempt(meta: Mapping[str, Any], by_class: Mapping[str, int], params: Mapping[str, Any]):
    """Kept hits hold the gate only when all of these hold (fix round 2 of slice 4a):
    a reason was given; detection gave the column no class at all; a person confirmed a
    role in the review that is no PII role; and every hit is of a class a chance checksum
    or length explains (`kept_hits_exempt_classes`), none unplaced."""
    role = meta.get("role")
    return (
        meta.get("keep_reason") is not None
        and meta.get("pii_class") is None
        and role is not None
        and role != "none"
        and role not in params["pii_roles"]
        and bool(by_class)
        and set(by_class) <= set(params["kept_hits_exempt_classes"])
    )


def _identifiers(gate: Gate, inputs: ScoreInputs) -> dict[str, Any]:
    params = gate.params
    classes, allowed = set(params["classes"]), set(params["masked_as"])
    with_text = params["include_free_text"]
    failing, examined = [], 0
    kept_hits: list[dict[str, Any]] = []
    for name, meta in _ordered_columns(inputs.columns):
        is_id = meta.get("pii_class") in classes
        is_text = with_text and _is_free_text(
            meta, params["free_text_classes"], params["free_text_types"]
        )
        masked_as = meta.get("masked_as")
        reason = None
        if is_id or is_text:
            examined += 1
            fits = allowed if is_id else set(params["free_text_masked_as"])
            kept_text = is_text and not is_id and meta.get("keep_reason") is not None
            if kept_text and meta.get("masking_action") == KEEP:
                # Spec D38: free text kept with a reason passes this part. A residual-scan
                # hit it kept is still held below.
                pass
            elif masked_as not in fits:
                reason = "kept" if meta.get("masking_action") == KEEP else "not_masked"
            elif inputs.mask_operations.get(name) != EXPECTED_MASK_OP.get(masked_as):
                reason = "no_mask_event"
            elif (
                is_text
                and masked_as == "text_replaced"
                and params["may_hold_names_fails"]
                and "may_hold_names" in (meta.get("pii_flags") or [])
            ):
                reason = "free_text_may_hold_names"
        hits = _kept_hits(meta)
        by_class = _hits_by_class(meta)
        if reason is None and hits and _exempt(meta, by_class, params):
            # Spec D36: chance checksum or length matches in a confirmed id column kept
            # with a reason. Named here with the counts, and the gate holds.
            kept_hits.append(
                {
                    "column": name,
                    "position": meta.get("position"),
                    "hits": hits,
                    "hits_by_class": by_class,
                }
            )
        elif reason is None and hits:
            reason = "residual_hits_kept"
        if reason is not None:
            entry = {
                "column": name,
                "position": meta.get("position"),
                "reason": reason,
                "keep_reason_given": meta.get("keep_reason") is not None,
            }
            if reason == "residual_hits_kept":
                entry["hits_by_class"] = by_class
            failing.append(entry)
    return _gate(
        gate,
        met=not failing,
        reason=REASON_IDS_UNMASKED,
        measured=len(failing),
        threshold=0,
        comparison="at_most",
        basis="detection",
        columns=failing,
        detail={
            "rests_on": "detection",
            "masking_limits_apply": True,
            "columns_examined": examined,
            "columns_failing": len(failing),
            "columns_with_hits_kept_with_reason": kept_hits,
        },
    )


def _roles_of(finding: Mapping[str, Any], gate: Gate) -> set[str]:
    """The roles a finding is about. A finding on a column that detection tagged
    (basis `detected`) has no role of its own: it is about its check's roles."""
    own = {role for role in finding["roles"] if role is not None}
    if not own and finding["role_basis"] == "detected":
        return set(gate.check_roles)
    return own


def _mapped(
    findings: list[Mapping[str, Any]], roles: set[str], accept_detected: bool, gate: Gate
) -> tuple[list[Mapping[str, Any]], list[str]]:
    """Findings of columns that hold one of `roles`, on a basis the gate accepts, and the
    bases of those it refused."""
    held = [f for f in findings if roles & _roles_of(f, gate)]
    accepted = [f for f in held if accept_detected or f["role_basis"] != "detected"]
    refused = sorted({str(f["role_basis"]) for f in held if f not in accepted})
    return accepted, refused


def _not_run(findings: list[Mapping[str, Any]], role: str | None = None) -> list[dict[str, Any]]:
    """Mapped findings that could not be measured: their column and the check's reason."""
    return [
        {
            "role": role if role is not None else f["role"],
            "column": f["column"],
            "check_reason": f["reason"] or "no_pass_share",
        }
        for f in findings
        if not _scorable(f)
    ]


def _one_check(document: Mapping[str, Any], check_id: str) -> list[Mapping[str, Any]]:
    return [f for f in document["findings"] if f["check_id"] == check_id]


def _column_entry(finding: Mapping[str, Any], **more: Any) -> dict[str, Any]:
    return {
        "column": finding["column"],
        "position": _position(finding),
        "role": finding["role"],
        "role_basis": finding["role_basis"],
        **more,
    }


def _unique_key(gate: Gate, inputs: ScoreInputs) -> dict[str, Any]:
    params = gate.params
    every = _one_check(inputs.findings_after, gate.check)  # type: ignore[arg-type]
    found, refused = _mapped(every, {params["role"]}, False, gate)
    threshold = _number(params["max_share"])
    if not found:
        return _gate(
            gate,
            met=False,
            reason=_missing_reason(every),
            threshold=threshold,
            comparison="at_most",
            detail={"missing_roles": [params["role"]], "role_basis_not_accepted": refused},
        )
    if not _scorable(found[0]):
        return _gate(
            gate,
            met=False,
            reason=REASON_CHECK_NOT_RUN,
            threshold=threshold,
            comparison="at_most",
            basis=found[0]["role_basis"],
            detail={"checks_not_run": _not_run(found[:1], params["role"])},
        )
    finding = found[0]
    duplicates, examined = int(finding["count"]), int(finding["denominator"])
    meta = inputs.columns.get(finding["column"], {})
    lost = _export_loss(meta, examined) if params["count_export_losses"] else 0
    # A row both repeated and redacted is one lost row (fix round 1, M3). A column masked
    # whole loses every key, the repeated ones among them. A bundle made before the mask
    # step counted the overlap has no count: then none is taken off (overlap_known).
    stats = meta.get("mask_stats") or {}
    overlap_known = True
    if lost == 0:
        both = 0
    elif meta.get("masked_as") in WHOLE_LOSS:
        both = duplicates
    elif "cells_redacted_on_repeated_values" in stats:
        both = min(int(stats["cells_redacted_on_repeated_values"]), duplicates, lost)
    else:
        both, overlap_known = 0, False
    affected = min(examined, duplicates + lost - both)
    share = Fraction(affected, examined)
    measured = _round(share, SHARE_DECIMALS)
    met = share <= Fraction(Decimal(repr(params["max_share"])))
    return _gate(
        gate,
        met=met,
        reason=REASON_ABOVE,
        measured=measured,
        threshold=threshold,
        comparison="at_most",
        basis=finding["role_basis"],
        columns=[_column_entry(finding)],
        detail={
            "duplicates": duplicates,
            "keys_examined": examined,
            "keys_lost_in_export": lost,
            "export_losses_counted": params["count_export_losses"],
            "rows_duplicate_only": duplicates - both,
            "rows_redacted_only": lost - both,
            "rows_duplicate_and_redacted": both,
            "rows_affected": affected,
            "overlap_known": overlap_known,
        },
    )


def _outcome(gate: Gate, inputs: ScoreInputs) -> dict[str, Any]:
    params = gate.params
    found = _one_check(inputs.findings_after, gate.check)  # type: ignore[arg-type]
    ran = [f for f in found if f["status"] == "ok" and f["column"] is not None]
    if gate.kind == "outcome_named":
        if not ran:
            return _gate(
                gate,
                met=False,
                reason=_missing_reason(found) if found else REASON_OUTCOME_NOT_NAMED,
                measured=0,
                threshold=1,
                comparison="at_least",
                basis="run_input",
            )
        return _gate(
            gate,
            met=True,
            measured=1,
            threshold=1,
            comparison="at_least",
            basis="run_input",
            columns=[_column_entry(ran[0])],
        )
    if not ran or not _scorable(ran[0]):
        reason = _missing_reason(found) if found else REASON_OUTCOME_NOT_NAMED
        return _gate(gate, met=False, reason=reason, basis="run_input")
    finding = ran[0]
    if gate.kind == "outcome_classes":
        required = int(params["classes_required"])
        classes = int(finding["detail"].get("distinct_classes", 0))
        # VAL-030 writes the count capped at one more than required: "more than".
        more = classes > required
        met, reason = classes == required, REASON_FEWER_CLASSES
        if more:
            met, reason = params["more_than_required_passes"], REASON_MORE_CLASSES
        return _gate(
            gate,
            met=met,
            reason=reason,
            measured=classes,
            threshold=required,
            comparison="equals",
            basis="run_input",
            columns=[_column_entry(finding)],
            detail={
                "distinct_classes": classes,
                "more_than_required": more,
                "classes_required": required,
            },
        )
    examined, missing = int(finding["denominator"]), int(finding["count"])
    meta = inputs.columns.get(finding["column"], {})
    lost = _export_loss(meta, examined - missing) if params["count_export_losses"] else 0
    share = Fraction(examined - missing - lost, examined)
    return _gate(
        gate,
        met=share >= Fraction(Decimal(repr(params["min_share"]))),
        reason=REASON_BELOW,
        measured=_round(share, SHARE_DECIMALS),
        threshold=_number(params["min_share"]),
        comparison="at_least",
        basis="run_input",
        columns=[_column_entry(finding, cells_lost_in_export=lost)],
        detail={"missing": missing, "rows_examined": examined, "cells_lost_in_export": lost},
    )


def _roles_filled(gate: Gate, inputs: ScoreInputs) -> dict[str, Any]:
    params = gate.params
    every = _one_check(inputs.findings_after, gate.check)  # type: ignore[arg-type]
    accept = params["accept_detected"]
    groups = [(role,) for role in params["roles"]] + [tuple(g) for g in params["any_of_roles"]]
    threshold = _number(params["min_share"])
    used: list[Mapping[str, Any]] = []
    missing_roles: list[str] = []
    missing_groups: list[list[str]] = []
    refused: set[str] = set()
    not_run: list[dict[str, Any]] = []
    for group in groups:
        found, turned_away = _mapped(every, set(group), accept, gate)
        refused.update(turned_away)
        if not found:
            if len(group) == 1:
                missing_roles.append(group[0])
            else:
                missing_groups.append(list(group))
            continue
        for finding in found:
            role = next(r for r in group if r in _roles_of(finding, gate))
            not_run.extend(_not_run([finding], role))
            if _scorable(finding) and finding not in used:
                used.append(finding)
    if missing_roles or missing_groups:
        return _gate(
            gate,
            met=False,
            reason=REASON_ROLE_NOT_MAPPED,
            threshold=threshold,
            comparison="at_least",
            detail={
                "missing_roles": missing_roles,
                "missing_role_groups": missing_groups,
                "role_basis_not_accepted": sorted(refused),
            },
        )
    if not_run:
        return _gate(
            gate,
            met=False,
            reason=REASON_CHECK_NOT_RUN,
            threshold=threshold,
            comparison="at_least",
            basis=_weakest([f["role_basis"] for f in used]),
            detail={"checks_not_run": not_run},
        )
    columns, worst = [], Fraction(1)
    for finding in sorted(used, key=lambda f: _position(f) or 0):
        examined, missing = int(finding["denominator"]), int(finding["count"])
        meta = inputs.columns.get(finding["column"], {})
        lost = _export_loss(meta, examined - missing) if params["count_export_losses"] else 0
        share = Fraction(examined - missing - lost, examined) if examined else Fraction(0)
        worst = min(worst, share)
        columns.append(
            _column_entry(
                finding,
                fill_share=_round(share, SHARE_DECIMALS),
                missing=missing,
                cells_lost_in_export=lost,
            )
        )
    return _gate(
        gate,
        met=worst >= Fraction(Decimal(repr(params["min_share"]))),
        reason=REASON_BELOW,
        measured=_round(worst, SHARE_DECIMALS),
        threshold=threshold,
        comparison="at_least",
        basis=_weakest([f["role_basis"] for f in used]),
        columns=columns,
        detail={"export_losses_counted": params["count_export_losses"]},
    )


def _protected_choices(columns: Mapping[str, Any], default_counts: bool):
    """Per protected column: its choice ("person" or "default"), or None when no choice
    is recorded."""
    out = []
    for name, meta in _ordered_columns(columns):
        if not meta.get("protected"):
            continue
        action, source = meta.get("masking_action"), meta.get("action_source")
        given = meta.get("keep_reason") is not None
        if action == KEEP and given:
            choice: str | None = "person"
        elif action == KEEP and source == SOURCE_USER:
            choice = None
        elif action == KEEP:
            choice = "default" if default_counts else None
        elif action is None:
            choice = None
        else:
            choice = "person" if source == SOURCE_USER else "default"
        out.append((name, meta, choice))
    return out


def _protected(gate: Gate, inputs: ScoreInputs) -> dict[str, Any]:
    choices = _protected_choices(inputs.columns, gate.params["default_counts"])
    columns = [
        {
            "column": name,
            "position": meta.get("position"),
            "action": meta.get("masking_action"),
            "choice": choice,
            "keep_reason_given": meta.get("keep_reason") is not None,
        }
        for name, meta, choice in choices
    ]
    failing = sum(choice is None for _, _, choice in choices)
    return _gate(
        gate,
        met=failing == 0,
        reason=REASON_PROTECTED,
        measured=failing,
        threshold=0,
        comparison="at_most",
        basis="detection",
        columns=columns,
        detail={
            "protected_columns": len(choices),
            "choices_by_default": sum(choice == "default" for _, _, choice in choices),
            "rests_on": "detection",
        },
    )


def _free_text_actions(gate: Gate, inputs: ScoreInputs) -> dict[str, Any]:
    params = gate.params
    failing, examined = [], 0
    for name, meta in _ordered_columns(inputs.columns):
        if not _is_free_text(meta, params["free_text_classes"], params["free_text_types"]):
            continue
        examined += 1
        source = meta.get("action_source")
        recorded = meta.get("masking_action") is not None and (
            source == SOURCE_USER or (params["default_counts"] and source is not None)
        )
        if not recorded:
            failing.append(
                {"column": name, "position": meta.get("position"), "action_source": source}
            )
    return _gate(
        gate,
        met=not failing,
        reason=REASON_FREE_TEXT,
        measured=len(failing),
        threshold=0,
        comparison="at_most",
        basis="detection",
        columns=failing,
        detail={"free_text_columns": examined},
    )


def _roles_confirmed(gate: Gate, inputs: ScoreInputs) -> dict[str, Any]:
    params = gate.params
    total = confirmed = described = suggested = 0
    for _, meta in _ordered_columns(inputs.columns):
        total += 1
        role = meta.get("role")
        suggestion = meta.get("role_suggestion") or {}
        if role is not None and (role != "none" or params["role_none_counts"]):
            confirmed += 1
        elif params["description_counts"] and isinstance(meta.get("description"), str):
            # A description a person typed on the review screen (D60). Apply wrote it
            # trimmed, or null: an empty one is never written.
            described += 1
        elif params["count_suggestions"] and suggestion.get("band") == "high":
            suggested += 1
    counted = confirmed + described + suggested
    share = Fraction(counted, total) if total else Fraction(0)
    return _gate(
        gate,
        met=share >= Fraction(Decimal(repr(params["min_share"]))),
        reason=REASON_BELOW,
        measured=_round(share, SHARE_DECIMALS),
        threshold=_number(params["min_share"]),
        comparison="at_least",
        basis="confirmed",
        detail={
            "columns": total,
            "confirmed": confirmed,
            "described": described,
            "suggested_counted": suggested,
        },
    )


def _check_share(gate: Gate, inputs: ScoreInputs) -> dict[str, Any]:
    params = gate.params
    document = inputs.findings_after
    every = _one_check(document, gate.check)  # type: ignore[arg-type]
    found, refused = _mapped(every, set(params["roles"]), params["accept_detected"], gate)
    at_least = "min_share" in params
    bound = params["min_share"] if at_least else params["max_share"]
    threshold, comparison = _number(bound), "at_least" if at_least else "at_most"
    if not found:
        return _gate(
            gate,
            met=False,
            reason=REASON_ROLE_NOT_MAPPED if refused else _missing_reason(every),
            threshold=threshold,
            comparison=comparison,
            detail={"missing_roles": list(params["roles"]), "role_basis_not_accepted": refused},
        )
    if not all(_scorable(f) for f in found):
        return _gate(
            gate,
            met=False,
            reason=REASON_CHECK_NOT_RUN,
            threshold=threshold,
            comparison=comparison,
            basis=_weakest([f["role_basis"] for f in found]),
            detail={"checks_not_run": _not_run(found)},
        )
    rows = int(document["rows"]["data_rows"]) - int(document["total_rows_left_out"]["count"])
    shares, columns = [], []
    for finding in found:
        examined, failed = int(finding["denominator"]), int(finding["count"])
        if params["share"] == "valid_over_rows":
            share = Fraction(examined - failed, rows) if rows else Fraction(0)
        elif params["share"] == "fail_over_examined":
            share = Fraction(failed, examined)
        else:
            share = Fraction(examined - failed, examined)
        shares.append(share)
        columns.append(_column_entry(finding, share=_round(share, SHARE_DECIMALS)))
    worst = min(shares) if at_least else max(shares)
    limit = Fraction(Decimal(repr(bound)))
    return _gate(
        gate,
        met=worst >= limit if at_least else worst <= limit,
        reason=REASON_BELOW if at_least else REASON_ABOVE,
        measured=_round(worst, SHARE_DECIMALS),
        threshold=threshold,
        comparison=comparison,
        basis=_weakest([f["role_basis"] for f in found]),
        columns=columns,
        detail={"share": params["share"], "rows": rows},
    )


_GATES: dict[str, Callable[[Gate, ScoreInputs], dict[str, Any]]] = {
    "direct_identifiers_masked": _identifiers,
    "unique_key": _unique_key,
    "outcome_named": _outcome,
    "outcome_filled": _outcome,
    "outcome_classes": _outcome,
    "roles_filled": _roles_filled,
    "protected_choice": _protected,
    "free_text_action": _free_text_actions,
    "roles_confirmed_share": _roles_confirmed,
    "check_share": _check_share,
}


def _warnings(use_case: UseCase, after: Mapping[str, Any], inputs: ScoreInputs):
    raised: list[dict[str, Any]] = []
    for rule in use_case.warnings:
        if rule.kind == "check_pass_share_below":
            limit = rule.params["min_pass_share"]
            for check in after["checks"]:
                if check["weight"] > 0 and check["pass_share"] < limit:
                    raised.append(
                        {
                            "id": rule.id,
                            "kind": rule.kind,
                            "check_ids": [check["check_id"]],
                            "measured": check["pass_share"],
                            "threshold": _number(limit),
                            "columns": [],
                        }
                    )
        elif rule.kind == "protected_choice_default":
            kept = [
                {"column": name, "position": meta.get("position")}
                for name, meta, choice in _protected_choices(inputs.columns, True)
                if choice == "default"
            ]
            if kept:
                raised.append(
                    {
                        "id": rule.id,
                        "kind": rule.kind,
                        "check_ids": [],
                        "measured": len(kept),
                        "threshold": 0,
                        "columns": kept,
                    }
                )
        elif rule.kind == "leakage_suspects":
            flagged = [
                {"column": name, "position": meta.get("position")}
                for name, meta in _ordered_columns(inputs.columns)
                if meta.get("leakage_suspect")
            ]
            if flagged:
                raised.append(
                    {
                        "id": rule.id,
                        "kind": rule.kind,
                        "check_ids": [],
                        "measured": len(flagged),
                        "threshold": 0,
                        "columns": flagged,
                    }
                )
    return raised


def decide_verdict(
    gate_failed: bool, score: Fraction | None, ready_min: Fraction, warned: bool
) -> tuple[str, list[str]]:
    """Spec section 8: a failed gate gives Not ready at any score. Then a score below the
    threshold, or a warning, gives Ready with fixes."""
    if gate_failed:
        return NOT_READY, ["gate_failed"]
    reasons: list[str] = []
    if score is None:
        reasons.append("score_not_measurable")
    elif score < ready_min:
        reasons.append("score_below_threshold")
    if warned:
        reasons.append("warnings")
    return (READY_WITH_FIXES if reasons else READY), reasons


def _use_case_result(
    use_case: UseCase, inputs: ScoreInputs, catalogue: CheckCatalogue
) -> dict[str, Any]:
    dims = {entry.id: entry.dimension for entry in catalogue.entries}
    masked = masked_pii_columns(inputs.columns)
    after, after_exact = _score(use_case, inputs.findings_after, dims, masked)
    before, _ = _score(use_case, inputs.findings_before, dims, masked)
    gates = [_GATES[gate.kind](gate, inputs) for gate in use_case.gates]
    failed = [found for found in gates if not found["met"]]
    warnings = _warnings(use_case, after, inputs)
    ready_min = Fraction(Decimal(repr(use_case.ready_min_score)))
    verdict, reasons = decide_verdict(bool(failed), after_exact, ready_min, bool(warnings))
    return {
        "use_case": use_case.use_case,
        "title": use_case.title,
        "config": {"file": use_case.file, "version": use_case.version, "sha256": use_case.sha256},
        "verdict": verdict,
        "verdict_label": LABELS[verdict],
        "verdict_reasons": reasons,
        "verdict_moved_by_warnings": reasons == ["warnings"],
        "first_failed_gate": failed[0]["id"] if failed else None,
        # Failed gates first, each group in the order of the config (spec scenario 5).
        "gates": failed + [found for found in gates if found["met"]],
        "warnings": warnings,
        "score": {
            "ready_min_score": _number(use_case.ready_min_score),
            "before": before,
            "after": after,
        },
        "findings_stage": FINDINGS_STAGE,
        "export_mark": use_case.export_mark,
        "cannot_tell": [{"id": key, "text": text} for key, text in use_case.cannot_tell],
        "dimensions_cannot_tell": list(use_case.cannot_tell_dimensions),
    }


def score_readiness(inputs: ScoreInputs, config: LoadedConfig) -> dict[str, Any]:
    """The whole `scores.json` document for the use cases of the run."""
    catalogue = load_check_catalogue(config)
    for document in (inputs.findings_before, inputs.findings_after):
        try:
            recorded = document["config"]["checks"]["sha256"]
        except (KeyError, TypeError):
            recorded = None
        if recorded != catalogue.sha256:
            raise EngineError(ErrorCode.SCORE_CONFIG_MISMATCH)
    known = load_ingest_settings(config).use_cases
    chosen = list(inputs.run_inputs.get("use_cases") or [])
    if not set(chosen) <= set(known):
        raise EngineError(ErrorCode.SCORE_INPUT_INVALID)
    scored = [case for case in known if case in chosen] if chosen else list(known)
    use_cases = [load_use_case(config, case) for case in scored]
    results = [_use_case_result(case, inputs, catalogue) for case in use_cases]
    return {
        "schema_version": SCHEMA_VERSION,
        "what_this_is": WHAT_THIS_IS,
        "engine_version": __version__,
        "use_cases": {
            "chosen": chosen,
            "scored": scored,
            "basis": "chosen" if chosen else "none_chosen_all_scored",
        },
        "inputs": dict(sorted(inputs.input_hashes.items())),
        "checks_config": {"version": catalogue.version, "sha256": catalogue.sha256},
        "results": results,
    }


def scores_bytes(document: Mapping[str, Any]) -> bytes:
    return (json.dumps(document, sort_keys=True, indent=2) + "\n").encode("utf-8")
