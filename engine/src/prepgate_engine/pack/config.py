# SPDX-License-Identifier: Apache-2.0
"""The pack's config: regulatory mappings, cross-references and the classification tiers.

Constitution: regulatory mappings live in versioned config files, not in code. This module
knows only their shape. Every row, clause number, topic and tier comes from the files
under `config/regulatory/`:

- one file per instrument (any `*.yaml` there with an `instrument` key), each row a
  clause, a topic, the pack sections that are its evidence, the checks that measure it,
  its coverage, and who verified it and when;
- `cross-references.yaml`: other instruments, with the pack sections that relate;
- `classification.yaml`: the sensitivity tier of a column from its PII class and role.

One more file is optional and git-ignored: `config/pack/branding.yaml`, the credit on the
cover (spec D41). Without it the cover says `PrepGate`.

A file off its shape is refused with CONFIG_VALUE_INVALID, and the log names it, never a
value. A row with no `verified_on` is unverified, and the pack prints it that way.
"""

import datetime
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from prepgate_engine.config import LoadedConfig
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.settings import (
    _file,
    _invalid,
    _Refused,
    load_check_catalogue,
    load_dictionary,
)
from prepgate_engine.wording import holds_banned_word

REGULATORY_DIR = "regulatory"
CROSS_REFERENCES_FILE = "regulatory/cross-references.yaml"
CLASSIFICATION_FILE = "regulatory/classification.yaml"
# Optional and git-ignored: the credit on the cover (spec D41).
BRANDING_FILE = "pack/branding.yaml"

# The ten sections of the pack, in order (spec section 9). A mapping row names its
# evidence by these keys.
SECTIONS: tuple[tuple[str, str], ...] = (
    ("cover", "Cover"),
    ("scope", "What this is and is not"),
    ("classification", "Data classification"),
    ("metadata", "Dataset metadata"),
    ("checks", "Checks run"),
    ("pii", "PII found and action taken"),
    ("lineage", "Lineage"),
    ("readiness", "Readiness per use case"),
    ("mapping", "Regulatory mapping"),
    ("deletion", "Raw file deletion record"),
)
SECTION_KEYS = tuple(key for key, _ in SECTIONS)
SECTION_NUMBER = {key: number for number, (key, _) in enumerate(SECTIONS, start=1)}
COVERAGES = ("full", "partial", "not_covered")
# A row is the builder's proposal until the owner agrees it (fix round 1, S6).
STATUSES = ("proposed", "agreed")
ALL_CHECKS = "all"

_MAX_SHORT = 40
_MAX_TEXT = 160
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def date_words(day: datetime.date) -> str:
    """27 Nov 2026: the date format of DESIGN.md."""
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


@dataclass(frozen=True)
class MappingRow:
    clause: str
    topic: str
    evidence: tuple[str, ...]
    # Check ids, or ("all",) for every check of the catalogue.
    checks: tuple[str, ...]
    coverage: str
    status: str
    verified_by: str
    # As printed (27 Nov 2026), or None: the row is unverified.
    verified_on: str | None


@dataclass(frozen=True)
class Instrument:
    path: str
    version: str
    sha256: str
    instrument: str
    title: str
    issuer: str
    status: str
    issued_on: str
    comments_closed_on: str
    rows: tuple[MappingRow, ...]


@dataclass(frozen=True)
class CrossReference:
    instrument: str
    reference: str
    # The instrument's own status, for example "draft".
    instrument_status: str
    dated: str
    evidence: tuple[str, ...]
    # proposed or agreed: whether the owner agreed this cross-reference.
    status: str
    verified_by: str
    verified_on: str | None


@dataclass(frozen=True)
class Tier:
    id: str
    label: str
    meaning: str


@dataclass(frozen=True)
class Classification:
    tiers: tuple[Tier, ...]
    by_class: dict[str, str]
    protected_tier: str
    by_role: dict[str, str]
    default_tier: str

    def label(self, tier_id: str) -> str:
        return next(tier.label for tier in self.tiers if tier.id == tier_id)


@dataclass(frozen=True)
class PackConfig:
    instruments: tuple[Instrument, ...]
    cross_references: tuple[CrossReference, ...]
    cross_references_title: str
    classification: Classification
    # (path, version, sha256) of every file the pack read from config/regulatory/.
    files: tuple[tuple[str, str, str], ...]
    # The cover's credit from `pack/branding.yaml`, or None: the file is not there.
    credit: str | None


def _text(node: Mapping[str, Any], key: str, limit: int = _MAX_TEXT, *, empty: bool = False):
    value = node.get(key)
    if not isinstance(value, str) or len(value) > limit:
        raise _Refused
    if not empty and not value.strip():
        raise _Refused
    if any(unicodedata.category(char) in ("Cc", "Cs") for char in value):
        raise _Refused
    return value.strip()


def _keys(node: object, expected: set[str]) -> Mapping[str, Any]:
    if not isinstance(node, Mapping) or set(node) != expected:
        raise _Refused
    return node


def _evidence(node: Mapping[str, Any]) -> tuple[str, ...]:
    value = node.get("evidence")
    if not isinstance(value, list) or not all(item in SECTION_KEYS for item in value):
        raise _Refused
    if len(set(value)) != len(value):
        raise _Refused
    return tuple(value)


def _verified(node: Mapping[str, Any]) -> tuple[str, str | None]:
    """Who verified a row and when. A date with no name is refused."""
    by = _text(node, "verified_by", _MAX_SHORT, empty=True)
    on = node.get("verified_on")
    if on == "":
        return by, None
    if isinstance(on, str):
        try:
            on = datetime.date.fromisoformat(on)
        except ValueError:
            raise _Refused from None
    if type(on) is not datetime.date or not by:
        raise _Refused
    return by, date_words(on)


_ROW_KEYS = {
    "clause",
    "topic",
    "evidence",
    "checks",
    "coverage",
    "status",
    "verified_by",
    "verified_on",
}


def _status(node: Mapping[str, Any]) -> str:
    value = node.get("status")
    if value not in STATUSES:
        raise _Refused
    return str(value)


def _row(node: object, check_ids: set[str]) -> MappingRow:
    item = _keys(node, _ROW_KEYS)
    checks = item.get("checks")
    if checks == ALL_CHECKS:
        checks = [ALL_CHECKS]
    elif not isinstance(checks, list) or not all(c in check_ids for c in checks):
        raise _Refused
    coverage = item.get("coverage")
    if coverage not in COVERAGES:
        raise _Refused
    evidence = _evidence(item)
    if coverage == "not_covered" and (evidence or checks):
        raise _Refused
    by, on = _verified(item)
    return MappingRow(
        clause=_text(item, "clause", _MAX_SHORT, empty=True),
        topic=_text(item, "topic"),
        evidence=evidence,
        checks=tuple(checks),
        coverage=coverage,
        status=_status(item),
        verified_by=by,
        verified_on=on,
    )


_INSTRUMENT_KEYS = {
    "version",
    "instrument",
    "title",
    "issuer",
    "status",
    "issued_on",
    "comments_closed_on",
    "mappings",
}


def _instrument(path: str, config: LoadedConfig, check_ids: set[str]) -> Instrument:
    found = config.files[path]
    data = _keys(found.data, _INSTRUMENT_KEYS)
    rows = data.get("mappings")
    if not isinstance(rows, list) or not rows:
        raise _Refused
    return Instrument(
        path=path,
        version=found.version,
        sha256=found.sha256,
        instrument=_text(data, "instrument", _MAX_SHORT),
        title=_text(data, "title"),
        issuer=_text(data, "issuer"),
        status=_text(data, "status", _MAX_SHORT),
        issued_on=_text(data, "issued_on", _MAX_SHORT, empty=True),
        comments_closed_on=_text(data, "comments_closed_on", _MAX_SHORT, empty=True),
        rows=tuple(_row(row, check_ids) for row in rows),
    )


_REFERENCE_KEYS = {
    "instrument",
    "reference",
    "instrument_status",
    "status",
    "dated",
    "evidence",
    "verified_by",
    "verified_on",
}


def _reference(node: object) -> CrossReference:
    item = _keys(node, _REFERENCE_KEYS)
    by, on = _verified(item)
    return CrossReference(
        instrument=_text(item, "instrument"),
        reference=_text(item, "reference", _MAX_SHORT, empty=True),
        instrument_status=_text(item, "instrument_status", _MAX_SHORT, empty=True),
        dated=_text(item, "dated", _MAX_SHORT, empty=True),
        evidence=_evidence(item),
        status=_status(item),
        verified_by=by,
        verified_on=on,
    )


def _cross_references(data: Mapping[str, Any]) -> tuple[str, tuple[CrossReference, ...]]:
    item = _keys(data, {"version", "title", "references"})
    references = item.get("references")
    if not isinstance(references, list) or not references:
        raise _Refused
    return _text(item, "title"), tuple(_reference(node) for node in references)


def _classification(data: Mapping[str, Any], classes: set[str], roles: set[str]) -> Classification:
    item = _keys(
        data, {"version", "tiers", "by_class", "protected_tier", "by_role", "default_tier"}
    )
    tiers_node = item.get("tiers")
    if not isinstance(tiers_node, list) or not tiers_node:
        raise _Refused
    tiers = tuple(
        Tier(
            id=_text(_keys(node, {"id", "label", "meaning"}), "id", _MAX_SHORT),
            label=_text(node, "label", _MAX_SHORT),
            meaning=_text(node, "meaning"),
        )
        for node in tiers_node
    )
    ids = {tier.id for tier in tiers}
    if len(ids) != len(tiers):
        raise _Refused

    def tier_map(key: str, allowed: set[str]) -> dict[str, str]:
        node = item.get(key)
        if not isinstance(node, Mapping) or not node:
            raise _Refused
        if not set(node) <= allowed or not set(node.values()) <= ids:
            raise _Refused
        return {str(name): str(tier) for name, tier in node.items()}

    protected, default = item.get("protected_tier"), item.get("default_tier")
    if protected not in ids or default not in ids:
        raise _Refused
    return Classification(
        tiers=tiers,
        by_class=tier_map("by_class", classes),
        protected_tier=str(protected),
        by_role=tier_map("by_role", roles),
        default_tier=str(default),
    )


def load_pack_config(config: LoadedConfig) -> PackConfig:
    """Every file under config/regulatory/, checked against its shape."""
    check_ids = {entry.id for entry in load_check_catalogue(config).entries}
    roles = {role.id for role in load_dictionary(config).roles}
    classes = set(load_recognisers(config).classes)
    fixed = {CROSS_REFERENCES_FILE, CLASSIFICATION_FILE}
    paths = sorted(
        path
        for path in config.files
        if path.startswith(REGULATORY_DIR + "/") and "/" not in path[len(REGULATORY_DIR) + 1 :]
    )
    instruments: list[Instrument] = []
    for path in paths:
        if path in fixed:
            continue
        try:
            instruments.append(_instrument(path, config, check_ids))
        except _Refused:
            raise _invalid(path) from None
    if not instruments:
        # The pack has a regulatory mapping or it is not drawn.
        raise _invalid(REGULATORY_DIR)
    try:
        title, references = _cross_references(_file(config, CROSS_REFERENCES_FILE).data)
    except _Refused:
        raise _invalid(CROSS_REFERENCES_FILE) from None
    try:
        classification = _classification(_file(config, CLASSIFICATION_FILE).data, classes, roles)
    except _Refused:
        raise _invalid(CLASSIFICATION_FILE) from None
    files = tuple((path, config.files[path].version, config.files[path].sha256) for path in paths)
    return PackConfig(
        instruments=tuple(instruments),
        cross_references=references,
        cross_references_title=title,
        classification=classification,
        files=files,
        credit=_credit(config),
    )


_MAX_CREDIT = 80
# Control, format and surrogate characters, and the line and paragraph separators: none
# of them belongs in a one-line credit, and a format character can hide a word.
_CREDIT_REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def _credit(config: LoadedConfig) -> str | None:
    """The cover's credit from `pack/branding.yaml`, trimmed, or None when the file is not
    there. A file off its shape is refused, and the log names the file, never the text."""
    found = config.files.get(BRANDING_FILE)
    if found is None:
        return None
    try:
        value = _keys(found.data, {"version", "credit"}).get("credit")
        if not isinstance(value, str):
            raise _Refused
        # Checked before the trim: a tab or line break at either end is refused too.
        if any(unicodedata.category(char) in _CREDIT_REFUSED_CATEGORIES for char in value):
            raise _Refused
        credit = value.strip()
        if not 1 <= len(credit) <= _MAX_CREDIT or holds_banned_word(credit):
            raise _Refused
    except _Refused:
        raise _invalid(BRANDING_FILE) from None
    return credit
