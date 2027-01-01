# SPDX-License-Identifier: Apache-2.0
"""The standardise step of Apply: the safe fixes of spec decision D6, and nothing else.

A fix changes how a value is written, never what it says. If a fix would need a guess,
the cell is left exactly as it was and counted.
- trim: white space at both ends of a cell, every column. A zero-width space and a byte
  order mark at the ends go too: they print nothing, and a PAN with one in front would
  not validate and would get a second token.
- null markers: a cell that is a null marker from config, or blank, becomes empty.
- dates: a date is rewritten as YYYY-MM-DD. A date written with day and month as numbers
  is rewritten only when the column itself proves day first. A two-digit year and a date
  with a time are left: the first would need a guess, the second would lose the time.
- numbers: grouping commas and a currency mark are taken out. The digits stay as text,
  so nothing is rounded and no leading zero is lost.
- codes: one space between words and upper case, for a confirmed code role only.

Never: a dropped row, a filled null, a touched ID. Date, number and code fixes skip
every PII column and every column whose role expects an id. Columns stay text.

Every fix that changed a cell of a column is one lineage event for that column, with
the number of cells that differ, counted from the column before and after. Parameters
come from config and counts. All parsing is non-strict, so no Polars message can carry
a cell.
"""

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import polars as pl

from prepgate_engine.apply.shape import assert_same_shape
from prepgate_engine.checks.view import BASIS_CONFIRMED, NUMBER_KINDS, ColumnRef, resolve_columns
from prepgate_engine.config import LoadedConfig
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.report import ingest_report
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.parsing import (
    amount_mask,
    date_evidence,
    is_missing,
    is_null_marker,
    parse_date,
    trimmed,
)
from prepgate_engine.parsing.numbers import _strip_pattern
from prepgate_engine.settings import (
    ParsingSettings,
    _file,
    _load,
    _Reader,
    _Refused,
    load_dictionary,
    load_parsing_settings,
)

STEP_NAME = "standardise"
SAFE_FIXES_FILE = "standardise/safe_fixes.yaml"
OP_TRIM = "std_trim"
OP_NULL = "std_null"
OP_DATE = "std_date"
OP_DATE_SKIPPED = "std_date_skipped"
OP_NUMBER = "std_number"
OP_NUMBER_SKIPPED = "std_number_skipped"
SKIP_ID_LIKE = "near_unique_long_digit_runs"
OP_CODE = "std_code"
OP_SUMMARY = "std_summary"
ISO = "%Y-%m-%d"
ISO_LABEL = "YYYY-MM-DD"
ISO_CELL = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
_FIXES = ("trim", "nulls", "dates", "numbers", "codes")
QUASI_DOB = "quasi_dob"
# White space, a zero-width space and a byte order mark at either end of a cell.
_INVISIBLE = r"\x{200B}\x{FEFF}"
_EDGES = rf"^[\s{_INVISIBLE}]+|[\s{_INVISIBLE}]+$"
_INVISIBLE_AT_EDGE = rf"^\s*[{_INVISIBLE}]|[{_INVISIBLE}]\s*$"


def _trim(cell: pl.Expr) -> pl.Expr:
    return cell.str.replace_all(_EDGES, "")


@dataclass(frozen=True)
class SafeFixes:
    version: str
    trim: bool
    nulls: bool
    dates: bool
    numbers: bool
    codes: bool
    currency_unit: str
    unit_min_share: float = 0.5
    id_like_min_digits: int = 10
    id_like_min_long_share: float = 0.9
    id_like_min_distinct_share: float = 0.9

    @property
    def enabled(self) -> list[str]:
        return [name for name in _FIXES if getattr(self, name)]


def _safe_fixes(data: Mapping[str, Any], version: str) -> SafeFixes:
    read = _Reader(data)
    if set(read.mapping("fixes")) != set(_FIXES):
        raise _Refused
    unit = read.text("currency_unit")
    if not re.fullmatch(r"[A-Z]{3}", unit):
        raise _Refused
    skip = "number_skip_id_like."
    return SafeFixes(
        version=version,
        currency_unit=unit,
        unit_min_share=read.number("unit_min_share", low=0.0001, high=1.0),
        id_like_min_digits=read.integer(skip + "min_digits", minimum=1),
        id_like_min_long_share=read.number(skip + "min_long_share", low=0.0001, high=1.0),
        id_like_min_distinct_share=read.number(skip + "min_distinct_share", low=0.0001, high=1.0),
        **{name: read.boolean("fixes." + name) for name in _FIXES},
    )


def load_safe_fixes(config: LoadedConfig) -> SafeFixes:
    version = _file(config, SAFE_FIXES_FILE).version
    return _load(config, SAFE_FIXES_FILE, lambda data: _safe_fixes(data, version))


def _changed(frame: pl.DataFrame, exprs: dict[str, pl.Expr]) -> dict[str, int]:
    """Per column: how many cells the new expression changes, counted on the data."""
    if not exprs:
        return {}
    row = frame.select(
        [pl.col(name).ne_missing(expr).sum().alias(name) for name, expr in exprs.items()]
    ).row(0, named=True)
    return {name: int(count) for name, count in row.items()}


def _apply(frame: pl.DataFrame, exprs: dict[str, pl.Expr], counts: dict[str, int]) -> pl.DataFrame:
    """Only the columns a fix really changes are replaced."""
    changed = [
        expr.cast(pl.String, strict=False).alias(name)
        for name, expr in exprs.items()
        if counts.get(name)
    ]
    return frame.with_columns(changed) if changed else frame


def _id_like(
    frame: pl.DataFrame, names: list[str], parsing: ParsingSettings, fixes: SafeFixes
) -> dict[str, dict[str, Any]]:
    """Columns the number fix leaves alone because their numbers look like IDs, with the
    counts lineage records. Counted on the column, never shown."""
    if not names:
        return {}
    strip = _strip_pattern(parsing)
    exprs: list[pl.Expr] = []
    for place, name in enumerate(names):
        cell = pl.col(name)
        number = amount_mask(cell, parsing)
        whole = trimmed(cell).str.replace_all(strip, "").str.replace(r"\..*$", "")
        digits = whole.str.replace_all(r"[^0-9]", "").str.len_chars()
        long = number & (digits >= fixes.id_like_min_digits).fill_null(False)
        exprs += [
            number.sum().alias(f"{place}~n"),
            long.sum().alias(f"{place}~long"),
            trimmed(cell).filter(number).n_unique().alias(f"{place}~distinct"),
        ]
    row = frame.select(exprs).row(0, named=True)
    found: dict[str, dict[str, Any]] = {}
    for place, name in enumerate(names):
        numbers, long, distinct = (int(row[f"{place}~{key}"]) for key in ("n", "long", "distinct"))
        if (
            numbers
            and long >= fixes.id_like_min_long_share * numbers
            and distinct >= fixes.id_like_min_distinct_share * numbers
        ):
            found[name] = {
                "reason": SKIP_ID_LIKE,
                "number_cells": numbers,
                "cells_with_long_digit_runs": long,
                "distinct_numbers": distinct,
                "min_digits": fixes.id_like_min_digits,
            }
    return found


Event = tuple[str, str, int, dict[str, Any]]


class StandardiseStep:
    name = STEP_NAME
    phase = Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        frame, events = self.fixed(ctx)
        fixes = load_safe_fixes(ctx.config)
        rows_in = frame.height  # `fixed` held the shape: rows in are rows out
        cells = 0
        for name, operation, rows, parameters in events:
            if rows:
                ctx.columns[name].fixes.append(operation)
                cells += rows
            ctx.lineage.emit(
                step=self.name,
                operation=operation,
                column=name,
                parameters=parameters,
                rows_affected=rows,
            )
        ctx.frame = frame
        columns_changed = len({name for name, _, rows, _ in events if rows})
        ctx.lineage.emit(
            step=self.name,
            operation=OP_SUMMARY,
            parameters={
                "columns_examined": frame.width,
                "columns_changed": columns_changed,
                "cells_changed": cells,
                "fixes_enabled": fixes.enabled,
                "rows_in": rows_in,
                "rows_out": frame.height,
                "fix_version": fixes.version,
            },
        )
        log_event(
            LogEvent.STANDARDISED,
            level=logging.INFO,
            columns_changed=columns_changed,
            cells_changed=cells,
        )
        return ctx

    def fixed(self, ctx: RunContext) -> tuple[pl.DataFrame, list[Event]]:
        """The fixed frame and one event per fix and column, in column order. Sets the
        date format, unparsed count and unit of the columns in `ctx.columns`, and emits
        nothing. Inspect's preview of the residual scan runs this on a copy of the
        columns (slice 3b-1)."""
        if ctx.frame is None:
            raise EngineError(ErrorCode.RAW_FILE_MISSING)
        before = ctx.frame
        fixes = load_safe_fixes(ctx.config)
        parsing = load_parsing_settings(ctx.config)
        refs = resolve_columns(
            before.columns,
            ctx.columns,
            load_dictionary(ctx.config),
            frozenset(ingest_report(ctx).overflow_columns),
        )
        frame = before
        events: list[Event] = []
        common = {"fix_version": fixes.version}

        if fixes.trim:
            exprs = {name: _trim(pl.col(name)) for name in frame.columns}
            counts = _changed(frame, exprs)
            touched = [name for name, n in counts.items() if n]
            invisible = (
                frame.select(
                    [
                        pl.col(name).str.contains(_INVISIBLE_AT_EDGE).fill_null(False).sum()
                        for name in touched
                    ]
                ).row(0)
                if touched
                else ()
            )
            frame = _apply(frame, exprs, counts)
            events += [
                (name, OP_TRIM, counts[name], {**common, "cells_with_invisible_ends": int(n)})
                for name, n in zip(touched, invisible, strict=True)
            ]

        if fixes.nulls:
            frame, made = self._nulls(frame, parsing, common)
            events += made
        if fixes.dates:
            frame, made = self._dates(ctx, frame, refs, parsing, common)
            events += made
        if fixes.numbers:
            frame, made = self._numbers(ctx, frame, refs, parsing, fixes, common)
            events += made
        if fixes.codes:
            frame, made = self._codes(ctx, frame, refs, common)
            events += made

        assert_same_shape(before, frame)
        order = {name: place for place, name in enumerate(frame.columns)}
        events.sort(key=lambda item: order[item[0]])  # stable: fix order kept per column
        return frame, events

    @staticmethod
    def _nulls(
        frame: pl.DataFrame, parsing: ParsingSettings, common: dict[str, str]
    ) -> tuple[pl.DataFrame, list[tuple[str, str, int, dict[str, Any]]]]:
        exprs = {
            name: pl.when(is_missing(pl.col(name), parsing)).then(None).otherwise(pl.col(name))
            for name in frame.columns
        }
        counts = _changed(frame, exprs)
        touched = [name for name, n in counts.items() if n]
        markers = (
            frame.select(
                [is_null_marker(pl.col(name), parsing).sum().alias(name) for name in touched]
            ).row(0, named=True)
            if touched
            else {}
        )
        events = [
            (
                name,
                OP_NULL,
                counts[name],
                {
                    **common,
                    "markers": list(parsing.null_markers),
                    "case_sensitive": False,
                    "marker_cells": int(markers[name]),
                    "blank_cells": counts[name] - int(markers[name]),
                },
            )
            for name in touched
        ]
        return _apply(frame, exprs, counts), events

    @staticmethod
    def _dates(
        ctx: RunContext,
        frame: pl.DataFrame,
        refs: list[ColumnRef],
        parsing: ParsingSettings,
        common: dict[str, str],
    ) -> tuple[pl.DataFrame, list[tuple[str, str, int, dict[str, Any]]]]:
        as_of = ctx.run_inputs.as_of_date
        if as_of is None:
            raise EngineError(ErrorCode.AS_OF_DATE_INVALID)
        formats = parsing.date_formats
        events: list[tuple[str, str, int, dict[str, Any]]] = []
        exprs: dict[str, pl.Expr] = {}
        notes: dict[str, dict[str, Any]] = {}
        in_iso: dict[str, int] = {}
        already = {fmt.label for fmt in formats if fmt.parse == ISO}
        for ref in refs:
            pii_class = ctx.columns[ref.name].pii_class
            if "date" not in ref.kinds or pii_class not in (None, QUASI_DOB):
                continue
            evidence = date_evidence(frame, ref.name, parsing, as_of)
            if not evidence.fits:
                continue
            # A format is rewritten when reading it needs no guess: a four-digit year, no
            # time, and for day and month as numbers the column's own proof of the order.
            usable = [
                place
                for place, fmt in enumerate(formats)
                if not fmt.two_digit_year
                and not fmt.has_time
                and (not fmt.numeric or evidence.order_proven)
            ]
            parsed = parse_date(
                pl.col(ref.name), parsing, as_of, order_proven=evidence.order_proven
            )
            rewrite = parsed.ok & parsed.format_index.is_in(usable).fill_null(False)
            exprs[ref.name] = (
                pl.when(rewrite).then(parsed.value.dt.strftime(ISO)).otherwise(pl.col(ref.name))
            )
            in_iso[ref.name] = sum(
                count for label, count in evidence.format_counts.items() if label in already
            )
            if evidence.day_proof and evidence.month_first:
                order = "conflict"
            else:
                order = "day_first" if evidence.day_proof else "unproven"
            notes[ref.name] = {
                **common,
                "target_format": ISO,
                "order": order,
                "order_basis": "column_evidence",
                "cells_proving_day_first": evidence.day_proof,
                "cells_proving_month_first": evidence.month_first,
                "cells_two_digit_year": evidence.two_digit_year,
                "source_formats": sorted(evidence.format_counts),
                "date_cells": evidence.fits,
            }
        counts = _changed(frame, exprs)
        out = _apply(frame, exprs, counts)
        # Cells of the column that are not in the target format after the fix: dates
        # that needed a guess, and cells that are no date at all. For columns.json.
        unparsed = (
            out.select(
                [
                    (pl.col(name).is_not_null() & ~pl.col(name).str.contains(ISO_CELL))
                    .sum()
                    .alias(name)
                    for name in notes
                ]
            ).row(0, named=True)
            if notes
            else {}
        )
        for name, parameters in notes.items():
            left = parameters["date_cells"] - counts[name] - in_iso[name]
            parameters["cells_left_untouched"] = max(0, left)
            parameters["cells_unparsed"] = int(unparsed[name])
            meta = ctx.columns[name]
            if counts[name]:
                meta.date_format, meta.cells_unparsed = ISO_LABEL, int(unparsed[name])
                events.append((name, OP_DATE, counts[name], parameters))
            elif left > 0:
                # Dates are there and none could be rewritten without a guess. Say so.
                meta.cells_unparsed = int(unparsed[name])
                events.append((name, OP_DATE_SKIPPED, 0, parameters))
        return out, events

    @staticmethod
    def _numbers(
        ctx: RunContext,
        frame: pl.DataFrame,
        refs: list[ColumnRef],
        parsing: ParsingSettings,
        fixes: SafeFixes,
        common: dict[str, str],
    ) -> tuple[pl.DataFrame, list[tuple[str, str, int, dict[str, Any]]]]:
        strip = _strip_pattern(parsing)
        marks = "(?i)" + "|".join(re.escape(mark) for mark in parsing.currency_prefixes)
        roles = {role.id: role for role in load_dictionary(ctx.config).roles}
        exprs: dict[str, pl.Expr] = {}
        for ref in refs:
            meta = ctx.columns[ref.name]
            # Never an ID: no PII class, no id type, and a role that expects a number
            # when there is a role (`resolve_columns` already took the others out).
            if meta.pii_class is not None or ref.inferred == "id":
                continue
            if not ref.kinds & set(NUMBER_KINDS):
                continue
            # The header hints at a role that is not a number, in any band, and no person
            # confirmed otherwise: an account number a spreadsheet wrote with commas
            # reads as an amount. Taking the commas out would be repairing an ID.
            hinted = roles.get(str((meta.role_suggestion or {}).get("role")))
            if (
                ref.role_basis != BASIS_CONFIRMED
                and hinted is not None
                and hinted.expected_type not in NUMBER_KINDS
            ):
                continue
            cell = pl.col(ref.name)
            exprs[ref.name] = (
                pl.when(amount_mask(cell, parsing))
                .then(trimmed(cell).str.replace_all(strip, ""))
                .otherwise(cell)
            )
        events: list[tuple[str, str, int, dict[str, Any]]] = []
        for name, parameters in _id_like(frame, list(exprs), parsing, fixes).items():
            # Nearly every number is a long run of digits, and nearly every one differs.
            del exprs[name]
            events.append((name, OP_NUMBER_SKIPPED, 0, {**common, **parameters}))
        counts = _changed(frame, exprs)
        touched = [name for name, n in counts.items() if n]
        with_mark: dict[str, object] = {}
        numbers: dict[str, object] = {}
        if touched:
            numbers = frame.select(
                [amount_mask(pl.col(name), parsing).sum().alias(name) for name in touched]
            ).row(0, named=True)
        if touched and parsing.currency_prefixes:
            with_mark = frame.select(
                [
                    (amount_mask(pl.col(name), parsing) & pl.col(name).str.contains(marks))
                    .fill_null(False)
                    .sum()
                    .alias(name)
                    for name in touched
                ]
            ).row(0, named=True)
        # Cells of a fixed column that still do not read as a number, after the fix.
        out = _apply(frame, exprs, counts)
        unparsed = (
            out.select(
                [
                    (pl.col(name).is_not_null() & ~amount_mask(pl.col(name), parsing))
                    .sum()
                    .alias(name)
                    for name in touched
                ]
            ).row(0, named=True)
            if touched
            else {}
        )
        for name in touched:
            ctx.columns[name].cells_unparsed = int(unparsed[name])
            marked = int(with_mark.get(name, 0) or 0)  # type: ignore[call-overload]
            total = int(numbers.get(name, 0) or 0)  # type: ignore[call-overload]
            # The unit is set only when enough of the column's numbers carry the mark.
            # A few marked cells say nothing about the rest.
            unit = (
                fixes.currency_unit
                if marked and marked >= fixes.unit_min_share * max(total, 1)
                else None
            )
            if unit is not None:
                ctx.columns[name].unit = unit
            events.append(
                (
                    name,
                    OP_NUMBER,
                    counts[name],
                    {
                        **common,
                        "grouping_patterns": len(parsing.grouping_patterns),
                        "currency_marks": list(parsing.currency_prefixes),
                        "cells_with_currency_mark": marked,
                        "number_cells": total,
                        "unit_min_share": fixes.unit_min_share,
                        "unit": unit,
                        "cells_unparsed": int(unparsed[name]),
                    },
                )
            )
        return out, events

    @staticmethod
    def _codes(
        ctx: RunContext, frame: pl.DataFrame, refs: list[ColumnRef], common: dict[str, str]
    ) -> tuple[pl.DataFrame, list[tuple[str, str, int, dict[str, Any]]]]:
        roles = {role.id: role for role in load_dictionary(ctx.config).roles}
        exprs: dict[str, pl.Expr] = {}
        for ref in refs:
            role = roles.get(ref.role or "")
            if (
                role is None
                or ref.role_basis != BASIS_CONFIRMED
                or role.expected_type != "code"
                or ctx.columns[ref.name].pii_class is not None
            ):
                continue
            exprs[ref.name] = pl.col(ref.name).str.replace_all(r"\s+", " ").str.to_uppercase()
        counts = _changed(frame, exprs)
        events = [
            (name, OP_CODE, n, {**common, "case": "upper", "inner_spaces": "single"})
            for name, n in counts.items()
            if n
        ]
        return _apply(frame, exprs, counts), events
