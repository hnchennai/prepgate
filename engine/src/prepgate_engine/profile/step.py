# SPDX-License-Identifier: Apache-2.0
"""The profile step: infer types, suggest roles, write `profile.json`.

It changes no cell, so it writes no lineage event. It reads one switch per column,
`pii_cleared`, which only the `detect_pii` step sets. A column that is not cleared is
value-free: counts, null rate, distinct count, inferred type, length range and guarded
shapes. No sample, no top value, no statistic. A cleared column adds coarse statistics
(see `tiers.py`). No column ever shows a minimum or a maximum.

`profile.json` holds no run id and no clock time, so the same file and the same config
give the same bytes.
"""

import json
import logging
from dataclasses import asdict

import polars as pl

from prepgate_engine.context import PROTECTED_HEADER, Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.report import CellKinds, cell_kinds, ingest_report
from prepgate_engine.ingest.xlsx_reader import KIND_NAMES
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.pii.config import RECOGNISERS_FILE, load_recognisers
from prepgate_engine.profile.facts import column_facts
from prepgate_engine.profile.infer import (
    SHARE_DECIMALS,
    ColumnStats,
    Inferred,
    values_expr,
)
from prepgate_engine.profile.shapes import (
    STATUS_EMPTY,
    STATUS_FREE_TEXT,
    STATUS_SMALL_FILE,
    read_shapes,
    shape_query,
    withheld,
)
from prepgate_engine.profile.tiers import (
    TIER_CLEARED,
    TIER_VALUE_FREE,
    check_column,
    cleared_values,
)
from prepgate_engine.settings import (
    DICTIONARY_FILE,
    INGEST_FILE,
    PARSING_FILE,
    PROFILE_FILE,
    ParsingSettings,
    ProfileSettings,
    load_parsing_settings,
    load_profile_settings,
)

QUASI_GENDER = "quasi_gender"
STEP_NAME = "profile"
PROFILE_NAME = "profile.json"
SCHEMA_VERSION = "1.0"
_FILE_KEYS = (
    "format",
    "encoding",
    "encoding_basis",
    "bom",
    "delimiter",
    "line_ending",
    "mixed_line_endings",
    "sheet_index",
    "other_sheets",
    "header_row",
    "data_start_row",
    "data_rows",
    "columns",
    "preamble_rows",
    "band_rows",
    "merged_ranges_header",
    "merged_ranges_data",
    "raw_bytes",
    "raw_sha256",
)
_STRUCTURE_KEYS = (
    "blank_headers",
    "duplicate_headers",
    "unsafe_headers",
    "overflow_columns",
    "empty_columns",
    "ragged_rows",
    "blank_rows",
    "total_rows",
)
_CONFIG_FILES = {
    "ingest": INGEST_FILE,
    "parsing": PARSING_FILE,
    "profile": PROFILE_FILE,
    "dictionary": DICTIONARY_FILE,
    "recognisers": RECOGNISERS_FILE,
}


def _shapes(
    frame: pl.DataFrame,
    inferred: list[Inferred],
    stats: list[ColumnStats],
    parsing: ParsingSettings,
    settings: ProfileSettings,
    small_file: bool,
) -> list[dict[str, object]]:
    """Guarded shapes for every column. All shape queries run together, in parallel."""
    out: list[dict[str, object] | None] = []
    queries: list[pl.LazyFrame] = []
    for name, kind, column in zip(frame.columns, inferred, stats, strict=True):
        if small_file:
            out.append(withheld(STATUS_SMALL_FILE))
        elif column.non_missing == 0:
            out.append(withheld(STATUS_EMPTY))
        elif kind.free_text_like:
            out.append(withheld(STATUS_FREE_TEXT))
        else:
            out.append(None)
            queries.append(shape_query(frame, values_expr(name, parsing), settings))
    results = iter(pl.collect_all(queries)) if queries else iter(())
    return [entry if entry is not None else read_shapes(next(results), settings) for entry in out]


LENGTH_LISTED = "listed"
LENGTH_WITHHELD = "withheld_few_distinct_values"


def _length(column: ColumnStats, settings: ProfileSettings) -> dict[str, object] | None:
    """The length range of a column, or why it is not given. None for a column with no value.

    A range over a handful of values all but names them: a flag column is 1 to 1, and five
    codes of five lengths are 1 to 5. So a column with fewer distinct values than the
    group size gets no range. The real distinct count is used, also in a small file where
    that count itself is not shown.
    """
    if column.len_min is None:
        return None
    if column.distinct < settings.min_group_size:
        return {"status": LENGTH_WITHHELD, "min": None, "max": None}
    return {"status": LENGTH_LISTED, "min": column.len_min, "max": column.len_max}


def _stored_kinds(kinds: CellKinds | None, names: list[str]) -> list[dict[str, int] | None]:
    """XLSX only: how many cells of each column were stored as text, number, date."""
    if kinds is None:
        return [None] * len(names)
    exprs = [
        (pl.col(name) == code).sum().alias(f"{index}|{label}")
        for index, name in enumerate(names)
        for code, label in KIND_NAMES.items()
    ]
    row = kinds.frame.select(exprs).row(0, named=True)
    return [
        {label: int(row[f"{index}|{label}"]) for label in KIND_NAMES.values()}
        for index in range(len(names))
    ]


class ProfileStep:
    name = STEP_NAME
    phase = Phase.INSPECT

    def run(self, ctx: RunContext) -> RunContext:
        if ctx.frame is None:
            raise EngineError(ErrorCode.RAW_FILE_MISSING)
        found = ingest_report(ctx)
        report = asdict(found)
        as_of = ctx.run_inputs.as_of_date
        if as_of is None:
            raise EngineError(ErrorCode.AS_OF_DATE_INVALID)
        parsing = load_parsing_settings(ctx.config)
        settings = load_profile_settings(ctx.config)
        min_cells = load_recognisers(ctx.config).clearing.statistics_min_cells
        frame = ctx.frame
        names = frame.columns
        small_file = frame.height < settings.min_rows_for_counts

        facts = column_facts(ctx)
        stats, inferred, roles = facts.stats, facts.inferred, facts.roles
        shapes = _shapes(frame, inferred, stats, parsing, settings, small_file)
        stored = _stored_kinds(cell_kinds(ctx), names)
        renamed = found.renamed_positions

        columns: list[dict[str, object]] = []
        for index, name in enumerate(names):
            column, kind, role, meta = (
                stats[index],
                inferred[index],
                roles[index],
                ctx.columns[name],
            )
            meta.type = kind.type
            meta.role_suggestion = role.suggestion
            meta.unit_hint = role.unit_hint
            # Gender found by its values alone has no role to say so.
            # A protected word in the header says so too (fix round 1, S1).
            meta.protected = (
                role.protected
                or meta.pii_class == QUASI_GENDER
                or PROTECTED_HEADER in meta.pii_flags
            )
            meta.leakage_suspect = role.leakage_suspect
            meta.leakage_basis = role.leakage_basis
            dates = column.dates if column.dates is not None and column.dates.fits else None
            entry: dict[str, object] = {
                "name": name,
                "position": index + 1,
                "header_shown": index + 1 not in renamed,
                "tier": TIER_CLEARED if meta.pii_cleared else TIER_VALUE_FREE,
                "rows": column.rows,
                "missing": column.missing,
                "missing_rate": round(column.missing / column.rows, SHARE_DECIMALS),
                "null_marker_count": column.null_marker,
                "non_missing": column.non_missing,
                "distinct_count": None if small_file else column.distinct,
                "inferred_type": kind.type,
                "parse_share": kind.parse_share,
                "type_shares": kind.type_shares,
                "length": _length(column, settings),
                "shapes": shapes[index],
                "date_formats": dates.format_counts if dates is not None else None,
                "date_evidence": (
                    {
                        "two_digit_year": dates.two_digit_year,
                        "ambiguous": dates.ambiguous,
                        "month_first": dates.month_first,
                        "day_first_proven": dates.day_first_proven,
                    }
                    if dates is not None
                    else None
                ),
                "xlsx_stored": stored[index],
                "role_suggestion": role.suggestion,
                "outcome": meta.outcome,
                "protected": meta.protected,
                "leakage_suspect": {"flag": role.leakage_suspect, "basis": role.leakage_basis},
            }
            if meta.pii_cleared:
                # The only place value statistics are made. Reached for a cleared column only.
                entry["values"] = cleared_values(
                    frame, name, kind, column.dates, parsing, settings, as_of, min_cells
                )
            check_column(entry)
            columns.append(entry)

        inputs = ctx.run_inputs
        profile = {
            "schema_version": SCHEMA_VERSION,
            "file": {key: report[key] for key in _FILE_KEYS},
            "structure": {key: report[key] for key in _STRUCTURE_KEYS},
            "run_inputs": {
                "as_of_date": as_of.isoformat(),
                "outcome_column": inputs.outcome_column,
                "outcome_meaning": inputs.outcome_meaning,
                "use_cases": list(inputs.use_cases),
            },
            "config": {
                label: {
                    "version": ctx.config.files[path].version,
                    "sha256": ctx.config.files[path].sha256,
                }
                for label, path in _CONFIG_FILES.items()
            },
            "privacy": {
                "min_group_size": settings.min_group_size,
                "min_rows_for_counts": settings.min_rows_for_counts,
                "counts_withheld": small_file,
            },
            "columns": columns,
        }
        text = json.dumps(profile, sort_keys=True, indent=2) + "\n"
        ctx.storage.write_bytes(PROFILE_NAME, text.encode("utf-8"))
        log_event(LogEvent.PROFILE_WRITTEN, level=logging.INFO, columns=len(columns))
        return ctx
