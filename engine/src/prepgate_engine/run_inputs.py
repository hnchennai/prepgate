# SPDX-License-Identifier: Apache-2.0
"""What a person tells the engine about a run: the as-of date, the sheet, the outcome.

Free text typed by a person (dataset name, source system, owner, and since slice 5a the
purpose of the data and how long it is kept) is capped in length,
kept free of control characters and never logged. It goes to `run_inputs.json` in the
bundle and nowhere else.
"""

import json
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.settings import IngestSettings
from prepgate_engine.wording import holds_banned_word

RUN_INPUTS_NAME = "run_inputs.json"
# Purpose and retention (slice 5a) are for the evidence pack's dataset metadata (spec
# section 9, item 4). Optional, like the others.
_TEXT_FIELDS = ("dataset_name", "source_system", "owner", "purpose", "retention")
_KEYS = frozenset(
    {
        "as_of_date",
        "sheet_name",
        "sheet_index",
        "outcome_column",
        "outcome_meaning",
        "use_cases",
        "delimiter",
        "header_row",
        # Slice 5a: the caller says the data is synthetic. The pack then says so too.
        "synthetic",
        *_TEXT_FIELDS,
    }
)
MAX_NAME_CHARS = 256  # a sheet name or a column name given by the caller


@dataclass(frozen=True)
class RunInputs:
    as_of_date: date | None = None
    sheet_name: str | None = None
    sheet_index: int | None = None  # 1-based, among worksheets, as `sheets` lists them
    outcome_column: str | None = None
    outcome_meaning: str | None = None
    dataset_name: str | None = None
    source_system: str | None = None
    owner: str | None = None
    use_cases: tuple[str, ...] = ()
    delimiter: str | None = None  # a delimiter name from config, for example "semicolon"
    header_row: int | None = None  # a source row, 1-based
    purpose: str | None = None  # what the data is for, as the owner says it
    retention: str | None = None  # how long the owner keeps the data, as typed
    synthetic: bool = False  # the caller says the data is made up, not customer data

    def to_json(self) -> dict[str, object]:
        return {
            "as_of_date": self.as_of_date.isoformat() if self.as_of_date else None,
            "sheet_name": self.sheet_name,
            "sheet_index": self.sheet_index,
            "outcome_column": self.outcome_column,
            "outcome_meaning": self.outcome_meaning,
            "dataset_name": self.dataset_name,
            "source_system": self.source_system,
            "owner": self.owner,
            "use_cases": list(self.use_cases),
            "delimiter": self.delimiter,
            "header_row": self.header_row,
            "purpose": self.purpose,
            "retention": self.retention,
            "synthetic": self.synthetic,
        }


def _clean(value: object, limit: int) -> str | None:
    """A trimmed string within `limit` with no control character, or None when absent."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    text = value.strip()
    if len(text) > limit or any(unicodedata.category(char) in ("Cc", "Cs") for char in text):
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    return text or None


def _whole(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 1:
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    return value


def parse_as_of(value: object) -> date | None:
    if value is None:
        return None
    parsed: date | None = None
    if isinstance(value, str) and len(value) == 10:
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            parsed = None
    if parsed is None:
        raise EngineError(ErrorCode.AS_OF_DATE_INVALID)
    return parsed


def _typed(value: object, limit: int) -> str | None:
    """Free text a person typed for the pack. The pack prints it as typed, so a word it
    may never print is refused here (fix round 1 of slice 5a, S7)."""
    text = _clean(value, limit)
    if text is not None and any(unicodedata.category(char) == "Cf" for char in text):
        # A soft hyphen or a zero-width space inside a word hides it from the word check,
        # and the pack prints the text as typed (fix round 2 of slice 5a, R1).
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    if text is not None and holds_banned_word(text):
        raise EngineError(ErrorCode.RUN_INPUT_WORDING)
    return text


def build_run_inputs(raw: Mapping[str, Any], settings: IngestSettings) -> RunInputs:
    """Check what the caller gave against the lists in config. Unknown keys are refused."""
    if not all(isinstance(key, str) for key in raw) or not set(raw) <= _KEYS:
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    use_cases = raw.get("use_cases") or []
    if not isinstance(use_cases, list | tuple) or len(use_cases) > settings.max_use_cases:
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    if not all(case in settings.use_cases for case in use_cases):
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    if len(set(use_cases)) != len(use_cases):
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    outcome_column = _clean(raw.get("outcome_column"), MAX_NAME_CHARS)
    outcome_meaning = raw.get("outcome_meaning")
    if outcome_meaning is not None and outcome_meaning not in settings.outcome_meanings:
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    # A meaning needs a column, and a column needs a meaning.
    if (outcome_column is None) != (outcome_meaning is None):
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    delimiter = raw.get("delimiter")
    if delimiter is not None and delimiter not in settings.delimiters:
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    sheet_name = _clean(raw.get("sheet_name"), MAX_NAME_CHARS)
    sheet_index = _whole(raw.get("sheet_index"))
    if sheet_name is not None and sheet_index is not None:
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    synthetic = raw.get("synthetic", False)
    if type(synthetic) is not bool:
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    return RunInputs(
        as_of_date=parse_as_of(raw.get("as_of_date")),
        sheet_name=sheet_name,
        sheet_index=sheet_index,
        outcome_column=outcome_column,
        outcome_meaning=outcome_meaning,
        dataset_name=_typed(raw.get("dataset_name"), settings.max_text_chars),
        source_system=_typed(raw.get("source_system"), settings.max_text_chars),
        owner=_typed(raw.get("owner"), settings.max_text_chars),
        use_cases=tuple(use_cases),
        delimiter=delimiter,
        header_row=_whole(raw.get("header_row")),
        purpose=_typed(raw.get("purpose"), settings.max_text_chars),
        retention=_typed(raw.get("retention"), settings.max_text_chars),
        synthetic=synthetic,
    )


def run_inputs_bytes(inputs: RunInputs) -> bytes:
    return (json.dumps(inputs.to_json(), sort_keys=True, indent=2) + "\n").encode("utf-8")


def read_run_inputs(data: bytes, settings: IngestSettings) -> RunInputs:
    """Read a `run_inputs.json`, from the caller or from the bundle Inspect wrote."""
    raw: object = None
    try:
        raw = json.loads(data)
    except (ValueError, RecursionError):  # bad JSON, or JSON nested too deep to read
        raw = None
    if not isinstance(raw, dict):
        raise EngineError(ErrorCode.RUN_INPUT_INVALID)
    return build_run_inputs(raw, settings)
