# SPDX-License-Identifier: Apache-2.0
"""The review of a run as Apply would take it (slice 3b-1).

The engine server answers `GET /runs/{id}/review` and checks `PUT /runs/{id}/review`
with this module. The command line takes its plans from here too. Everything a column
shows comes from the functions Apply's review and mask steps use (`pii.actions`,
`roles.reviewed`): the plans, the keep reason and description rules, the cleared rule,
the confirmed roles and their flags, and the residual scan's rule. Nothing here is a
second copy of a rule.

What Inspect recorded is its `columns.json`, keyed by column name. HTTP carries
positions only: a name is never in a body, a problem or a log line. The reviewed file is
keyed by name, as `roles/reviewed.py` reads it.
"""

import dataclasses
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from prepgate_engine.context import INSPECT_FINGERPRINT, ColumnMeta
from prepgate_engine.errors import ErrorCode
from prepgate_engine.pii.actions import (
    ACTIONS,
    DESCRIPTION_CODES,
    DROP,
    KEEP_REASON_CODES,
    MASKING_CLASSES,
    TEXT_CLASSES,
    ColumnPlan,
    Problem,
    build_plans,
    cleared_after_review,
    description_problems,
    judge_typed_texts,
    keep_reason_problems,
    needs_review_after,
    offered,
    residual_redacts,
    typed,
    typed_text_fault,
    unsure_defaults,
)
from prepgate_engine.pii.config import Recognisers
from prepgate_engine.pii.text_scanner import TextScanner
from prepgate_engine.pii.tokens import MaskingSettings
from prepgate_engine.roles.reviewed import (
    OUTCOME_ROLE,
    ROLE_NONE,
    ColumnChoice,
    ReviewedColumns,
    confirm_roles,
    outcome_confirmed,
)
from prepgate_engine.settings import Dictionary

SCHEMA = 1
# `why` codes, in the contract's order (D56).
WHY = ("pii", "needs_review", "free_text", "protected", "residual")
GROUP_DECISION = "decision"
GROUP_OTHER = "other"
FREE_TEXT_TYPE = "free_text"
# The fields of one column of a draft (`PUT`). Only `position` is needed.
DRAFT_KEYS = frozenset(
    {"position", "role", "pii_class", "masking_action", "keep_reason", "description", "pii_cleared"}
)
_TEXT_FIELDS = ("role", "pii_class", "masking_action", "keep_reason", "description")
# The most a GET body can be, at the caps: 1000 columns, each with two typed texts of 200
# four-byte characters. Measured by `tests/test_review_state.py`; written into the
# contract so the web sets its read cap for this route (3b-1 fix round 1, item 5).
MAX_GET_BODY_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class Recorded:
    """What Inspect recorded: its `columns.json`, and the names in file order."""

    columns: Mapping[str, Mapping[str, Any]]
    names: tuple[str, ...]

    @property
    def fingerprint(self) -> str | None:
        found = {meta.get(INSPECT_FINGERPRINT) for meta in self.columns.values()}
        return found.pop() if len(found) == 1 else None


def recorded_columns(data: bytes) -> Recorded:
    """Inspect's `columns.json`, its names put in file order (its `position`). ValueError
    when it is not a JSON object of column objects."""
    raw = json.loads(data)
    if not isinstance(raw, dict) or not raw or not all(isinstance(m, dict) for m in raw.values()):
        raise ValueError
    names = tuple(sorted(raw, key=lambda name: raw[name].get("position") or 0))
    return Recorded(columns=raw, names=names)


def plans_for(
    recorded: Recorded,
    reviewed: ReviewedColumns | None,
    recognisers: Recognisers,
    settings: MaskingSettings,
) -> list[ColumnPlan]:
    """One plan per column, in file order: what Apply's review step decides for the
    choices of `reviewed` on the columns Inspect recorded. The command line checks a
    reviewed file with these before Apply starts, and the review screen shows them."""
    columns, names = recorded.columns, list(recorded.names)
    classes = {name: columns[name].get("pii_class") for name in names}
    unsure = unsure_defaults(
        names,
        classes,
        {name: columns[name].get("pii_basis") or [] for name in names},
        {name: bool(columns[name].get("needs_review")) for name in names},
        settings,
        {name: columns[name].get("type") for name in names},
    )
    suggested = {name: columns[name].get("suggested_action") for name in names}
    return build_plans(names, classes, suggested, reviewed, recognisers, unsure)


def blocking(
    plans: list[ColumnPlan],
    reviewed: ReviewedColumns | None,
    settings: MaskingSettings,
    scanner: TextScanner,
) -> list[Problem]:
    """What would make Apply refuse, in position order: the problems Apply's own checks
    (`check_keep_reasons`, `check_descriptions`) raise the first of."""
    _judge_all(reviewed, settings, scanner)
    found = keep_reason_problems(plans, reviewed, settings, scanner)
    found += description_problems(plans, reviewed, settings, scanner)
    return sorted(found, key=lambda problem: problem.position)


def _judge_all(
    reviewed: ReviewedColumns | None, settings: MaskingSettings, scanner: TextScanner
) -> None:
    """Every typed text of the review judged in one pass, before the per-column checks."""
    if reviewed is None:
        return
    texts: list[str | None] = []
    for choice in reviewed.choices.values():
        texts += [choice.reason, choice.description]
    judge_typed_texts(texts, settings.reason_max_chars, scanner)


def _defaults(reviewed: ReviewedColumns | None) -> ReviewedColumns | None:
    """The same review with no action chosen: what each column gets by default."""
    if reviewed is None:
        return None
    choices = {
        name: dataclasses.replace(choice, action=None, reason=None)
        for name, choice in reviewed.choices.items()
    }
    return dataclasses.replace(reviewed, choices=choices)


def _protected(recorded: Recorded, reviewed: ReviewedColumns | None, dictionary: Dictionary):
    """The protected flag of each column once the confirmed roles are taken in, as
    Apply's review step sets it (`confirm_roles`, then the outcome role)."""
    metas = {
        name: ColumnMeta(
            protected=bool(meta.get("protected")),
            pii_flags=list(meta.get("pii_flags") or []),
            leakage_basis=meta.get("leakage_basis"),
            outcome=meta.get("outcome") is True,
        )
        for name, meta in recorded.columns.items()
    }
    if reviewed is not None:
        confirm_roles(metas, reviewed, dictionary, None)
    confirm_roles(metas, outcome_confirmed(metas), dictionary, None)
    return {name: meta.protected for name, meta in metas.items()}


def review_body(
    recorded: Recorded,
    reviewed: ReviewedColumns | None,
    dictionary: Dictionary,
    recognisers: Recognisers,
    settings: MaskingSettings,
    scanner: TextScanner,
    not_editable_because: str | None,
) -> dict[str, object]:
    """The body of `GET /runs/{id}/review`, in the contract's shape."""
    _judge_all(reviewed, settings, scanner)
    plans = plans_for(recorded, reviewed, recognisers, settings)
    defaults = plans_for(recorded, _defaults(reviewed), recognisers, settings)
    # With no review at all: the group a column starts in (3b-2 fix round 1, item 1).
    untouched = plans_for(recorded, None, recognisers, settings)
    protected = _protected(recorded, reviewed, dictionary)
    protected_untouched = _protected(recorded, None, dictionary)
    columns: list[dict[str, object]] = []
    outcome: int | None = None
    whole_residual = 0
    confirmed_roles = 0
    for plan, default, first in zip(plans, defaults, untouched, strict=True):
        meta = recorded.columns[plan.name]
        choice = reviewed.choices.get(plan.name, ColumnChoice()) if reviewed else ColumnChoice()
        position = plan.index + 1
        if meta.get("outcome") is True:
            outcome = position
        preview = meta.get("residual_preview")
        residual = None
        if isinstance(preview, dict) and preview.get("cells") and residual_redacts(plan):
            residual = {"cells": preview["cells"], "whole_column": preview["whole_column"]}
            whole_residual += bool(preview["whole_column"])
        codes = _why(meta, choice, plan, protected[plan.name], residual is not None)
        # A choice can add a column to "Needs a decision" (a class given), never take it
        # out: D65 settling `needs_review`, or a Drop clearing `residual`, leaves it there.
        first_codes = _why(
            meta,
            ColumnChoice(),
            first,
            protected_untouched[plan.name],
            isinstance(preview, dict) and bool(preview.get("cells")) and residual_redacts(first),
        )
        suggestion = meta.get("role_suggestion")
        if isinstance(suggestion, dict) and suggestion.get("role") == OUTCOME_ROLE:
            # Never offered: only the outcome named at upload holds it (D61 as amended).
            suggestion = None
        role = None
        if position == outcome:
            role = OUTCOME_ROLE  # fixed, and confirmed with no click
        elif reviewed is not None:
            role = reviewed.roles.get(plan.name)
            if plan.name in reviewed.no_role:
                role = ROLE_NONE
        confirmed_roles += role not in (None, ROLE_NONE)
        reason = _shown(choice.reason, settings, scanner)
        description = _shown(choice.description, settings, scanner)
        columns.append(
            {
                "position": position,
                "group": GROUP_DECISION if codes or first_codes else GROUP_OTHER,
                "why": codes,
                "detected_class": meta.get("pii_class"),
                "pii_class": plan.pii_class,
                "class_source": plan.class_source,
                # The class saved in the review, even when it is the detected one (D65):
                # `class_source` cannot show that (3b-2 fix round 1, item 2).
                "class_choice": choice.pii_class if choice.pii_class in MASKING_CLASSES else None,
                "cleared": cleared_after_review(
                    bool(meta.get("pii_cleared")), choice, plan.pii_class
                ),
                "default_action": default.action,
                "masking_action": plan.action,
                "action_source": plan.source,
                "offered_actions": list(offered(plan.pii_class)),
                "needs_reason": plan.needs_reason,
                "residual": residual,
                "role_suggestion": (
                    {"role": suggestion.get("role"), "band": suggestion.get("band")}
                    if isinstance(suggestion, dict)
                    else None
                ),
                "role": role,
                "keep_reason": reason,
                "keep_reason_withheld": reason is None and typed(choice.reason) is not None,
                "description": description,
                "description_withheld": (
                    description is None and typed(choice.description) is not None
                ),
            }
        )
    problems = blocking(plans, reviewed, settings, scanner)
    return {
        "schema": SCHEMA,
        "editable": not_editable_because is None,
        "not_editable_because": not_editable_because,
        "outcome_position": outcome,
        "columns": columns,
        "blocking": [
            {"position": p.position, "code": p.code.value, "field": p.field} for p in problems
        ],
        "summary": {
            "columns": len(plans),
            # Masked in place, and redacted whole by the residual rule (D33). A dropped
            # column is counted under `dropped` only.
            "masked": sum(plan.masks and plan.action != DROP for plan in plans) + whole_residual,
            "kept_with_reason": sum(plan.kept_with_reason for plan in plans),
            "dropped": sum(plan.action == DROP for plan in plans),
            "roles_confirmed": confirmed_roles,
        },
    }


def _why(
    meta: Mapping[str, Any], choice: ColumnChoice, plan: ColumnPlan, protected: bool, residual: bool
) -> list[str]:
    """The `why` codes of one column, in the contract's order (D56)."""
    why = {
        "pii": plan.pii_class is not None,
        "needs_review": needs_review_after(bool(meta.get("needs_review")), choice, plan),
        "free_text": plan.pii_class in TEXT_CLASSES or meta.get("type") == FREE_TEXT_TYPE,
        "protected": protected,
        "residual": residual,
    }
    return [code for code in WHY if why[code]]


def _shown(text: str | None, settings: MaskingSettings, scanner: TextScanner) -> str | None:
    """Typed text as GET sends it: trimmed, and None when it breaks the rules. A file the
    engine did not write, or a config changed since the save, can hold such text; it is
    never sent back (fix round 1, item 1). Its code stays in `blocking`."""
    text = typed(text)
    if text is None or typed_text_fault(text, settings.reason_max_chars, scanner) is not None:
        return None
    return text


def _untouched(
    recorded: Recorded, recognisers: Recognisers, settings: MaskingSettings
) -> dict[int, dict[str, object]]:
    """What the review shows for the outcome column with no choice made: the only class,
    action and cleared flag an entry for it may carry (D61). Keyed by position."""
    plans = plans_for(recorded, None, recognisers, settings)
    return {
        plan.index + 1: {
            "pii_class": plan.pii_class,
            "masking_action": plan.action,
            "pii_cleared": cleared_after_review(
                bool(recorded.columns[plan.name].get("pii_cleared")), ColumnChoice(), plan.pii_class
            ),
        }
        for plan in plans
        if recorded.columns[plan.name].get("outcome") is True
    }


# --- PUT: the draft ---


class _Duplicate(ValueError):
    pass


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise _Duplicate
    return found


def _no_constant(_: str) -> object:
    raise ValueError  # NaN and Infinity are not JSON


def _problem(position: object, field: str | None, code: ErrorCode) -> dict[str, object]:
    return {
        "position": position if type(position) is int else None,
        "field": field,
        "code": code.value,
    }


@dataclass(frozen=True)
class Draft:
    """A checked draft: the reviewed file to write, or None and every problem. `columns`
    counts the entries the draft carried, for the log line."""

    data: bytes | None
    problems: list[dict[str, object]]
    columns: int


def read_draft(
    body: bytes,
    recorded: Recorded,
    dictionary: Dictionary,
    recognisers: Recognisers,
    settings: MaskingSettings,
    scanner: TextScanner,
) -> Draft:
    """Check a whole draft. Every problem is listed, in position order. A problem names
    a position, a field and an engine code, never the text. A keep with no reason is not
    a problem here: it is saved and shows in `blocking`.

    The outcome column (D61 as amended) holds the outcome role whatever the draft says.
    An entry for it may carry a description. Its role may be null or the outcome role;
    its class, action and cleared flag null or what the review shows for it untouched; its
    keep reason null. It is written with its description and no other choice. No other
    column may take the outcome role."""
    shape = Draft(None, [_problem(None, None, ErrorCode.REVIEW_INVALID)], 0)
    try:
        raw = json.loads(body, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return shape
    if (
        not isinstance(raw, dict)
        or set(raw) != {"schema", "columns"}
        or type(raw["schema"]) is not int
        or raw["schema"] != SCHEMA
        or not isinstance(raw["columns"], list)
        or len(raw["columns"]) > len(recorded.names)
    ):
        return shape
    known = {role.id: role for role in dictionary.roles}
    count = len(recorded.names)
    judge_typed_texts(
        [
            entry.get(field)
            for entry in raw["columns"]
            if isinstance(entry, dict)
            for field in ("keep_reason", "description")
            if isinstance(entry.get(field), str)
        ],
        settings.reason_max_chars,
        scanner,
    )
    untouched = _untouched(recorded, recognisers, settings)
    problems: list[dict[str, object]] = []
    seen: set[int] = set()
    entries: dict[int, dict[str, Any]] = {}
    for entry in raw["columns"]:
        if not isinstance(entry, dict) or "position" not in entry:
            problems.append(_problem(None, None, ErrorCode.REVIEW_INVALID))
            continue
        position = entry["position"]
        if type(position) is not int or not 1 <= position <= count:
            problems.append(_problem(position, "position", ErrorCode.REVIEW_INVALID))
            continue
        if position in seen:
            problems.append(_problem(position, "position", ErrorCode.REVIEW_INVALID))
            entries.pop(position, None)
            continue
        seen.add(position)
        if not set(entry) <= DRAFT_KEYS:
            problems.append(_problem(position, None, ErrorCode.REVIEW_INVALID))
            continue
        entries[position] = entry
        problems += _field_problems(position, entry, recorded, known, settings, scanner)
        problems += _outcome_problems(position, entry, untouched)

    # A role the dictionary allows once, given to two columns: each of them is refused.
    by_role: dict[str, list[int]] = {}
    for position, entry in entries.items():
        role = entry.get("role")
        if isinstance(role, str) and role in known and not known[role].multiple:
            by_role.setdefault(role, []).append(position)
    for places in by_role.values():
        if len(places) > 1:
            problems += [_problem(place, "role", ErrorCode.REVIEW_INVALID) for place in places]

    entered = len(raw["columns"])
    if problems:
        unique = list({(p["position"], p["field"], p["code"]): p for p in problems}.values())
        return Draft(None, sorted(unique, key=_problem_order), entered)
    fingerprint = recorded.fingerprint
    if fingerprint is None:
        raise ValueError
    document: dict[str, dict[str, object]] = {}
    for position, name in enumerate(recorded.names, start=1):
        entry = entries.get(position, {})
        if position in untouched:
            entry = {"description": entry.get("description")}
        document[name] = {
            "role": entry.get("role"),
            "pii_class": entry.get("pii_class"),
            "masking_action": entry.get("masking_action"),
            "keep_reason": typed(entry.get("keep_reason")),
            "description": typed(entry.get("description")),
            "pii_cleared": entry.get("pii_cleared"),
            INSPECT_FINGERPRINT: fingerprint,
        }
    data = (json.dumps(document, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()
    return Draft(data, [], entered)


def _outcome_problems(
    position: int, entry: Mapping[str, Any], untouched: Mapping[int, Mapping[str, object]]
) -> list[dict[str, object]]:
    """D61 as amended. The outcome column's role is fixed and only its description may
    change; no other column takes the outcome role. The description is held to the typed
    text rules by `_field_problems`, as on any column."""
    if position not in untouched:
        if entry.get("role") == OUTCOME_ROLE:
            return [_problem(position, "role", ErrorCode.REVIEW_INVALID)]
        return []
    shown = untouched[position]
    found = []
    if entry.get("role") not in (None, OUTCOME_ROLE):
        found.append("role")
    for field in ("pii_class", "masking_action", "pii_cleared"):
        if entry.get(field) is not None and entry.get(field) != shown[field]:
            found.append(field)
    value = entry.get("keep_reason")
    if value is not None and (not isinstance(value, str) or typed(value) is not None):
        found.append("keep_reason")
    return [_problem(position, field, ErrorCode.REVIEW_INVALID) for field in found]


def _problem_order(problem: Mapping[str, object]) -> tuple[bool, int]:
    position = problem["position"]
    return (position is None, position if isinstance(position, int) else 0)


def _field_problems(
    position: int,
    entry: Mapping[str, Any],
    recorded: Recorded,
    known: Mapping[str, Any],
    settings: MaskingSettings,
    scanner: TextScanner,
) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    for field in _TEXT_FIELDS:
        if entry.get(field) is not None and not isinstance(entry[field], str):
            found.append(_problem(position, field, ErrorCode.REVIEW_INVALID))
    cleared = entry.get("pii_cleared")
    if cleared is not None and cleared is not False:
        # A person may un-clear a column. Nobody clears one by hand.
        found.append(_problem(position, "pii_cleared", ErrorCode.REVIEW_INVALID))
    if found:
        return found
    role = entry.get("role")
    if role is not None and role != ROLE_NONE and role not in known:
        found.append(_problem(position, "role", ErrorCode.REVIEW_INVALID))
    pii_class = entry.get("pii_class")
    if pii_class is not None and pii_class not in MASKING_CLASSES:
        found.append(_problem(position, "pii_class", ErrorCode.REVIEW_INVALID))
        pii_class = None
    # The class after this draft: the one given, else the one detection found.
    name = recorded.names[position - 1]
    effective = pii_class or recorded.columns[name].get("pii_class")
    action = entry.get("masking_action")
    if action is not None and (action not in ACTIONS or action not in offered(effective)):
        found.append(_problem(position, "masking_action", ErrorCode.REVIEW_INVALID))
    for field, codes in (("keep_reason", KEEP_REASON_CODES), ("description", DESCRIPTION_CODES)):
        text = typed(entry.get(field))
        fault = None if text is None else typed_text_fault(text, settings.reason_max_chars, scanner)
        if fault is not None:
            found.append(_problem(position, field, codes[fault]))
    return found
