# SPDX-License-Identifier: Apache-2.0
"""The readiness config: one file per use case, `config/readiness/<use_case>.yaml`.

Every gate, weight, threshold, warning rule and cannot-tell item lives in that file. The
code knows the kinds of gate and warning, what each kind measures, and a few limits that
config cannot move:
- a gate or a lost point names checks of the catalogue, never another id;
- VAL-001 is never weighted together with a more specific check for the same column
  (so no overlap is counted twice), so a file that weights VAL-001 must list them all;
- a share is between 0 and 1, a weight between 0 and 100, the ready score 0 to 100.
A file that breaks one is refused with `CONFIG_VALUE_INVALID`, and the log names it.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from prepgate_engine.config import LoadedConfig
from prepgate_engine.settings import (
    CheckCatalogue,
    _file,
    _invalid,
    _Reader,
    _Refused,
    load_check_catalogue,
    load_dictionary,
)

READINESS_DIR = "readiness"

# The more specific checks VAL-001 must give way to (decision 7 of slice 4a).
VAL_001 = "VAL-001"
SPECIFIC_FOR_VAL_001 = frozenset(
    {"VAL-002", "VAL-003", "VAL-020", "VAL-021", "VAL-022", "VAL-023", "VAL-024", "VAL-025"}
    | {"VAL-026"}
)

_ID = re.compile(r"[a-z][a-z0-9_]{0,63}")
_TEXT = re.compile(r"[A-Za-z0-9 ,.()'%/-]{1,160}")
MAX_WEIGHT = 100.0

# What the mask step can leave in a column (`masked_as` in columns.json).
MASKED_AS_VALUES = (
    "token",
    "partial",
    "redacted",
    "dropped",
    "text_replaced",
    "none",
    "cells_redacted",
)

# Gate kinds. Each maps its keys to how they are read. "links" is optional for kinds that
# measure a check. A gate on masking choices or roles rests on no check: it links none and
# names its evidence instead (fix round 1, S1). The identifier gate links the format checks
# of the classes it reads. Every gate has a plain "what it needs" line (slice 4b, spec D69):
# the web shows it under a failed gate. scores.json does not carry it.
_COMMON = {"id", "name", "kind", "needs"}
GATE_KINDS: dict[str, dict[str, str]] = {
    "direct_identifiers_masked": {
        "links": "checks",
        "classes": "names",
        "masked_as": "masked_as",
        "include_free_text": "bool",
        "kept_hits_exempt_classes": "names_or_empty",
    },
    "unique_key": {
        "check": "check",
        "role": "role",
        "max_share": "share",
        "count_export_losses": "bool",
    },
    "outcome_named": {"check": "check"},
    "outcome_filled": {"check": "check", "min_share": "share", "count_export_losses": "bool"},
    # The number of classes is VAL-030's own parameter, read from the catalogue.
    "outcome_classes": {"check": "check", "more_than_required_passes": "bool"},
    "roles_filled": {
        "check": "check",
        "roles": "roles",
        "any_of_roles": "role_groups",
        "min_share": "share",
        "count_export_losses": "bool",
        "accept_detected": "bool",
    },
    "protected_choice": {"default_counts": "bool"},
    "free_text_action": {
        "free_text_classes": "names",
        "free_text_types": "names",
        "default_counts": "bool",
    },
    "roles_confirmed_share": {
        "min_share": "share",
        "count_suggestions": "bool",
        "role_none_counts": "bool",
        # Slice 3b-1 (D60): a column with a description counts as one with a role.
        "description_counts": "bool",
    },
    "check_share": {
        "check": "check",
        "roles": "roles",
        "share": "share_kind",
        "accept_detected": "bool",
    },
}
# Keys a kind may have besides its own. The free-text part of the identifier gate is
# needed only when `include_free_text` is true. A check_share gate has one bound.
_OPTIONAL: dict[str, dict[str, str]] = {
    "direct_identifiers_masked": {
        "free_text_classes": "names",
        "free_text_types": "names",
        "free_text_masked_as": "masked_as",
        "may_hold_names_fails": "bool",
    },
    "check_share": {"min_share": "share", "max_share": "share"},
}
SHARE_KINDS = ("valid_over_rows", "fail_over_examined", "pass_over_examined")
WARNING_KINDS = {
    "check_pass_share_below": {"min_pass_share": "share"},
    "protected_choice_default": {},
    "leakage_suspects": {},
}


@dataclass(frozen=True)
class Gate:
    id: str
    name: str
    kind: str
    # The check the gate measures, if it measures one.
    check: str | None
    # Every check a reader should look at: the measured one first.
    check_ids: tuple[str, ...]
    params: Mapping[str, Any]
    # The roles the measured check is about, from the catalogue. A finding with basis
    # `detected` has no role of its own: detection tagged the column with these.
    check_roles: tuple[str, ...] = ()
    # What the file must have for the gate to be met, in one plain line (spec D69).
    needs: str = ""


@dataclass(frozen=True)
class WarningRule:
    id: str
    kind: str
    params: Mapping[str, Any]


@dataclass(frozen=True)
class Weighted:
    weight: float
    # The weight as written, for exact sums.
    weight_text: str
    roles: tuple[str, ...] | None
    # Score this check on masked PII columns too, where the use case leaves them out.
    count_masked_pii: bool = False


@dataclass(frozen=True)
class UseCase:
    use_case: str
    title: str
    file: str
    version: str
    sha256: str
    ready_min_score: float
    measured_dimensions: tuple[str, ...]
    cannot_tell_dimensions: tuple[str, ...]
    dimension_map: Mapping[str, str]
    checks: Mapping[str, Weighted]
    prefer_specific: Mapping[str, tuple[str, ...]]
    # Findings on a column of a PII class that the mask step masked weigh in no score.
    leave_out_masked_pii: bool
    gates: tuple[Gate, ...]
    warnings: tuple[WarningRule, ...]
    cannot_tell: tuple[tuple[str, str], ...]
    export_mark: str | None


_TOP = {
    "version",
    "use_case",
    "title",
    "verdict",
    "dimensions",
    "score",
    "gates",
    "warnings",
    "cannot_tell",
    "export_mark",
}


def _name(value: object) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise _Refused
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not _TEXT.fullmatch(value):
        raise _Refused
    return value


def _names(value: object, *, allow_empty: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list) or (not value and not allow_empty):
        raise _Refused
    names = tuple(_name(item) for item in value)
    if len(set(names)) != len(names):
        raise _Refused
    return names


def _share(value: object) -> float:
    if type(value) not in (int, float) or not 0 <= value <= 1:  # type: ignore[operator]
        raise _Refused
    return float(value)  # type: ignore[arg-type]


def _check(value: object, ids: frozenset[str]) -> str:
    if not isinstance(value, str) or value not in ids:
        raise _Refused
    return value


def _role(value: object, roles: frozenset[str]) -> str:
    if not isinstance(value, str) or value not in roles:
        raise _Refused
    return value


def _value(how: str, value: object, ids: frozenset[str], roles: frozenset[str]) -> object:
    if how == "check":
        return _check(value, ids)
    if how == "checks":
        if not isinstance(value, list) or not value:
            raise _Refused
        return tuple(_check(item, ids) for item in value)
    if how == "role":
        return _role(value, roles)
    if how == "roles":
        if not isinstance(value, list):
            raise _Refused
        return tuple(_role(item, roles) for item in value)
    if how == "role_groups":
        if not isinstance(value, list) or not all(isinstance(g, list) and g for g in value):
            raise _Refused
        return tuple(tuple(_role(item, roles) for item in group) for group in value)
    if how == "names":
        return _names(value)
    if how == "names_or_empty":
        return _names(value, allow_empty=True)
    if how == "masked_as":
        found = _names(value)
        if not set(found) <= set(MASKED_AS_VALUES) or "none" in found:
            raise _Refused
        return found
    if how == "share":
        return _share(value)
    if how == "bool":
        if type(value) is not bool:
            raise _Refused
        return value
    if how == "count":
        if type(value) is not int or value < 1:
            raise _Refused
        return value
    if how == "share_kind":
        if value not in SHARE_KINDS:
            raise _Refused
        return value
    raise _Refused


def _gate(
    item: Mapping[Any, Any],
    catalogue: CheckCatalogue,
    roles: frozenset[str],
    pii_roles: frozenset[str] = frozenset(),
) -> Gate:
    ids = frozenset(entry.id for entry in catalogue.entries)
    kind = item.get("kind")
    if kind not in GATE_KINDS:
        raise _Refused
    own, optional = GATE_KINDS[kind], _OPTIONAL.get(kind, {})
    measures = "check" in own
    allowed = _COMMON | set(own) | set(optional) | ({"links"} if measures else set())
    allowed |= {"links"} if "links" in own else set()
    if not (set(item) >= _COMMON | set(own) and set(item) <= allowed):
        raise _Refused
    params = {key: _value(how, item[key], ids, roles) for key, how in own.items()}
    params.update(
        {key: _value(how, item[key], ids, roles) for key, how in optional.items() if key in item}
    )
    if (
        kind == "direct_identifiers_masked"
        and params["include_free_text"]
        and (set(optional) - set(params))
    ):
        raise _Refused
    if kind == "check_share" and ("min_share" in params) == ("max_share" in params):
        raise _Refused
    if kind == "roles_filled" and not (params["roles"] or params["any_of_roles"]):
        raise _Refused
    links = _value("checks", item["links"], ids, roles) if "links" in item else ()
    check = params.pop("check", None)
    params.pop("links", None)
    check_ids = tuple(dict.fromkeys(((check,) if check else ()) + tuple(links)))  # type: ignore[operator]
    entry = next((e for e in catalogue.entries if e.id == check), None)
    if kind == "direct_identifiers_masked":
        # A kept residual hit can be exempt only in a column whose confirmed role is not a
        # PII role of the dictionary (fix round 2). The list comes from the dictionary.
        params["pii_roles"] = pii_roles
    if kind == "outcome_classes":
        required = entry.params.get("classes_required") if entry is not None else None
        if type(required) is not int or required < 1:
            raise _Refused
        params["classes_required"] = required
    return Gate(
        id=_name(item["id"]),
        name=_text(item["name"]),
        kind=kind,
        check=check,  # type: ignore[arg-type]
        check_ids=check_ids,
        params=params,
        check_roles=(entry.all_of + entry.any_of) if entry is not None else (),
        needs=_text(item["needs"]),
    )


def _warning(item: Mapping[Any, Any]) -> WarningRule:
    kind = item.get("kind")
    if kind not in WARNING_KINDS:
        raise _Refused
    own = WARNING_KINDS[kind]
    if set(item) != {"id", "kind"} | set(own):
        raise _Refused
    return WarningRule(
        id=_name(item["id"]),
        kind=kind,
        params={key: _share(item[key]) for key in own},
    )


def _weighted(item: object, catalogue: CheckCatalogue, check_id: str, roles: frozenset[str]):
    if not isinstance(item, Mapping) or not {"weight"} <= set(item) <= {
        "weight",
        "roles",
        "count_masked_pii",
    }:
        raise _Refused
    count_masked = item.get("count_masked_pii", False)
    if type(count_masked) is not bool:
        raise _Refused
    weight = item["weight"]
    if type(weight) not in (int, float) or not 0 <= weight <= MAX_WEIGHT:
        raise _Refused
    picked: tuple[str, ...] | None = None
    if "roles" in item:
        entry = next(entry for entry in catalogue.entries if entry.id == check_id)
        if entry.applies_to == "file" or not isinstance(item["roles"], list) or not item["roles"]:
            raise _Refused
        picked = tuple(_role(role, roles) for role in item["roles"])
    return Weighted(
        weight=float(weight), weight_text=repr(weight), roles=picked, count_masked_pii=count_masked
    )


def _use_case(
    data: Mapping[str, Any],
    path: str,
    use_case: str,
    catalogue: CheckCatalogue,
    roles: frozenset[str],
    version: str,
    sha256: str,
    pii_roles: frozenset[str] = frozenset(),
) -> UseCase:
    if set(data) != _TOP or data["use_case"] != use_case:
        raise _Refused
    read = _Reader(data)
    ids = frozenset(entry.id for entry in catalogue.entries)
    if set(read.mapping("verdict")) != {"ready_min_score"}:
        raise _Refused
    ready = read.number("verdict.ready_min_score", low=0.0, high=100.0)

    dimensions = read.mapping("dimensions")
    if set(dimensions) != {"measured", "cannot_tell", "map"}:
        raise _Refused
    measured = _names(dimensions["measured"])
    cannot = _names(dimensions["cannot_tell"])
    mapping = read.text_mapping("dimensions.map")
    if set(measured) & set(cannot) or not set(mapping.values()) <= set(measured):
        raise _Refused

    score = read.mapping("score")
    if set(score) != {"checks", "prefer_specific", "leave_out_masked_pii"}:
        raise _Refused
    leave_out_masked = read.boolean("score.leave_out_masked_pii")
    weighted_items = read.mapping("score.checks")
    if not set(weighted_items) <= ids:
        raise _Refused
    order = [entry.id for entry in catalogue.entries]
    checks = {
        check_id: _weighted(weighted_items[check_id], catalogue, check_id, roles)
        for check_id in order
        if check_id in weighted_items
    }
    dims = {entry.id: entry.dimension for entry in catalogue.entries}
    if any(dims[check_id] not in mapping for check_id in checks):
        raise _Refused
    prefer_raw = read.mapping("score.prefer_specific")
    prefer = {
        _check(key, ids): tuple(_check(item, ids) for item in _list(value))
        for key, value in prefer_raw.items()
    }
    weighs_val_001 = VAL_001 in checks and checks[VAL_001].weight > 0
    if weighs_val_001 and not set(prefer.get(VAL_001, ())) >= SPECIFIC_FOR_VAL_001:
        raise _Refused

    gates = tuple(_gate(item, catalogue, roles, pii_roles) for item in read.items("gates"))
    warnings = tuple(_warning(item) for item in _items_or_empty(data["warnings"]))
    for found in (gates, warnings):
        names = [item.id for item in found]
        if len(set(names)) != len(names):
            raise _Refused
    cannot_tell = []
    for item in read.items("cannot_tell"):
        if set(item) != {"id", "text"}:
            raise _Refused
        cannot_tell.append((_name(item["id"]), _text(item["text"])))
    mark = data["export_mark"]
    return UseCase(
        use_case=use_case,
        title=_text(data["title"]),
        file=path,
        version=version,
        sha256=sha256,
        ready_min_score=ready,
        measured_dimensions=measured,
        cannot_tell_dimensions=cannot,
        dimension_map=mapping,
        checks=checks,
        prefer_specific=prefer,
        leave_out_masked_pii=leave_out_masked,
        gates=gates,
        warnings=warnings,
        cannot_tell=tuple(cannot_tell),
        export_mark=None if mark is None else _name(mark),
    )


def _list(value: object) -> list[Any]:
    if not isinstance(value, list) or not value:
        raise _Refused
    return value


def _items_or_empty(value: object) -> list[Mapping[Any, Any]]:
    if not isinstance(value, list) or not all(isinstance(item, Mapping) for item in value):
        raise _Refused
    return value


def readiness_path(use_case: str) -> str:
    return f"{READINESS_DIR}/{use_case}.yaml"


def load_use_case(config: LoadedConfig, use_case: str) -> UseCase:
    """The readiness file of one use case, checked against the catalogue and dictionary."""
    catalogue = load_check_catalogue(config)
    dictionary = load_dictionary(config)
    roles = frozenset(role.id for role in dictionary.roles)
    pii_roles = frozenset(role.id for role in dictionary.roles if role.pii_class is not None)
    path = readiness_path(use_case)
    found = _file(config, path)
    try:
        return _use_case(
            found.data, path, use_case, catalogue, roles, found.version, found.sha256, pii_roles
        )
    except (_Refused, KeyError, TypeError):
        pass
    # Out of the except block, so the new error is not chained to the one caught.
    raise _invalid(path)
