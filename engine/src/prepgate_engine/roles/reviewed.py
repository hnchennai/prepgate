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

Column names are header text, so nothing in here is ever logged, and the record does
not print its names.
"""

import json
from dataclasses import dataclass, field, fields

from prepgate_engine.context import INSPECT_FINGERPRINT, PROTECTED_HEADER, ColumnMeta, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.roles.match import LEAKAGE_BY_KEYWORD, LEAKAGE_BY_OUTCOME, LEAKAGE_BY_ROLE
from prepgate_engine.settings import Dictionary, load_dictionary

MAX_REVIEWED_BYTES = 4 * 1024 * 1024
MAX_NAME_CHARS = 256
# A person looked at the column and said it has no role. Not a role id of the dictionary.
ROLE_NONE = "none"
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
    return ColumnChoice(
        action=action,
        reason=reason,
        pii_class=pii_class if isinstance(pii_class, str) else None,
        cleared=cleared if isinstance(cleared, bool) else None,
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
    """Write the confirmed roles into the column metadata. Returns how many there are.

    The flags that follow from a role follow the confirmed role: protected, and leakage
    suspect by the role or by the role and the outcome's meaning. A leakage flag that
    came from a header keyword stays.
    """
    reviewed = ctx.reviewed
    if reviewed is None:
        return 0
    known = {role.id: role for role in load_dictionary(ctx.config).roles}
    meaning = ctx.run_inputs.outcome_meaning
    chosen: dict[str, str] = {**dict.fromkeys(reviewed.no_role, ROLE_NONE), **reviewed.roles}
    for name, role_id in chosen.items():
        meta = ctx.columns.get(name)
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
        if role is not None and role.leakage_suspect:
            meta.leakage_suspect, meta.leakage_basis = True, LEAKAGE_BY_ROLE
        elif role is not None and meaning is not None and meaning in role.leakage_when_outcome:
            meta.leakage_suspect, meta.leakage_basis = True, LEAKAGE_BY_OUTCOME
        elif meta.leakage_basis != LEAKAGE_BY_KEYWORD:
            meta.leakage_suspect, meta.leakage_basis = False, None
    return len(reviewed.roles)
