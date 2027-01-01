# SPDX-License-Identifier: Apache-2.0
"""Typed views of the engine's own config files.

Every limit, list and pattern the engine uses is read here from `config/`. A missing
file or a wrong value is refused with a fixed message. The log line before it names
the file, never the value.
"""

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from prepgate_engine.config import ConfigFile, LoadedConfig
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.logging_setup import LogEvent, log_event

INGEST_FILE = "ingest/ingest.yaml"
PARSING_FILE = "parsing/parsing.yaml"
PROFILE_FILE = "profile/profile.yaml"
DICTIONARY_FILE = "dictionary/loan_tape.yaml"
CHECKS_FILE = "checks/checks.yaml"

PREAMBLE_POLICIES = ("leave_out", "refuse")
EXPECTED_TYPES = (
    "id",
    "code",
    "category",
    "date",
    "amount",
    "number",
    "integer",
    "boolean",
    "text",
    "free_text",
)
BANDS = ("high", "medium", "low")
# The smallest group the profile may describe. A floor in code, so that an edit to
# `privacy.min_group_size` can lower the guard but never switch it off.
MIN_GROUP_FLOOR = 5
_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")


class _Refused(Exception):
    """A value in a config file is missing or wrong. It carries nothing."""


class _Reader:
    """Reads values out of one parsed config file. Any surprise raises `_Refused`."""

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._data = data

    def _find(self, path: str) -> Any:
        node: Any = self._data
        for part in path.split("."):
            if not isinstance(node, Mapping) or part not in node:
                raise _Refused
            node = node[part]
        return node

    def integer(self, path: str, *, minimum: int = 0) -> int:
        value = self._find(path)
        if type(value) is not int or value < minimum:
            raise _Refused
        return value

    def number(self, path: str, *, low: float = 0.0, high: float = float("inf")) -> float:
        value = self._find(path)
        if type(value) not in (int, float) or not low <= value <= high:
            raise _Refused
        return float(value)

    def boolean(self, path: str) -> bool:
        value = self._find(path)
        if type(value) is not bool:
            raise _Refused
        return value

    def text(self, path: str, *, choices: tuple[str, ...] | None = None) -> str:
        value = self._find(path)
        if not isinstance(value, str) or (choices is not None and value not in choices):
            raise _Refused
        return value

    def texts(self, path: str, *, allow_empty: bool = False) -> tuple[str, ...]:
        value = self._find(path)
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise _Refused
        if not allow_empty and not value:
            raise _Refused
        if len(set(value)) != len(value):
            raise _Refused
        return tuple(value)

    def numbers(self, path: str, *, low: float, high: float) -> tuple[float, ...]:
        value = self._find(path)
        if not isinstance(value, list) or not value:
            raise _Refused
        if not all(type(item) in (int, float) and low <= item <= high for item in value):
            raise _Refused
        return tuple(float(item) for item in value)

    def mapping(self, path: str) -> Mapping[Any, Any]:
        value = self._find(path)
        if not isinstance(value, Mapping) or not value:
            raise _Refused
        return value

    def text_mapping(self, path: str) -> dict[str, str]:
        value = self.mapping(path)
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
            raise _Refused
        return dict(value)

    def items(self, path: str) -> list[Mapping[Any, Any]]:
        value = self._find(path)
        if not isinstance(value, list) or not value:
            raise _Refused
        if not all(isinstance(item, Mapping) for item in value):
            raise _Refused
        return list(value)


def _file(config: LoadedConfig, path: str) -> ConfigFile:
    found = config.files.get(path)
    if found is None:
        log_event(
            LogEvent.CONFIG_REFUSED,
            level=logging.ERROR,
            code=ErrorCode.CONFIG_FILE_NEEDED.value,
            config_file=path,
        )
        raise EngineError(ErrorCode.CONFIG_FILE_NEEDED)
    return found


def _invalid(path: str) -> EngineError:
    log_event(
        LogEvent.CONFIG_REFUSED,
        level=logging.ERROR,
        code=ErrorCode.CONFIG_VALUE_INVALID.value,
        config_file=path,
    )
    return EngineError(ErrorCode.CONFIG_VALUE_INVALID)


def _pattern(text: str) -> re.Pattern[str]:
    try:
        return re.compile(text)
    except re.error:
        pass
    raise _Refused


def _patterns(read: _Reader, path: str) -> tuple[re.Pattern[str], ...]:
    return tuple(_pattern(text) for text in read.text_mapping(path).values())


# --- ingest ---


@dataclass(frozen=True)
class IngestSettings:
    max_bytes: int
    max_rows: int
    max_columns: int
    max_cells_csv: int
    max_cells_xlsx: int
    max_unpacked_mb: int
    fallback_encodings: tuple[str, ...]
    delimiters: dict[str, str]
    sniff_records: int
    quote_char: str
    chunk_rows: int
    chunk_cells: int
    max_shared_strings: int
    max_shared_strings_mb: int
    max_text_mb: int
    max_merged_ranges: int
    max_meta_part_mb: int
    max_zip_entries: int
    header_scan_rows: int
    header_fill_min: float
    label_share_min: float
    header_word_share_min: float
    small_file_data_rows: int
    small_file_header_word_share_min: float
    placeholder_header: re.Pattern[str]
    header_recurrence_scan_rows: int
    header_recurrence_cells_min: int
    header_recurrence_share_min: float
    band_distinct_share_max: float
    foot_scan_rows: int
    total_keywords: tuple[str, ...]
    sparse_fill_max: float
    sum_tolerance: float
    preamble_policy: str
    header_max_chars: int
    header_max_digits: int
    header_forbid_chars: tuple[str, ...]
    header_forbid_anywhere: tuple[re.Pattern[str], ...]
    header_forbid_digits_together: tuple[re.Pattern[str], ...]
    header_forbid_whole_cell: tuple[re.Pattern[str], ...]
    max_text_chars: int
    max_use_cases: int
    outcome_meanings: tuple[str, ...]
    use_cases: tuple[str, ...]


def _ingest(read: _Reader) -> IngestSettings:
    delimiters = read.text_mapping("csv.delimiters")
    if not all(_NAME.fullmatch(name) and len(char) == 1 for name, char in delimiters.items()):
        raise _Refused
    if len(set(delimiters.values())) != len(delimiters):
        raise _Refused
    quote_char = read.text("csv.quote_char")
    if quote_char != '"':  # the readers are written for the double quote only
        raise _Refused
    encodings = read.texts("csv.fallback_encodings", allow_empty=True)
    if not set(encodings) <= {"windows-1252"}:
        raise _Refused
    names = (*read.texts("run_inputs.outcome_meanings"), *read.texts("run_inputs.use_cases"))
    if not all(_NAME.fullmatch(name) for name in names):
        raise _Refused
    return IngestSettings(
        max_bytes=read.integer("caps.max_bytes", minimum=1),
        max_rows=read.integer("caps.max_rows", minimum=1),
        max_columns=read.integer("caps.max_columns", minimum=1),
        max_cells_csv=read.integer("caps.max_cells.csv", minimum=1),
        max_cells_xlsx=read.integer("caps.max_cells.xlsx", minimum=1),
        max_unpacked_mb=read.integer("caps.max_unpacked_mb", minimum=1),
        fallback_encodings=encodings,
        delimiters=delimiters,
        sniff_records=read.integer("csv.sniff_records", minimum=1),
        quote_char=quote_char,
        chunk_rows=read.integer("xlsx.chunk_rows", minimum=1),
        chunk_cells=read.integer("xlsx.chunk_cells", minimum=1),
        max_shared_strings=read.integer("xlsx.max_shared_strings", minimum=1),
        max_shared_strings_mb=read.integer("xlsx.max_shared_strings_mb", minimum=1),
        max_text_mb=read.integer("xlsx.max_text_mb", minimum=1),
        max_merged_ranges=read.integer("xlsx.max_merged_ranges", minimum=0),
        max_meta_part_mb=read.integer("xlsx.max_meta_part_mb", minimum=1),
        max_zip_entries=read.integer("xlsx.max_zip_entries", minimum=1),
        header_scan_rows=read.integer("structure.header_scan_rows", minimum=1),
        header_fill_min=read.number("structure.header_fill_min", low=0.01, high=1.0),
        label_share_min=read.number("structure.label_share_min", low=0.01, high=1.0),
        header_word_share_min=read.number("structure.header_word_share_min", low=0.01, high=1.0),
        small_file_data_rows=read.integer("structure.small_file_data_rows", minimum=0),
        small_file_header_word_share_min=read.number(
            "structure.small_file_header_word_share_min", low=0.01, high=1.0
        ),
        placeholder_header=_pattern(
            "(?i:" + read.text("structure.placeholder_header_pattern") + ")"
        ),
        header_recurrence_scan_rows=read.integer(
            "structure.header_recurrence_scan_rows", minimum=1
        ),
        header_recurrence_cells_min=read.integer(
            "structure.header_recurrence_cells_min", minimum=1
        ),
        header_recurrence_share_min=read.number(
            "structure.header_recurrence_share_min", low=0.01, high=1.0
        ),
        band_distinct_share_max=read.number("structure.band_distinct_share_max", low=0.0, high=1.0),
        foot_scan_rows=read.integer("structure.foot_scan_rows", minimum=0),
        total_keywords=tuple(
            word.strip().lower() for word in read.texts("structure.total_keywords")
        ),
        sparse_fill_max=read.number("structure.sparse_fill_max", low=0.0, high=1.0),
        sum_tolerance=read.number("structure.sum_tolerance", low=0.0),
        preamble_policy=read.text("structure.preamble_policy", choices=PREAMBLE_POLICIES),
        header_max_chars=read.integer("header_safety.max_chars", minimum=1),
        header_max_digits=read.integer("header_safety.max_digits", minimum=0),
        header_forbid_chars=read.texts("header_safety.forbid_chars", allow_empty=True),
        header_forbid_anywhere=_patterns(read, "header_safety.forbid_patterns.anywhere"),
        header_forbid_digits_together=_patterns(
            read, "header_safety.forbid_patterns.anywhere_digits_together"
        ),
        header_forbid_whole_cell=_patterns(read, "header_safety.forbid_patterns.whole_cell"),
        max_text_chars=read.integer("run_inputs.max_text_chars", minimum=1),
        max_use_cases=read.integer("run_inputs.max_use_cases", minimum=1),
        outcome_meanings=read.texts("run_inputs.outcome_meanings"),
        use_cases=read.texts("run_inputs.use_cases"),
    )


# --- parsing ---


@dataclass(frozen=True)
class DateFormat:
    label: str
    gate: str
    parse: str
    numeric: bool

    @property
    def two_digit_year(self) -> bool:
        return self.parse.endswith("%y")

    @property
    def has_time(self) -> bool:
        return "%H" in self.parse


@dataclass(frozen=True)
class ParsingSettings:
    null_markers: tuple[str, ...]
    truthy: tuple[str, ...]
    falsy: tuple[str, ...]
    currency_prefixes: tuple[str, ...]
    grouping_patterns: tuple[str, ...]
    type_share_min: float
    id_distinct_ratio_min: float
    id_modal_length_share_min: float
    id_min_digits: int
    id_formatted_share_min: float
    id_leading_zero_share_min: float
    code_max_chars: int
    category_max_distinct: int
    category_max_distinct_ratio: float
    free_text_mean_chars: float
    free_text_space_share: float
    window_past_years: int
    birth_dates_never_future: bool
    date_formats: tuple[DateFormat, ...]
    type_compatibility: dict[str, tuple[str, ...]]


def _lowered(values: tuple[str, ...]) -> tuple[str, ...]:
    lowered = tuple(value.strip().lower() for value in values)
    if len(set(lowered)) != len(lowered) or not all(lowered):
        raise _Refused
    return lowered


def _date_formats(read: _Reader) -> tuple[DateFormat, ...]:
    formats: list[DateFormat] = []
    for item in read.items("dates.formats"):
        if set(item) != {"label", "gate", "parse", "numeric"}:
            raise _Refused
        label, gate, parse, numeric = (item[key] for key in ("label", "gate", "parse", "numeric"))
        if not (isinstance(label, str) and _NAME.fullmatch(label)):
            raise _Refused
        if not (isinstance(gate, str) and gate.startswith("^") and gate.endswith("$")):
            raise _Refused
        if not isinstance(parse, str) or type(numeric) is not bool:
            raise _Refused
        _pattern(gate)
        # Our own century rule rewrites the last two characters, so %y must come last.
        if "%y" in parse and not parse.endswith("%y"):
            raise _Refused
        formats.append(DateFormat(label, gate, parse, numeric))
    if len({fmt.label for fmt in formats}) != len(formats):
        raise _Refused
    return tuple(formats)


def _parsing(read: _Reader) -> ParsingSettings:
    if read.boolean("dates.day_first") is not True:  # month-first files are not read in v0.1
        raise _Refused
    compatibility: dict[str, tuple[str, ...]] = {}
    for expected in read.mapping("type_compatibility"):
        if expected not in EXPECTED_TYPES:
            raise _Refused
        compatibility[expected] = read.texts("type_compatibility." + expected)
    if set(compatibility) != set(EXPECTED_TYPES):
        raise _Refused
    grouping = tuple(read.text_mapping("numbers.grouping_patterns").values())
    for pattern in grouping:
        _pattern(pattern)
    return ParsingSettings(
        null_markers=_lowered(read.texts("null_markers")),
        truthy=_lowered(read.texts("boolean_tokens.truthy")),
        falsy=_lowered(read.texts("boolean_tokens.falsy")),
        currency_prefixes=_lowered(read.texts("numbers.currency_prefixes", allow_empty=True)),
        grouping_patterns=grouping,
        type_share_min=read.number("type_inference.type_share_min", low=0.5, high=1.0),
        id_distinct_ratio_min=read.number(
            "type_inference.id_distinct_ratio_min", low=0.0, high=1.0
        ),
        id_modal_length_share_min=read.number(
            "type_inference.id_modal_length_share_min", low=0.0, high=1.0
        ),
        id_min_digits=read.integer("type_inference.id_min_digits", minimum=1),
        id_formatted_share_min=read.number(
            "type_inference.id_formatted_share_min", low=0.0, high=1.0
        ),
        id_leading_zero_share_min=read.number(
            "type_inference.id_leading_zero_share_min", low=0.0, high=1.0
        ),
        code_max_chars=read.integer("type_inference.code_max_chars", minimum=1),
        category_max_distinct=read.integer("type_inference.category_max_distinct", minimum=1),
        category_max_distinct_ratio=read.number(
            "type_inference.category_max_distinct_ratio", low=0.0, high=1.0
        ),
        free_text_mean_chars=read.number("type_inference.free_text_mean_chars", low=1.0),
        free_text_space_share=read.number(
            "type_inference.free_text_space_share", low=0.0, high=1.0
        ),
        window_past_years=read.integer("dates.two_digit_year.window_past_years", minimum=0),
        birth_dates_never_future=read.boolean("dates.two_digit_year.birth_dates_never_future"),
        date_formats=_date_formats(read),
        type_compatibility=compatibility,
    )


# --- profile ---


QUANTILE_LOWEST = 0.05
QUANTILE_HIGHEST = 0.95


@dataclass(frozen=True)
class ProfileSettings:
    min_group_size: int
    min_rows_for_counts: int
    max_shape_chars: int
    max_shapes_listed: int
    max_top_values: int
    shape_alphabet_keep: str
    quantiles: tuple[float, ...]


def _profile(read: _Reader) -> ProfileSettings:
    return ProfileSettings(
        min_group_size=read.integer("privacy.min_group_size", minimum=MIN_GROUP_FLOOR),
        min_rows_for_counts=read.integer("privacy.min_rows_for_counts", minimum=1),
        max_shape_chars=read.integer("privacy.max_shape_chars", minimum=1),
        max_shapes_listed=read.integer("privacy.max_shapes_listed", minimum=0),
        max_top_values=read.integer("privacy.max_top_values", minimum=0),
        shape_alphabet_keep=read.text("privacy.shape_alphabet_keep"),
        # A percentile nearer the end than these is close to one row's value. Fixed here.
        quantiles=read.numbers(
            "cleared_tier.quantiles", low=QUANTILE_LOWEST, high=QUANTILE_HIGHEST
        ),
    )


# --- dictionary ---


@dataclass(frozen=True)
class Role:
    id: str
    label: str
    expected_type: str
    core_credit_model: bool
    protected: bool
    leakage_suspect: bool
    leakage_when_outcome: tuple[str, ...]
    multiple: bool
    pii_class: str | None
    synonyms: tuple[str, ...]


@dataclass(frozen=True)
class Dictionary:
    roles: tuple[Role, ...]
    token_aliases: dict[str, str]
    stop_tokens: frozenset[str]
    unit_tokens: dict[str, str]
    leakage_keywords: tuple[str, ...]
    scores: dict[str, float]
    min_subset_coverage: float
    bands: dict[str, float]
    max_alternatives: int
    # The weakest band of a suggestion that a check may use when no role is confirmed.
    min_band_for_checks: str = "high"


_ROLE_KEYS = {
    "id",
    "label",
    "expected_type",
    "core_credit_model",
    "protected",
    "leakage_suspect",
    "multiple",
    "synonyms",
}
_ROLE_OPTIONAL = {"pii_class", "leakage_suspect_when_outcome"}
_SCORE_KEYS = (
    "exact_synonym",
    "token_set_equal",
    "token_suffix",
    "token_subset_base",
    "token_subset_coverage_weight",
    "type_agrees",
    "type_disagrees",
)


def _string_keys_only(node: Any) -> bool:
    """YAML reads a bare `no` or `on` as a boolean. A key like that is a typing slip."""
    if isinstance(node, Mapping):
        return all(isinstance(key, str) and _string_keys_only(value) for key, value in node.items())
    if isinstance(node, list):
        return all(_string_keys_only(item) for item in node)
    return True


def _role(item: Mapping[Any, Any]) -> Role:
    keys = set(item)
    if not (keys >= _ROLE_KEYS and keys <= _ROLE_KEYS | _ROLE_OPTIONAL):
        raise _Refused
    read = _Reader(item)
    role_id = read.text("id")
    synonyms = read.texts("synonyms")
    if not _NAME.fullmatch(role_id) or not all(_NAME.fullmatch(s) for s in synonyms):
        raise _Refused
    pii_class = read.text("pii_class") if "pii_class" in item else None
    when = (
        read.texts("leakage_suspect_when_outcome") if "leakage_suspect_when_outcome" in item else ()
    )
    return Role(
        id=role_id,
        label=read.text("label"),
        expected_type=read.text("expected_type", choices=EXPECTED_TYPES),
        core_credit_model=read.boolean("core_credit_model"),
        protected=read.boolean("protected"),
        leakage_suspect=read.boolean("leakage_suspect"),
        leakage_when_outcome=when,
        multiple=read.boolean("multiple"),
        pii_class=pii_class,
        synonyms=synonyms,
    )


def _dictionary(read: _Reader, data: Mapping[str, Any]) -> Dictionary:
    if not _string_keys_only(data):
        raise _Refused
    roles = tuple(_role(item) for item in read.items("roles"))
    synonyms = [synonym for role in roles for synonym in role.synonyms]
    if len({role.id for role in roles}) != len(roles) or len(set(synonyms)) != len(synonyms):
        raise _Refused
    scores = {key: read.number("matching.scores." + key, low=-1.0, high=1.0) for key in _SCORE_KEYS}
    bands = {key: read.number("matching.bands." + key, low=0.0, high=1.0) for key in BANDS}
    if not bands["high"] > bands["medium"] > bands["low"]:
        raise _Refused
    return Dictionary(
        roles=roles,
        token_aliases=read.text_mapping("token_aliases"),
        stop_tokens=frozenset(read.texts("stop_tokens")),
        unit_tokens=read.text_mapping("unit_tokens"),
        leakage_keywords=read.texts("leakage_keywords"),
        scores=scores,
        min_subset_coverage=read.number("matching.min_subset_coverage", low=0.0, high=1.0),
        bands=bands,
        max_alternatives=read.integer("matching.max_alternatives", minimum=0),
        min_band_for_checks=read.text("matching.min_band_for_checks", choices=BANDS),
    )


# --- checks ---

CHECK_DIMENSIONS = (
    "completeness",
    "consistency",
    "timeliness",
    "validity",
    "structure",
    "uniqueness",
    "outliers",
)
CHECK_UNITS = ("cell", "row", "column", "file")
CHECK_SEVERITIES = ("gate_candidate", "warning", "info")
CHECK_SCOPES = ("file", "all_columns", "roles", "types")
CHECK_SLICES = ("2a", "3a")
CHECK_ORIGINS = ("spec-5", "spec-8", "design")
# What `types` may name: a role's expected type, or a type the profile infers.
CHECK_TYPES = (*EXPECTED_TYPES, "decimal", "mixed")
MAX_SAMPLE_ROWS = 1000
_CHECK_ID = re.compile(r"[A-Z]{3}-[0-9]{3}")
_CHECK_KEYS = {
    "id",
    "name",
    "dimension",
    "family",
    "unit",
    "measures",
    "why",
    "pass_share",
    "severity",
    "applies_to",
    "roles",
    "params",
    "slice",
    "origin",
}
_PLAIN_TEXT = re.compile(r"[A-Za-z0-9 ,.()'-]{1,80}")
MAX_WHY_CHARS = 200  # one plain sentence: why the check matters (spec D49)

type ParamValue = int | float | bool | str


@dataclass(frozen=True)
class CheckEntry:
    """One entry of the check catalogue. Every string in it was written in config."""

    id: str
    name: str
    dimension: str
    family: str
    unit: str
    severity: str
    applies_to: str
    types: tuple[str, ...]
    all_of: tuple[str, ...]
    any_of: tuple[str, ...]
    params: dict[str, ParamValue]
    slice: str
    origin: str
    why: str = ""  # why the check matters, one sentence for the checks page (D49)


@dataclass(frozen=True)
class HeuristicFloor:
    """How close a heuristic check must come to the generator's manifest. Read by CI."""

    recall_min: float
    precision_min: float | None


@dataclass(frozen=True)
class CheckCatalogue:
    version: str
    sha256: str
    sample_rows: int
    pass_share_decimals: int
    entries: tuple[CheckEntry, ...]
    heuristic: dict[str, HeuristicFloor]


def _check_entry(item: Mapping[Any, Any], roles: frozenset[str]) -> CheckEntry:
    keys = set(item)
    if not (keys >= _CHECK_KEYS and keys <= _CHECK_KEYS | {"types"}):
        raise _Refused
    read = _Reader(item)
    check_id = read.text("id")
    name = read.text("name")
    family = read.text("family")
    if not (_CHECK_ID.fullmatch(check_id) and _PLAIN_TEXT.fullmatch(name)):
        raise _Refused
    if not _NAME.fullmatch(family):
        raise _Refused
    read.text("measures")
    why = read.text("why")
    if not why.strip() or why != why.strip() or len(why) > MAX_WHY_CHARS:
        raise _Refused
    read.text("pass_share")
    needs = item["roles"]
    if not isinstance(needs, Mapping) or not set(needs) <= {"all_of", "any_of"}:
        raise _Refused
    all_of = read.texts("roles.all_of") if "all_of" in needs else ()
    any_of = read.texts("roles.any_of") if "any_of" in needs else ()
    if (all_of and any_of) or not set(all_of) | set(any_of) <= roles:
        raise _Refused
    applies_to = read.text("applies_to", choices=CHECK_SCOPES)
    types = read.texts("types") if "types" in item else ()
    if not set(types) <= set(CHECK_TYPES) or bool(types) != (applies_to == "types"):
        raise _Refused
    if applies_to == "roles" and not (all_of or any_of):
        raise _Refused
    params = item["params"]
    if not isinstance(params, Mapping):
        raise _Refused
    for key, value in params.items():
        if not (isinstance(key, str) and _NAME.fullmatch(key)):
            raise _Refused
        if type(value) not in (int, float, bool, str):
            raise _Refused
        if isinstance(value, str) and len(value) > 200:
            raise _Refused
    return CheckEntry(
        id=check_id,
        name=name,
        dimension=read.text("dimension", choices=CHECK_DIMENSIONS),
        family=family,
        unit=read.text("unit", choices=CHECK_UNITS),
        severity=read.text("severity", choices=CHECK_SEVERITIES),
        applies_to=applies_to,
        types=types,
        all_of=all_of,
        any_of=any_of,
        params=dict(params),
        slice=read.text("slice", choices=CHECK_SLICES),
        origin=read.text("origin", choices=CHECK_ORIGINS),
        why=why,
    )


def _floors(read: _Reader, ids: set[str]) -> dict[str, HeuristicFloor]:
    floors: dict[str, HeuristicFloor] = {}
    for check_id, item in read.mapping("manifest_comparison.heuristic").items():
        if check_id not in ids or not isinstance(item, Mapping):
            raise _Refused
        if not ({"recall_min"} <= set(item) <= {"recall_min", "precision_min"}):
            raise _Refused
        inner = _Reader(item)
        floors[check_id] = HeuristicFloor(
            recall_min=inner.number("recall_min", low=0.0, high=1.0),
            precision_min=(
                inner.number("precision_min", low=0.0, high=1.0)
                if "precision_min" in item
                else None
            ),
        )
    return floors


def _catalogue(read: _Reader, data: Mapping[str, Any], found: ConfigFile, roles: frozenset[str]):
    if not _string_keys_only(data):
        raise _Refused
    entries = tuple(_check_entry(item, roles) for item in read.items("checks"))
    ids = {entry.id for entry in entries}
    if len(ids) != len(entries):
        raise _Refused
    sample_rows = read.integer("defaults.sample_rows", minimum=0)
    if sample_rows > MAX_SAMPLE_ROWS:
        raise _Refused
    decimals = read.integer("defaults.pass_share_decimals", minimum=1)
    if decimals > 6:  # more places would put a run of eight digits in a share
        raise _Refused
    return CheckCatalogue(
        version=found.version,
        sha256=found.sha256,
        sample_rows=sample_rows,
        pass_share_decimals=decimals,
        entries=entries,
        heuristic=_floors(read, ids),
    )


def invalid_config_value(path: str) -> EngineError:
    """For a check whose own settings are wrong. The log line names the file."""
    return _invalid(path)


# --- loaders ---


def _load[T](config: LoadedConfig, path: str, build: Callable[[Mapping[str, Any]], T]) -> T:
    data = _file(config, path).data
    try:
        return build(data)
    except _Refused:
        pass
    # Out of the except block, so the new error is not chained to the one caught.
    raise _invalid(path)


def load_ingest_settings(config: LoadedConfig) -> IngestSettings:
    return _load(config, INGEST_FILE, lambda data: _ingest(_Reader(data)))


def load_parsing_settings(config: LoadedConfig) -> ParsingSettings:
    return _load(config, PARSING_FILE, lambda data: _parsing(_Reader(data)))


def load_profile_settings(config: LoadedConfig) -> ProfileSettings:
    return _load(config, PROFILE_FILE, lambda data: _profile(_Reader(data)))


def load_dictionary(config: LoadedConfig) -> Dictionary:
    return _load(config, DICTIONARY_FILE, lambda data: _dictionary(_Reader(data), data))


def load_check_catalogue(config: LoadedConfig) -> CheckCatalogue:
    """The catalogue as written. `checks.validate_catalogue` holds it against the code."""
    roles = frozenset(role.id for role in load_dictionary(config).roles)
    found = _file(config, CHECKS_FILE)
    return _load(config, CHECKS_FILE, lambda data: _catalogue(_Reader(data), data, found, roles))
