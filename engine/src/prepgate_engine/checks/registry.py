# SPDX-License-Identifier: Apache-2.0
"""Which check ids have code, and the start-up test that holds code and catalogue together.

A check registers itself with `@check("CMP-001")`. `validate_catalogue` then refuses to
start the engine unless the catalogue in config and the checks in code match exactly:
- every entry has code;
- every check in code has an entry;
- an entry's `slice` is the slice its code says built it. The eight checks that need the
  PII patterns (UNQ-003 and VAL-020 to VAL-026) are marked `slice: 3a` in both places;
- a check's `params` in config are exactly the settings its code declares.
"""

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from prepgate_engine.config import LoadedConfig
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.settings import (
    CHECKS_FILE,
    CheckCatalogue,
    ParamValue,
    invalid_config_value,
    load_check_catalogue,
)

if TYPE_CHECKING:
    from prepgate_engine.checks.engine import Probe
    from prepgate_engine.checks.view import ColumnRef, View

type Builder = Callable[["View", tuple["ColumnRef", ...], Mapping[str, ParamValue]], "Probe"]

# Entries with no code yet. Empty since slice 3a-1 built the ID format checks and the
# shared mobile. An id listed here reports `not_run` with the reason `not_built`.
NOT_BUILT: frozenset[str] = frozenset()
SLICE_NOT_BUILT = "3a"
SLICE_DEFAULT = "2a"

# What a setting may hold. The name is the test.
PARAM_KINDS: dict[str, Callable[[Any], bool]] = {
    "count": lambda value: type(value) is int and value >= 0,
    "number": lambda value: type(value) in (int, float),
    "positive": lambda value: type(value) in (int, float) and value > 0,
    "share": lambda value: type(value) in (int, float) and 0 <= value <= 1,
    "flag": lambda value: type(value) is bool,
    "pattern": lambda value: isinstance(value, str) and _compiles(value),
}


def _compiles(pattern: str) -> bool:
    try:
        re.compile(pattern)
    except re.error:
        return False
    return True


@dataclass(frozen=True)
class Registered:
    check_id: str
    build: Builder
    params: Mapping[str, str]
    # One finding for all the mapped roles together, not one per column.
    group: bool
    # The check reads dates, so it needs the as-of date.
    dates: bool
    # The slice that built the code. The catalogue entry must say the same.
    slice: str = SLICE_DEFAULT
    # The check also runs on a column with no role that PII detection tagged with the
    # class of the check's role (fix round 1, S7).
    follows_detection: bool = False


REGISTRY: dict[str, Registered] = {}


def check(
    check_id: str,
    *,
    params: Mapping[str, str] | None = None,
    group: bool = False,
    dates: bool = False,
    slice: str = SLICE_DEFAULT,
    follows_detection: bool = False,
) -> Callable[[Builder], Builder]:
    """Register the code of one check. An id is registered once."""
    kinds = dict(params or {})
    known = check_id not in REGISTRY and check_id not in NOT_BUILT
    if not known or not set(kinds.values()) <= set(PARAM_KINDS):
        raise EngineError(ErrorCode.CHECK_CATALOGUE_MISMATCH, no_code=0, no_entry=0, wrong_slice=0)

    def decorate(build: Builder) -> Builder:
        REGISTRY[check_id] = Registered(
            check_id, build, kinds, group, dates, slice, follows_detection
        )
        return build

    return decorate


def validate_catalogue(config: LoadedConfig) -> CheckCatalogue:
    """The catalogue, once it is known to match the checks in code. Called at start-up."""
    catalogue = load_check_catalogue(config)
    ids = {entry.id for entry in catalogue.entries}
    no_code = len(ids - set(REGISTRY) - NOT_BUILT)
    no_entry = len((set(REGISTRY) | NOT_BUILT) - ids)
    wrong_slice = sum(
        entry.slice != (REGISTRY[entry.id].slice if entry.id in REGISTRY else SLICE_NOT_BUILT)
        for entry in catalogue.entries
        if entry.id in REGISTRY or entry.id in NOT_BUILT
    )
    if no_code or no_entry or wrong_slice:
        log_event(
            LogEvent.CONFIG_REFUSED,
            level=logging.ERROR,
            code=ErrorCode.CHECK_CATALOGUE_MISMATCH.value,
            config_file=CHECKS_FILE,
        )
        raise EngineError(
            ErrorCode.CHECK_CATALOGUE_MISMATCH,
            no_code=no_code,
            no_entry=no_entry,
            wrong_slice=wrong_slice,
        )
    for entry in catalogue.entries:
        wanted = REGISTRY[entry.id].params if entry.id in REGISTRY else {}
        fits = set(entry.params) == set(wanted) and all(
            PARAM_KINDS[kind](entry.params[name]) for name, kind in wanted.items()
        )
        if not fits:
            raise invalid_config_value(CHECKS_FILE)
    return catalogue
