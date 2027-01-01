# SPDX-License-Identifier: Apache-2.0
"""The `detect_pii` step of Inspect. It runs after ingest and before the profile.

What it does, per column: reads the header for a hint, counts every cell against every
pattern (level A, Polars), decides one class or none, scans the candidate cells of
free-text and mixed columns for IDs inside the text (level B), suggests a masking
action, and decides whether the column is safe to show (`pii_cleared`).

It changes no cell. It changes column metadata, and every such change is one lineage
event with counts only. Spans found inside text are kept in the working notes of the
phase for the masking step. They are never written out.
"""

import logging
import re
from collections import Counter
from dataclasses import dataclass, field, replace

import polars as pl

from prepgate_engine.context import PROTECTED_HEADER, Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.report import cell_kinds, ingest_report
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.parsing import CELL, distinct_cells, rows_where
from prepgate_engine.pii.column_classifier import (
    COPY,
    IN_TEXT_HITS,
    NOT_PROBED,
    SHARE_DECIMALS,
    ColumnInput,
    Decision,
    candidate_expr,
    classify,
    collect_clearing_probes,
    collect_features,
)
from prepgate_engine.pii.config import RECOGNISERS_FILE, Recognisers, load_recognisers
from prepgate_engine.pii.headers import HeaderHint, header_hint, header_tokens
from prepgate_engine.pii.normalise import (
    compact_candidate_expr,
    compact_expr,
    compact_ids,
    id_key,
    scan_copy_expr,
)
from prepgate_engine.pii.text_scanner import NativeScanner, Span, TextScanner
from prepgate_engine.profile.facts import column_facts
from prepgate_engine.settings import (
    Dictionary,
    Role,
    invalid_config_value,
    load_dictionary,
    load_ingest_settings,
    load_parsing_settings,
)

STEP_NAME = "detect_pii"
PII_SPANS = "pii_spans"  # key in ctx.scratch. Use `text_spans(ctx)` to read
PII_LOOKALIKES = "pii_lookalikes"  # key in ctx.scratch. Use `lookalikes(ctx)` to read
OP_TAG = "pii_tag"
OP_QUASI = "pii_quasi"
OP_LOOKALIKE = "pii_lookalike"
OP_CLEARED = "pii_cleared"
OP_NOT_CLEARED = "pii_not_cleared"
OP_SUMMARY = "pii_summary"
_SCANNED_KINDS = ("free_text", "mixed")
_TYPED = ("integer", "decimal", "amount", "date", "boolean")
ACTION_REDACT = "redact"
# A role of these expected types is never a clearable role, whatever config lists.
_ROLE_TYPES_NEVER_CLEARED = ("id", "text", "free_text")

type ColumnSpans = dict[int, list[Span]]  # frame row (0-based) -> spans in that cell


@dataclass
class ColumnScan:
    """Level B for one column. `too_long` counts the cells that were not scanned span by
    span: longer than `text_scan.max_cell_chars`, or with too many `@`."""

    spans: ColumnSpans = field(default_factory=dict)
    too_long: int = 0
    # Frame rows where the scan copy of the cell holds an ID the cell as written does not
    # show the patterns: other digits, a dot between groups, digits glued to letters.
    # No span can be placed in such a cell. It is hidden whole.
    odd: list[int] = field(default_factory=list)

    @property
    def hit_rows(self) -> list[int]:
        return sorted({*self.spans, *self.odd})


def check_clearable_roles(recognisers: Recognisers, dictionary: Dictionary) -> None:
    """Refuse a config whose clearable roles are not all roles that may be cleared: a
    role the dictionary does not have, one that expects an id or text, a PII role, a
    protected attribute (fix round 1, B2 and S3)."""
    roles = {role.id: role for role in dictionary.roles}
    for role_id in recognisers.clearing.clearable_roles:
        role = roles.get(role_id)
        if (
            role is None
            or role.expected_type in _ROLE_TYPES_NEVER_CLEARED
            or role.pii_class is not None
            or role.protected
        ):
            raise invalid_config_value(RECOGNISERS_FILE)


def text_spans(ctx: RunContext) -> dict[str, ColumnSpans]:
    """Spans found inside free-text and mixed columns, by column name. Memory only."""
    found = ctx.scratch.get(PII_SPANS)
    return found if isinstance(found, dict) else {}


def lookalikes(ctx: RunContext) -> dict[str, str]:
    """Columns detection ruled a look-alike, with the class each resembles. Memory only."""
    found = ctx.scratch.get(PII_LOOKALIKES)
    return found if isinstance(found, dict) else {}


def _over_cap(text: pl.Expr, recognisers: Recognisers) -> pl.Expr:
    return (text.str.len_chars() > recognisers.max_cell_chars) | (
        text.str.count_matches("@", literal=True) > recognisers.max_at_signs
    )


def costly_expr(cell: pl.Expr, recognisers: Recognisers, copy: pl.Expr | None = None) -> pl.Expr:
    """True where a cell is not scanned span by span: too long, or too many `@`. Asked of
    the cell as written and of its scan copy (fix round 2, R1): NFKC can make a cell
    longer, and folds full-width and small `@` into `@`. A cell where either is over the
    cap is not clean. It counts as too long to scan and is redacted whole."""
    copy = scan_copy_expr(cell) if copy is None else copy
    return (_over_cap(cell, recognisers) | _over_cap(copy, recognisers)).fill_null(False)


def scan_column(
    frame: pl.DataFrame, name: str, recognisers: Recognisers, scanner: TextScanner
) -> ColumnScan:
    """Level B. Polars marks the candidate cells. Only those pass through the scanner.
    Each different cell is read once, and its answer goes to every row that holds it.

    A cell that would cost too much is not scanned span by span (fix round 1, S4). Polars
    counts those cells, and the caller suggests redacting the whole column.
    """
    cell, copied = pl.col(CELL), pl.col(COPY)
    # The copy is made once, here, and read by both queries below.
    cells = distinct_cells(frame, name).with_columns(scan_copy_expr(cell).alias(COPY)).collect()
    costly = costly_expr(cell, recognisers, copied)
    made = ColumnScan(too_long=int(cells.select(rows_where(costly)).item()))
    marked = (
        cells.lazy()
        .filter(~costly)
        .with_columns(compact_expr(copied).alias("compact"))
        .filter(
            candidate_expr(cell, recognisers, copied) | compact_candidate_expr(pl.col("compact"))
        )
        .collect()
    )
    texts, copies, compacts = (marked[key].to_list() for key in (CELL, COPY, "compact"))
    hits: dict[str, list[Span] | None] = {}  # a cell -> its spans, None for an odd spelling
    for text, copy, compact in zip(texts, copies, compacts, strict=True):
        found = scanner.scan(text)
        if _reads_more(text, found, copy, compact, scanner):
            hits[text] = None
        elif found:
            hits[text] = found
    if not hits:
        return made
    column = frame.get_column(name)
    rows = column.is_in(pl.Series(list(hits), dtype=pl.String).implode()).arg_true()
    for row, text in zip(rows.to_list(), column.gather(rows).to_list(), strict=True):
        spans = hits[text]
        if spans is None:
            made.odd.append(row)
        else:
            made.spans[row] = list(spans)  # its own list: no row shares one with another
    return made


def _reads_more(
    text: str, found: list[Span], copy: str, compact: str, scanner: TextScanner
) -> bool:
    """True when the copy or the compact form holds an ID the spans of the cell as
    written do not (fix round 2, R6). Compared by class and value, not by count: an
    email whose digits the copy reads as a mobile is not a second ID, and a mobile in
    another script beside an email is one. Positions differ between the three forms, so
    the value of each span is the key (`id_key`)."""
    held = Counter(id_key(span.pii_class, text[span.start : span.end]) for span in found)
    in_copy = (
        Counter(id_key(span.pii_class, copy[span.start : span.end]) for span in scanner.scan(copy))
        if copy != text
        else Counter()
    )
    wanted = in_copy | Counter(compact_ids(compact))  # the larger count of the two
    if any(count > held[key] for key, count in wanted.items()):
        return True
    return _long_run_not_covered(compact, held)


def _long_run_not_covered(compact: str, held: Counter[tuple[str, str]]) -> bool:
    """True when the compact form holds a run longer than any single ID that the cell's
    own spans do not account for. Two IDs in an odd grouping side by side join into one
    such run, which no ID rule reads (final security check of slice 3a-2). The digits of
    each span the cell as written holds are taken out of the run once; what is left must
    be shorter than the shortest ID run, or the cell counts as a hit."""
    for match in _LONG_RUN.finditer(compact):
        rest = match.group()
        for (pii_class, value), count in held.items():
            if pii_class in ("mobile", "aadhaar", "bank_account"):
                rest = rest.replace(value, "", count)
        if len(rest) >= _SHORTEST_ID_RUN:
            return True
    return False


# The longest bank account is 18 digits, so a run of 19 or more is never one ID.
_LONG_RUN = re.compile(r"[0-9]{19,}")
# A run left after the cell's own IDs are taken out is a hit from this length on.
_SHORTEST_ID_RUN = 9


def _span_stats(scan: ColumnScan, recognisers: Recognisers) -> dict[str, int | float]:
    spans = scan.spans
    stats: dict[str, int | float] = {
        "cells_with_spans": len(spans),
        "cells_too_long_to_scan": scan.too_long,
        "cells_odd_spelling": len(scan.odd),
    }
    for class_id in recognisers.scan_classes:
        stats[f"spans_{class_id}"] = sum(
            span.pii_class == class_id for found in spans.values() for span in found
        )
        stats[f"cells_with_{class_id}"] = sum(
            any(span.pii_class == class_id for span in found) for found in spans.values()
        )
    return stats


def _operation(decision: Decision) -> str:
    if decision.pii_class is None:
        if decision.cleared:
            return OP_CLEARED
        return OP_LOOKALIKE if decision.lookalike_of is not None else OP_NOT_CLEARED
    return OP_QUASI if decision.pii_class.startswith("quasi_") else OP_TAG


class DetectPiiStep:
    """Runs in Inspect, and again in Apply on the file as it was read again: Apply keeps
    nothing of Inspect in memory, and the mask step needs the classes of this very frame."""

    name = STEP_NAME

    def __init__(self, scanner: TextScanner | None = None, phase: Phase = Phase.INSPECT) -> None:
        self._scanner = scanner
        self.phase = phase

    def run(self, ctx: RunContext) -> RunContext:
        if ctx.frame is None:
            raise EngineError(ErrorCode.RAW_FILE_MISSING)
        as_of = ctx.run_inputs.as_of_date
        if as_of is None:
            raise EngineError(ErrorCode.AS_OF_DATE_INVALID)
        frame = ctx.frame
        recognisers = load_recognisers(ctx.config)
        dictionary = load_dictionary(ctx.config)
        check_clearable_roles(recognisers, dictionary)
        parsing = load_parsing_settings(ctx.config)
        placeholder = load_ingest_settings(ctx.config).placeholder_header
        scanner = self._scanner or NativeScanner(recognisers)
        report = ingest_report(ctx)
        renamed = report.renamed_positions
        facts = column_facts(ctx)
        features = collect_features(
            frame, parsing, recognisers, cell_kinds(ctx), facts.inferred, as_of
        )
        names = frame.columns
        roles = {role.id: role for role in dictionary.roles}

        hints: list[HeaderHint] = []
        informative: list[bool] = []
        for position, name in enumerate(names, start=1):
            shown = position not in renamed
            hints.append(
                header_hint(name, recognisers, dictionary) if shown else HeaderHint(None, ())
            )
            informative.append(shown and placeholder.fullmatch(name) is None)
        need = recognisers.rules["tag_without_header_hint"]
        ifsc_like = [
            item.non_null > 0 and item.valid["ifsc"] / item.non_null >= need for item in features
        ]
        reach = int(recognisers.rules["neighbour_ifsc_within_columns"])

        protected_words = set(recognisers.clearing.protected_header_words)
        reviewed = ctx.reviewed
        inputs: list[ColumnInput] = []
        for index, name in enumerate(names):
            suggestion = facts.roles[index].suggestion or {}
            role: Role | None = roles.get(str(suggestion.get("role")))
            band = suggestion.get("band")
            confirmed = False
            if reviewed is not None and name in reviewed.no_role:
                # A person said this column has no role. No role, no clearing.
                role = None
            elif reviewed is not None and name in reviewed.roles:
                role, confirmed = roles.get(reviewed.roles[name]), True
            nearby = any(ifsc_like[max(0, index - reach) : index + reach + 1])
            shown = index + 1 not in renamed
            inputs.append(
                ColumnInput(
                    features=features[index],
                    stats=facts.stats[index],
                    inferred=facts.inferred[index],
                    hint=hints[index],
                    header_informative=informative[index],
                    role=role,
                    role_band=band if isinstance(band, str) else None,
                    ifsc_nearby=nearby and not ifsc_like[index],
                    role_confirmed=confirmed and role is not None,
                    protected_word=shown
                    and bool(protected_words & set(header_tokens(name, dictionary))),
                )
            )
        decisions = [classify(column, recognisers) for column in inputs]
        # The columns nothing objects to are looked at once more, digits only, before
        # they are shown. A column that was not probed is never cleared.
        waiting = [i for i, decision in enumerate(decisions) if NOT_PROBED in decision.basis]
        probes = collect_clearing_probes(frame, parsing, recognisers, waiting, as_of)
        for index in waiting:
            decisions[index] = classify(replace(inputs[index], probe=probes[index]), recognisers)

        spans_by_column: dict[str, ColumnSpans] = {}
        for index, name in enumerate(names):
            decision = decisions[index]
            # A typed column (numbers, dates, flags) with a stray cell that looks like an
            # ID is not text to scan. It is left uncleared for a person to look at.
            unsure = (
                decision.pii_class is None
                and decision.lookalike_of is None
                and facts.inferred[index].type not in _TYPED
                and features[index].candidates > 0
            )
            if decision.pii_class == "free_text" or unsure:
                scan = scan_column(frame, name, recognisers, scanner)
                if decision.pii_class is None and (scan.spans or scan.too_long or scan.odd):
                    item = recognisers.of("mixed")
                    decision.pii_class, decision.basis = "mixed", [IN_TEXT_HITS]
                    decision.suggested_action = item.suggested_action
                    kept = [flag for flag in decision.flags if flag == PROTECTED_HEADER]
                    decision.flags = [*item.flags, *kept]
                    decision.cleared = False
                if decision.pii_class in _SCANNED_KINDS:
                    spans_by_column[name] = scan.spans
                    decision.stats.update(_span_stats(scan, recognisers))
                    if scan.too_long:
                        # Replacing found IDs in place would leave those cells as they
                        # are. The whole column is suggested for redaction.
                        decision.suggested_action = ACTION_REDACT
                        decision.needs_review = True

        ctx.scratch[PII_SPANS] = spans_by_column
        ctx.scratch[PII_LOOKALIKES] = {
            name: decision.lookalike_of
            for name, decision in zip(names, decisions, strict=True)
            if decision.lookalike_of is not None
        }
        operations: dict[str, int] = {}
        for name, decision in zip(names, decisions, strict=True):
            meta = ctx.columns[name]
            meta.pii_class = decision.pii_class
            meta.pii_basis = list(decision.basis)
            meta.needs_review = decision.needs_review
            meta.pii_cleared = decision.cleared
            meta.suggested_action = decision.suggested_action
            meta.pii_flags = list(decision.flags)
            meta.pii_stats = dict(sorted(decision.stats.items()))
            operation = _operation(decision)
            operations[operation] = operations.get(operation, 0) + 1
            parameters: dict[str, int | float | bool | str | list[str] | None] = {
                "pii_class": decision.pii_class,
                "basis": list(decision.basis),
                "cleared": decision.cleared,
                "needs_review": decision.needs_review,
                "suggested_action": decision.suggested_action,
                "flags": list(decision.flags),
                "resembles": decision.lookalike_of,
                "recognisers_version": recognisers.version,
            }
            parameters.update(
                {
                    key: round(value, SHARE_DECIMALS) if isinstance(value, float) else value
                    for key, value in decision.stats.items()
                }
            )
            ctx.lineage.emit(
                step=self.name, operation=operation, column=name, parameters=parameters
            )
        ctx.lineage.emit(
            step=self.name,
            operation=OP_SUMMARY,
            parameters={
                "columns_scanned": len(names),
                "columns_tagged": operations.get(OP_TAG, 0),
                "columns_quasi": operations.get(OP_QUASI, 0),
                "columns_lookalike": operations.get(OP_LOOKALIKE, 0),
                "columns_cleared": operations.get(OP_CLEARED, 0),
                "columns_not_cleared": operations.get(OP_NOT_CLEARED, 0),
                "columns_needing_review": sum(decision.needs_review for decision in decisions),
                "columns_text_scanned": len(spans_by_column),
                "headers_hidden": len(report.unsafe_headers),
                "headers_hidden_pii_pattern": len(report.pii_headers),
                "scanner": scanner.name,
                "recognisers_version": recognisers.version,
            },
        )
        log_event(
            LogEvent.PII_DETECTED,
            level=logging.INFO,
            columns=len(names),
            tagged=operations.get(OP_TAG, 0),
            quasi=operations.get(OP_QUASI, 0),
            cleared=operations.get(OP_CLEARED, 0),
        )
        return ctx
