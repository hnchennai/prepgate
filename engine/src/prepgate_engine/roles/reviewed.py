# SPDX-License-Identifier: Apache-2.0
"""Reviewed columns: the roles a person confirmed, read from a `columns.json`.

The file is the draft that Inspect wrote, edited on the review screen or by hand. This
slice reads one field of it, `role`:
- a role id of the dictionary confirms that role;
- `"none"` says the column has no role, so the engine's suggestion is not used;
- null, or no `role` key, confirms nothing, and a high-band suggestion is still used.
Slice 3a-2 reads four more fields, for Apply:
- `masking_action`: what to do with the column. Null means the default for its class. A
  word the engine does not know is kept as it is, and the mask step falls back to the
  class default: a typing mistake must never leave a PII column unmasked.
- `keep_reason`: the reason a person typed for keeping a PII column.
- `pii_class`: a person may set one of the eight masking classes. Anything else in this
  field is ignored and detection stands.
- `pii_cleared`: a person may un-clear a column (false). Nobody can clear one by hand.
Slice 3b-1 reads one more:
- `description`: what a person typed about the column (D39, D60). Optional. It is held
  to the keep reason's rules where it is used. Text or null, else the file is refused.

Column names are header text, so nothing in here is ever logged, and the record does
not print its names.
"""

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, fields

from prepgate_engine.context import INSPECT_FINGERPRINT, PROTECTED_HEADER, ColumnMeta, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.roles.match import LEAKAGE_BY_KEYWORD, LEAKAGE_BY_OUTCOME, LEAKAGE_BY_ROLE
from prepgate_engine.settings import Dictionary, load_dictionary

MAX_REVIEWED_BYTES = 4 * 1024 * 1024
MAX_NAME_CHARS = 256
# A person looked at the column and said it has no role. Not a role id of the dictionary.
ROLE_NONE = "none"
# The dictionary's role for the outcome. The column named the outcome at upload holds it,
# confirmed with no click, and no other column may (D61 as amended, 21 Dec 2026).
OUTCOME_ROLE = "outcome"
_COLUMN_KEYS = frozenset({*(item.name for item in fields(ColumnMeta)), INSPECT_FINGERPRINT})


MAX_ACTION_CHARS = 64
# What stands for a `masking_action` that is not text at all. No action has this name.
ACTION_UNREADABLE = "(unreadable)"


@dataclass(frozen=True)
class ColumnChoice:
    """What the reviewed file says about masking one column. Nothing here is checked yet:
    `pii.actions` decides what each field means, and falls back to the safe side."""

    # repr=False all through: a person typed these.
    action: str | None = field(default=None, repr=False)
    reason: str | None = field(default=None, repr=False)
    pii_class: str | None = field(default=None, repr=False)
    cleared: bool | None = field(default=None, repr=False)
    description: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ReviewedColumns:
    # repr=False: a column name is header text, and header text is file content.
    names: frozenset[str] = field(repr=False)
    roles: dict[str, str] = field(repr=False)  # column name -> confirmed role id
    no_role: frozenset[str] = field(default=frozenset(), repr=False)  # confirmed: no role
    choices: dict[str, ColumnChoice] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class ApplyReview:
    """What Apply starts from: the reviewed file, and what Inspect recorded per column."""

    reviewed: ReviewedColumns = field(repr=False)
    # column name -> the PII class in the `columns.json` that Inspect wrote.
    inspect_classes: dict[str, str | None] = field(repr=False)


def _choice(entry: dict[str, object]) -> ColumnChoice:
    action = entry.get("masking_action")
    if action is not None and (not isinstance(action, str) or len(action) > MAX_ACTION_CHARS):
        action = ACTION_UNREADABLE
    reason = entry.get("keep_reason")
    if reason is not None and not isinstance(reason, str):
        reason = ""  # not text: it reads as an empty reason, which is refused where one is needed
    pii_class = entry.get("pii_class")
    cleared = entry.get("pii_cleared")
    description = entry.get("description")
    if description is not None and not isinstance(description, str):
        raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
    return ColumnChoice(
        action=action,
        reason=reason,
        pii_class=pii_class if isinstance(pii_class, str) else None,
        cleared=cleared if isinstance(cleared, bool) else None,
        description=description,
    )


def made_for(data: bytes, fingerprint: str) -> bool:
    """True when every column of a reviewed file carries this Inspect's fingerprint. A
    file that cannot be read here is refused by `read_reviewed_columns`."""
    try:
        raw = json.loads(data)
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(raw, dict)
        and bool(raw)
        and all(
            isinstance(entry, dict) and entry.get(INSPECT_FINGERPRINT) == fingerprint
            for entry in raw.values()
        )
    )


def read_reviewed_columns(data: bytes, dictionary: Dictionary, max_columns: int) -> ReviewedColumns:
    """Check a reviewed `columns.json`. Anything unexpected is refused, with a fixed message."""
    raw: object = None
    if len(data) <= MAX_REVIEWED_BYTES:
        try:
            raw = json.loads(data)
        except (ValueError, RecursionError):  # bad JSON, or JSON nested too deep to read
            raw = None
    if not isinstance(raw, dict) or not raw or len(raw) > max_columns:
        raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
    known = {role.id: role for role in dictionary.roles}
    if ROLE_NONE in known:
        raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
    roles: dict[str, str] = {}
    no_role: set[str] = set()
    choices: dict[str, ColumnChoice] = {}
    for name, entry in raw.items():
        if not name or len(name) > MAX_NAME_CHARS:
            raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
        if not isinstance(entry, dict) or not set(entry) <= _COLUMN_KEYS:
            raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
        choices[name] = _choice(entry)
        role = entry.get("role")
        if role is None:
            continue
        if role == ROLE_NONE:
            no_role.add(name)
            continue
        if not isinstance(role, str) or role not in known:
            raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
        if not known[role].multiple and role in roles.values():
            raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
        roles[name] = role
    return ReviewedColumns(
        names=frozenset(raw), roles=roles, no_role=frozenset(no_role), choices=choices
    )


def apply_reviewed_roles(ctx: RunContext) -> int:
    """Write the confirmed roles into the column metadata. Returns how many there are."""
    reviewed = ctx.reviewed
    if reviewed is None:
        return 0
    confirm_roles(
        ctx.columns, reviewed, load_dictionary(ctx.config), ctx.run_inputs.outcome_meaning
    )
    return len(reviewed.roles)


def outcome_confirmed(columns: Mapping[str, ColumnMeta]) -> ReviewedColumns:
    """The outcome role, confirmed for the column named the outcome at upload, as a
    review would confirm it (D61 as amended). Empty when no outcome is named."""
    named = frozenset(name for name, meta in columns.items() if meta.outcome)
    return ReviewedColumns(names=named, roles=dict.fromkeys(named, OUTCOME_ROLE))


def outcome_role_elsewhere(roles: Mapping[str, str | None], outcome: Collection[str]) -> bool:
    """True when a column other than the named outcome holds the outcome role. Apply
    refuses such a review (`confirm_outcome_role`), and the server reads such a saved
    file as unreadable, by this one rule. `roles` maps column name to role id."""
    return any(role == OUTCOME_ROLE and name not in outcome for name, role in roles.items())


def confirm_outcome_role(ctx: RunContext) -> int:
    """Write the outcome role into the outcome column's metadata, after the reviewed
    roles. A reviewed file that gives the outcome role to another column is refused.
    Returns how many columns took it: 1, or 0 when no outcome is named."""
    roles = {name: meta.role for name, meta in ctx.columns.items()}
    named = {name for name, meta in ctx.columns.items() if meta.outcome}
    if outcome_role_elsewhere(roles, named):
        raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
    fixed = outcome_confirmed(ctx.columns)
    confirm_roles(ctx.columns, fixed, load_dictionary(ctx.config), ctx.run_inputs.outcome_meaning)
    return len(fixed.roles)


def confirm_roles(
    columns: dict[str, ColumnMeta],
    reviewed: ReviewedColumns,
    dictionary: Dictionary,
    meaning: str | None,
) -> None:
    """The confirmed roles, written into `columns`. Apply and the review screen both use
    this, so the flags the screen shows are the flags Apply sets.

    The flags that follow from a role follow the confirmed role: protected, and leakage
    suspect by the role or by the role and the outcome's meaning. A leakage flag that
    came from a header keyword stays.
    """
    known = {role.id: role for role in dictionary.roles}
    chosen: dict[str, str] = {**dict.fromkeys(reviewed.no_role, ROLE_NONE), **reviewed.roles}
    for name, role_id in chosen.items():
        meta = columns.get(name)
        if meta is None:
            raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
        role = known.get(role_id)
        meta.role = role_id
        if role is None:
            # "none" rejects the suggested role. It does not say the column is safe, so
            # the protected and leakage flags the suggestion set stay as they are.
            continue
        # A protected word in the header keeps its flag, whatever role was confirmed.
        meta.protected = role.protected or PROTECTED_HEADER in meta.pii_flags
        if role.leakage_suspect:
            meta.leakage_suspect, meta.leakage_basis = True, LEAKAGE_BY_ROLE
        elif meaning is not None and meaning in role.leakage_when_outcome:
            meta.leakage_suspect, meta.leakage_basis = True, LEAKAGE_BY_OUTCOME
        elif meta.leakage_basis != LEAKAGE_BY_KEYWORD:
            meta.leakage_suspect, meta.leakage_basis = False, None
