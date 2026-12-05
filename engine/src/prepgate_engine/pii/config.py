# SPDX-License-Identifier: Apache-2.0
"""Typed views of `config/pii/recognisers.yaml` and `config/pii/gate.yaml`.

Every pattern is compiled twice, for Polars (Rust regex) and for Python `re`. `{B}` is
an ASCII word boundary in both. A file that does not fit is refused with a fixed message.
"""

import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import polars as pl

from prepgate_engine.config import LoadedConfig
from prepgate_engine.settings import BANDS, _file, _load, _Reader, _Refused

RECOGNISERS_FILE = "pii/recognisers.yaml"
GATE_FILE = "pii/gate.yaml"

BOUNDARY = "{B}"
_RUST_BOUNDARY = r"(?-u:\b)"
_PYTHON_BOUNDARY = r"(?a:\b)"
KINDS = ("pattern", "header_led", "free_text", "mixed", "quasi")
ACTIONS = ("token", "partial", "redact", "replace_found", "keep")
VALIDATORS = ("none", "verhoeff")
PATTERN_CLASSES = ("pan", "aadhaar", "mobile", "email", "ifsc")
CLASS_IDS = (
    *PATTERN_CLASSES,
    "bank_account",
    "name",
    "address",
    "free_text",
    "mixed",
    "quasi_dob",
    "quasi_pin_code",
    "quasi_gender",
)
_PATTERN_KEYS = ("cell", "text", "name_cell", "in_text")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_PHRASE = re.compile(r"[a-z0-9]+(?: [a-z0-9]+)*")
# What the pattern dialect leaves out: lookaround, back-references, inline flags.
_FORBIDDEN = re.compile(r"\(\?[=!<](?!P<)|\\[1-9]|\(\?[aiLmsux-]+[):]")

# Limits that config cannot move (fix round 1, S3). A value past one is refused, so an
# edit to `recognisers.yaml` cannot switch fail-closed off.
PATTERN_CELLS_ALLOWED = 0
CLEARABLE_TYPES_ALLOWED = frozenset(
    {"date", "amount", "integer", "decimal", "boolean", "category", "code"}
)
ROLE_BAND_NEEDED = "high"
OLD_DATE_AGE_YEARS_MOST = 15
OLD_DATE_SHARE_MOST = 0.02
LONG_DIGIT_RUN_MOST = 10
ID_LIKE_DISTINCT_RATIO_MOST = 0.5
ID_LIKE_ONE_LENGTH_SHARE_MOST = 0.9
STATISTICS_MIN_CELLS_FLOOR = 100
MAX_CELL_CHARS_MOST = 10_000
MAX_AT_SIGNS_MOST = 50
# Header words that always mark a protected attribute. Config can add words to these
# and cannot take one away (fix round 2, R4).
PROTECTED_HEADER_WORDS_CORE = (
    "gender",
    "sex",
    "female",
    "male",
    "transgender",
    "religion",
    "religious",
    "hindu",
    "muslim",
    "christian",
    "sikh",
    "jain",
    "buddhist",
    "parsi",
    "caste",
    "subcaste",
    "community",
    "minority",
    "tribe",
    "tribal",
    "obc",
    "dalit",
    "marital",
    "married",
    "unmarried",
    "widow",
    "widowed",
    "divorced",
    "disability",
    "disabled",
    "handicap",
    "handicapped",
    "pwd",
)

# The self-test of a text pattern. Python `re` backtracks, and one careless pattern can
# take minutes on one cell. Each pattern is run over strings built to make that happen,
# from short to as long as a cell may be, and a run over the budget refuses the file.
# Short strings grow two repeats at a time, so a pattern that doubles its work per
# character is caught while a run still takes under a second.
SELF_TEST_BUDGET_SECONDS = 0.25
_SELF_TEST_UNITS = ("a", "9", "a9", "a.", "a@", "a@a.", "9 ", "9-", "A0", "a b ", "+91 ")
_SELF_TEST_TAILS = ("", "!")
_SELF_TEST_SHORT = tuple(range(6, 41, 2))


def rust_pattern(text: str) -> str:
    return text.replace(BOUNDARY, _RUST_BOUNDARY)


def python_pattern(text: str) -> re.Pattern[str]:
    try:
        return re.compile(text.replace(BOUNDARY, _PYTHON_BOUNDARY))
    except re.error:
        pass
    raise _Refused


def _self_test_lengths(most_chars: int) -> list[int]:
    lengths = [80]
    while lengths[-1] * 2 < most_chars:
        lengths.append(lengths[-1] * 2)
    return [*lengths, most_chars]


@lru_cache(maxsize=256)
def bounded_time(pattern_text: str, most_chars: int) -> bool:
    """True when the pattern, as the text scanner runs it, stays inside the time budget on
    every adversarial string up to `most_chars` long. The answer is kept per pattern."""
    pattern = python_pattern(pattern_text)

    def run(text: str) -> bool:
        started = time.perf_counter()
        for _ in pattern.finditer(text):
            pass
        return time.perf_counter() - started <= SELF_TEST_BUDGET_SECONDS

    for unit in _SELF_TEST_UNITS:
        for tail in _SELF_TEST_TAILS:
            for repeats in _SELF_TEST_SHORT:
                if not run(unit * repeats + tail):
                    return False
            for length in _self_test_lengths(most_chars):
                if not run((unit * (length // len(unit) + 1))[:length] + tail):
                    return False
    return True


def _check_pattern(text: object, *, polars_only: bool = False) -> str:
    """The pattern text, once both engines have compiled it."""
    if not isinstance(text, str) or not text or _FORBIDDEN.search(text):
        raise _Refused
    if not polars_only:
        python_pattern(text)
    try:
        pl.Series([""], dtype=pl.String).str.contains(rust_pattern(text))
    except pl.exceptions.PolarsError:
        text = ""
    if not text:
        raise _Refused
    return text


@dataclass(frozen=True)
class PiiClass:
    id: str
    label: str
    kind: str
    header_hints: tuple[tuple[str, ...], ...]
    header_blocks: tuple[tuple[str, ...], ...]
    suggested_action: str
    cell: str | None
    text: str | None
    validator: str
    damaged: dict[str, str]
    flags: tuple[str, ...]
    words: tuple[str, ...]  # address keywords, gender domain
    patterns: dict[str, str]  # name_cell, in_text
    numbers: dict[str, float]


@dataclass(frozen=True)
class Clearing:
    max_pattern_cells: int
    clearable_types: tuple[str, ...]
    clearable_roles: tuple[str, ...]
    role_min_band: str
    category_max_distinct: int
    category_max_distinct_ratio: float
    birth_date_min_age_years: int
    birth_date_share: float
    old_date_max_share: float
    long_digit_run_min_digits: int
    id_like_distinct_ratio: float
    id_like_one_length_share: float
    statistics_min_cells: int
    protected_header_words: tuple[str, ...]


@dataclass(frozen=True)
class Recognisers:
    version: str
    scanner: str
    rules: dict[str, float]
    clearing: Clearing
    scan_classes: tuple[str, ...]
    scan_priority: tuple[str, ...]
    email_local_max: int
    email_domain_max: int
    max_cell_chars: int
    max_at_signs: int
    classes: dict[str, PiiClass]

    def of(self, class_id: str) -> PiiClass:
        return self.classes[class_id]


_RULES = (
    "tag_with_header_hint",
    "tag_without_header_hint",
    "min_non_null_without_hint",
    "lookalike_min_shape_cells",
    "review_valid_share",
    "neighbour_ifsc_within_columns",
    "neighbour_account_share",
    "quasi_min_share",
    "quasi_value_only_share",
)
_CLASS_KEYS = {"label", "kind", "header_hints", "header_blocks", "suggested_action"}
_SCAN_PRIORITY = {
    "email",
    "pan",
    "aadhaar_grouped",
    "mobile",
    "aadhaar_solid",
    "ifsc",
    "bank_account",
}


def _phrases(read: _Reader, path: str) -> tuple[tuple[str, ...], ...]:
    items = read.texts(path, allow_empty=True)
    if not all(_PHRASE.fullmatch(item) for item in items):
        raise _Refused
    return tuple(tuple(item.split(" ")) for item in items)


def _pii_class(class_id: str, item: Mapping[Any, Any]) -> PiiClass:
    if not isinstance(item, Mapping) or not set(item) >= _CLASS_KEYS:
        raise _Refused
    read = _Reader(item)
    numbers: dict[str, float] = {}
    patterns: dict[str, str] = {}
    words: tuple[str, ...] = ()
    for key, value in item.items():
        if not isinstance(key, str) or not _NAME.fullmatch(key):
            raise _Refused
        if type(value) in (int, float):
            numbers[key] = float(value)
        elif key in ("name_cell", "in_text"):
            patterns[key] = _check_pattern(value, polars_only=key == "name_cell")
        elif key in ("keywords", "domain"):
            words = read.texts(key)
            if not all(re.fullmatch(r"[a-z]+", word) for word in words):
                raise _Refused
    damaged = item.get("damaged", {})
    if not isinstance(damaged, Mapping):
        raise _Refused
    for name in damaged:
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise _Refused
    flags = read.texts("flags", allow_empty=True) if "flags" in item else ()
    if not all(_NAME.fullmatch(flag) for flag in flags):
        raise _Refused
    return PiiClass(
        id=class_id,
        label=read.text("label"),
        kind=read.text("kind", choices=KINDS),
        header_hints=_phrases(read, "header_hints"),
        header_blocks=_phrases(read, "header_blocks"),
        suggested_action=read.text("suggested_action", choices=ACTIONS),
        cell=_check_pattern(item["cell"]) if "cell" in item else None,
        text=_check_pattern(item["text"]) if "text" in item else None,
        validator=read.text("validator", choices=VALIDATORS) if "validator" in item else "none",
        damaged={name: _check_pattern(pattern) for name, pattern in damaged.items()},
        flags=flags,
        words=words,
        patterns=patterns,
        numbers=numbers,
    )


def _at_most(value: int, most: int) -> int:
    if value > most:
        raise _Refused
    return value


def _recognisers(data: Mapping[str, Any], version: str) -> Recognisers:
    read = _Reader(data)
    classes_raw = read.mapping("classes")
    if set(classes_raw) != set(CLASS_IDS):
        raise _Refused
    classes = {class_id: _pii_class(class_id, classes_raw[class_id]) for class_id in CLASS_IDS}
    for class_id in (*PATTERN_CLASSES, "bank_account"):
        if classes[class_id].cell is None or classes[class_id].text is None:
            raise _Refused
    if classes["quasi_pin_code"].cell is None or "name_cell" not in classes["name"].patterns:
        raise _Refused
    scan = read.texts("text_scan.classes")
    priority = read.texts("text_scan.priority")
    if not set(scan) <= {*PATTERN_CLASSES, "bank_account"} or set(priority) != _SCAN_PRIORITY:
        raise _Refused
    types = read.texts("clearing.clearable_types")
    roles = read.texts("clearing.clearable_roles")
    words = read.texts("clearing.protected_header_words", allow_empty=True)
    if (
        not set(types) <= CLEARABLE_TYPES_ALLOWED
        or not all(_NAME.fullmatch(role) for role in roles)
        or not all(re.fullmatch(r"[a-z]+", word) for word in words)
        or read.integer("clearing.max_pattern_cells") != PATTERN_CELLS_ALLOWED
        or read.text("clearing.role_min_band", choices=BANDS) != ROLE_BAND_NEEDED
    ):
        raise _Refused
    scanner = read.text("scanner")
    if not re.fullmatch(r"[a-z]+/v[0-9]+", scanner):
        raise _Refused
    local_max = read.integer("text_scan.email_local_max_chars", minimum=1)
    domain_max = read.integer("text_scan.email_domain_max_chars", minimum=1)
    max_cell_chars = read.integer("text_scan.max_cell_chars", minimum=1)
    max_at_signs = read.integer("text_scan.max_at_signs_per_cell", minimum=1)
    if max_cell_chars > MAX_CELL_CHARS_MOST or max_at_signs > MAX_AT_SIGNS_MOST:
        raise _Refused
    for class_id in scan:
        # An email is matched inside a window around each `@`, the others over the cell.
        window = local_max + 1 + domain_max if class_id == "email" else max_cell_chars
        if not bounded_time(classes[class_id].text or "", min(window, max_cell_chars)):
            raise _Refused
    return Recognisers(
        version=version,
        scanner=scanner,
        rules={key: read.number("column_rules." + key) for key in _RULES},
        clearing=Clearing(
            max_pattern_cells=PATTERN_CELLS_ALLOWED,
            clearable_types=types,
            clearable_roles=roles,
            role_min_band=ROLE_BAND_NEEDED,
            category_max_distinct=read.integer("clearing.category_max_distinct", minimum=1),
            category_max_distinct_ratio=read.number(
                "clearing.category_max_distinct_ratio", low=0.0, high=1.0
            ),
            birth_date_min_age_years=_at_most(
                read.integer("clearing.birth_date_min_age_years", minimum=1),
                OLD_DATE_AGE_YEARS_MOST,
            ),
            birth_date_share=read.number("clearing.birth_date_share", low=0.0, high=1.0),
            old_date_max_share=read.number(
                "clearing.old_date_max_share", low=0.0, high=OLD_DATE_SHARE_MOST
            ),
            long_digit_run_min_digits=_at_most(
                read.integer("clearing.long_digit_run_min_digits", minimum=1), LONG_DIGIT_RUN_MOST
            ),
            id_like_distinct_ratio=read.number(
                "clearing.id_like_distinct_ratio", low=0.0, high=ID_LIKE_DISTINCT_RATIO_MOST
            ),
            id_like_one_length_share=read.number(
                "clearing.id_like_one_length_share", low=0.0, high=ID_LIKE_ONE_LENGTH_SHARE_MOST
            ),
            statistics_min_cells=read.integer(
                "clearing.statistics_min_cells", minimum=STATISTICS_MIN_CELLS_FLOOR
            ),
            protected_header_words=(
                *PROTECTED_HEADER_WORDS_CORE,
                *(word for word in words if word not in PROTECTED_HEADER_WORDS_CORE),
            ),
        ),
        scan_classes=scan,
        scan_priority=priority,
        email_local_max=local_max,
        email_domain_max=domain_max,
        max_cell_chars=max_cell_chars,
        max_at_signs=max_at_signs,
        classes=classes,
    )


def load_recognisers(config: LoadedConfig) -> Recognisers:
    version = _file(config, RECOGNISERS_FILE).version
    return _load(config, RECOGNISERS_FILE, lambda data: _recognisers(data, version))


@dataclass(frozen=True)
class GateSettings:
    version: str
    recall_structured_cells_min: float
    recall_text_spans_min: float
    recall_columns_min: float
    precision_columns_min: float
    precision_pooled_min: float
    min_planted_columns: dict[str, int]
    min_lookalike_columns: int
    min_planted_spans: int
    min_lookalike_spans: int
    pattern_classes: tuple[str, ...]
    text_classes: tuple[str, ...]
    column_recall_classes: tuple[str, ...]
    masking_classes: tuple[str, ...]
    lookalike_kinds: tuple[str, ...]
    not_gated_items: tuple[str, ...]


def _gate(data: Mapping[str, Any], version: str) -> GateSettings:
    read = _Reader(data)

    def share(path: str) -> float:
        return read.number(path, low=0.0, high=1.0)

    def class_list(path: str) -> tuple[str, ...]:
        found = read.texts(path)
        if not set(found) <= set(CLASS_IDS):
            raise _Refused
        return found

    def words(path: str) -> tuple[str, ...]:
        found = read.texts(path)
        if not all(_NAME.fullmatch(word) for word in found):
            raise _Refused
        return found

    masking = class_list("classes.masking")
    planted = read.mapping("evidence.min_planted_columns")
    if set(planted) != set(masking) or not all(type(v) is int and v >= 0 for v in planted.values()):
        raise _Refused
    return GateSettings(
        version=version,
        recall_structured_cells_min=share("recall.pattern_structured_cells_min"),
        recall_text_spans_min=share("recall.pattern_text_spans_min"),
        recall_columns_min=share("recall.name_address_columns_min"),
        precision_columns_min=share("precision.columns_min"),
        precision_pooled_min=share("precision.pattern_cells_and_spans_min"),
        min_planted_columns=dict(planted),
        min_lookalike_columns=read.integer("evidence.min_lookalike_columns"),
        min_planted_spans=read.integer("evidence.min_planted_spans_per_class"),
        min_lookalike_spans=read.integer("evidence.min_lookalike_spans"),
        pattern_classes=class_list("classes.pattern"),
        text_classes=class_list("classes.text"),
        column_recall_classes=class_list("classes.column_recall"),
        masking_classes=masking,
        lookalike_kinds=words("vocabulary.lookalike_kinds"),
        not_gated_items=words("vocabulary.not_gated_items"),
    )


def load_gate_settings(config: LoadedConfig) -> GateSettings:
    version = _file(config, GATE_FILE).version
    return _load(config, GATE_FILE, lambda data: _gate(data, version))
