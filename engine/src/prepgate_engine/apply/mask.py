# SPDX-License-Identifier: Apache-2.0
"""The mask step of Apply.

It follows the plans the review step made: one action per column. Then it scans what it
made, and only then swaps the frame in. On any failure nothing is swapped and nothing
is written, so there is never a half-masked frame.

The workspace key is read from the secret store here, handed to one `Tokeniser`, and
gone when this step returns. It is never put on the context, in a log, an error, a
lineage event or a file. The pairs of value and token exist only inside this step.

The residual scan (the last thing before the swap). No column is exempt (D33):
- A masked column that still holds a PII pattern fails the run.
- In a column that was not masked, each cell that holds a pattern is redacted, cell by
  cell, and counted. At or above the configured share of hit cells the whole column is
  redacted and flagged for review. A person's keep with a reason is the only way a hit
  cell stays; it is still counted.
- A cell too long to scan counts as a hit: nothing can say it is clean.
- A token this step wrote inside a text is read on its own, and the text around it with a
  mark in its place (slice 6, fix round 1). The scan joins digits over separators, so the
  last digits of a token and a date after it read as one number, and the run stopped.
  Only a place this step wrote, holding what a token looks like, is read so. Text a person
  typed that looks like a token is raw text.

`pii_cleared` is not read here. A cleared column a person gave a class is masked.
"""

import logging
from dataclasses import dataclass, field

import polars as pl

from prepgate_engine.apply.review import mask_plans
from prepgate_engine.apply.shape import assert_same_shape, cells_changed
from prepgate_engine.checks.uniqueness import repeated_keys
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.report import cell_kinds, ingest_report
from prepgate_engine.ingest.xlsx_reader import KIND_NUMBER
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.pii.actions import (
    DROP,
    KEEP,
    PARTIAL,
    REDACT,
    REPLACE_FOUND,
    SOURCE_RESIDUAL,
    TOKEN,
    ColumnPlan,
    Masked,
    drop_column,
    partial_column,
    redact_column,
    replace_found_column,
    residual_redacts,
    token_column,
    whole_column_redacted,
)
from prepgate_engine.pii.config import Recognisers, load_recognisers
from prepgate_engine.pii.normalise import NORMALISERS
from prepgate_engine.pii.step import ColumnScan, costly_expr, scan_column
from prepgate_engine.pii.text_scanner import NativeScanner, TextScanner
from prepgate_engine.pii.tokens import MaskingSettings, Tokeniser, load_masking_settings
from prepgate_engine.settings import ParsingSettings, load_parsing_settings

STEP_NAME = "mask"
OPERATIONS = {
    TOKEN: "mask_token",
    PARTIAL: "mask_partial",
    REDACT: "mask_redact",
    DROP: "mask_drop",
    KEEP: "mask_keep",
    REPLACE_FOUND: "mask_text_replace",
}
OP_RESIDUAL = "mask_residual_scan"
OP_CELLS_REDACTED = "mask_cells_redacted"
MASKED_AS = {
    TOKEN: "token",
    PARTIAL: "partial",
    REDACT: "redacted",
    DROP: "dropped",
    KEEP: "none",
    REPLACE_FOUND: "text_replaced",
}
# Stands for a token while the text around it is scanned. No ID pattern and no joining rule
# runs through it: it is no letter, digit or separator, and longer than the three marks the
# account cue may have before its number. Shorter than any ID, so no cell outgrows the cap.
TOKEN_MARK = "||||"
TEXT_LIMIT = "names_and_addresses_in_text_not_detected"


def _hit_classes(scan: ColumnScan) -> dict[str, int]:
    """Kept hits by class: the cells holding a span of each class, and `unplaced` for
    cells hidden for their scan copy or too long to scan. Counts only (slice 4a, fix
    round 2: readiness exempts chance matches in a confirmed id column, nothing else)."""
    counts: dict[str, int] = {}
    for spans in scan.spans.values():
        for pii_class in {span.pii_class for span in spans}:
            counts[pii_class] = counts.get(pii_class, 0) + 1
    unplaced = len(scan.odd) + scan.too_long
    if unplaced:
        counts["unplaced"] = unplaced
    return dict(sorted(counts.items()))


def _mask_one(
    frame: pl.DataFrame,
    plan: ColumnPlan,
    maker: Tokeniser,
    scanner: TextScanner,
    recognisers: Recognisers,
    settings: MaskingSettings,
    parsing: ParsingSettings,
) -> Masked | None:
    """The new column for one plan. None for keep: the column is not touched."""
    name, class_id = plan.name, plan.pii_class or ""
    if plan.action == KEEP:
        return None
    if plan.action == DROP:
        return drop_column(frame, name)
    if plan.action == TOKEN and class_id in NORMALISERS:
        return token_column(frame, name, class_id, maker, recognisers, parsing)
    if plan.action == PARTIAL and class_id in NORMALISERS:
        return partial_column(frame, name, class_id, maker, recognisers, settings, parsing)
    if plan.action == REPLACE_FOUND:
        scan = _hide_cut_emails(
            frame.get_column(name), scan_column(frame, name, recognisers, scanner), scanner
        )
        costly = costly_expr(pl.col(name), recognisers)

        def replaced() -> Masked:
            return replace_found_column(
                frame, name, scan.spans, scan.odd, costly, maker, recognisers, settings
            )

        masked = replaced()
        # An ID can show only once the one beside it is masked: the first scan had joined
        # their digits. Such a cell is hidden whole. The scan below still reads it all.
        again = masked.series.to_frame(name)
        _, left = residual_hits(
            again, name, recognisers, scanner, Written(masked.written, settings)
        )
        late = [row for row in left.arg_true().to_list() if row in scan.spans]
        for row in late:
            del scan.spans[row]
            scan.odd.append(row)
        return replaced() if late else masked
    # Redact, and anything this function does not know: the strictest action there is.
    return redact_column(frame, name, settings, parsing)


def _hide_cut_emails(column: pl.Series, scan: ColumnScan, scanner: TextScanner) -> ColumnScan:
    """An email whose front another ID took (`91 98765 43210@hp.example`: the longer find
    wins) would leave its domain beside that ID's token. No span can be placed for it, so
    the cell joins those hidden whole."""
    for row in list(scan.spans):
        text = column[row]
        if "@" not in text:
            continue
        parts, at = [], 0
        for span in scan.spans[row]:
            parts += [text[at : span.start], " " if span.pii_class == "email" else "x"]
            at = span.end
        left = "".join([*parts, text[at:]])
        if "@" in left and any(span.pii_class == "email" for span in scanner.scan(left)):
            del scan.spans[row]
            scan.odd.append(row)
    return scan


@dataclass(frozen=True)
class Written:
    """Where the mask step wrote tokens in one column, by row (`Masked.written`)."""

    places: dict[int, list[tuple[int, int]]] = field(repr=False)
    settings: MaskingSettings

    def apart(self, column: pl.Series) -> tuple[pl.Series, pl.DataFrame]:
        """The column with a mark where each token stands, and the tokens with their rows.
        A place that does not hold the shape of a token stays in the text as it is."""
        shape = self.settings.token_shape
        rows, texts, homes, tokens = sorted(self.places), [], [], []
        for row in rows:
            text, parts, at = column[row], [], 0
            for start, end in self.places[row]:
                if text is None or shape.fullmatch(text, start, end) is None:
                    continue
                parts += [text[at:start], TOKEN_MARK]
                homes.append(row)
                tokens.append(text[start:end])
                at = end
            texts.append(None if text is None else "".join([*parts, text[at:]]))
        if rows:
            column = column.clone().scatter(rows, pl.Series(texts, dtype=pl.String))
        schema = {"row": pl.Int64, "token": pl.String}
        return column, pl.DataFrame({"row": homes, "token": tokens}, schema=schema)


def residual_hits(
    frame: pl.DataFrame,
    name: str,
    recognisers: Recognisers,
    scanner: TextScanner,
    written: Written | None = None,
) -> tuple[ColumnScan, pl.Series]:
    """The residual scan of one column (D33): the scan, and True for every row whose cell
    holds an ID or is too long to scan. The mask step and Inspect's preview of it
    (`residual_preview`) both ask this, so the review screen shows what Apply does.

    `written` holds the places of the tokens this step wrote. Each token is scanned on its
    own, and the text around it with a mark in its place."""
    tokens = pl.DataFrame()
    if written is not None and written.places:
        apart, tokens = written.apart(frame.get_column(name))
        frame = pl.DataFrame({name: apart})
    scan = scan_column(frame, name, recognisers, scanner)
    found = pl.Series([False] * frame.height, dtype=pl.Boolean)
    if scan.hit_rows:
        found = found.scatter(scan.hit_rows, True)
    if scan.too_long:
        # A cell too long to scan counts as a hit: nothing can say it is clean.
        found = found | frame.select(costly_expr(pl.col(name), recognisers)).to_series()
    if tokens.height:
        own = scan_column(tokens, "token", recognisers, scanner).hit_rows
        if own:
            found = found.scatter(tokens.get_column("row").gather(own).unique(), True)
    return scan, found


class MaskStep:
    name = STEP_NAME
    phase = Phase.APPLY

    def __init__(self, scanner: TextScanner | None = None) -> None:
        self._scanner = scanner

    def run(self, ctx: RunContext) -> RunContext:
        if ctx.frame is None:
            raise EngineError(ErrorCode.RAW_FILE_MISSING)
        before = ctx.frame
        plans = mask_plans(ctx)
        if [plan.name for plan in plans] != before.columns:
            raise EngineError(ErrorCode.SHAPE_CHANGED)
        recognisers = load_recognisers(ctx.config)
        settings = load_masking_settings(ctx.config)
        parsing = load_parsing_settings(ctx.config)
        scanner = self._scanner or NativeScanner(recognisers)
        if scanner.scan(settings.redact_marker) or scanner.scan(
            f"{settings.invalid_marker} {settings.ifsc_mask_char * 6}"
        ):
            # A marker that reads as an ID would make every masked cell a residual hit.
            raise EngineError(ErrorCode.CONFIG_VALUE_INVALID)
        maker = Tokeniser(
            ctx.secrets.get_workspace_key(ctx.workspace_id), ctx.workspace_id, settings
        )

        made: dict[str, Masked] = {}
        for plan in plans:
            masked = _mask_one(before, plan, maker, scanner, recognisers, settings, parsing)
            if masked is not None:
                made[plan.name] = masked
        maker.check_collisions()
        del maker
        frame = before.with_columns([item.series.alias(name) for name, item in made.items()])

        # The residual scan, on what would be written. No column is exempt (D33).
        hits: dict[str, int] = {}
        hit_masks: dict[str, pl.Series] = {}
        by_class: dict[str, dict[str, int]] = {}
        for plan in plans:
            places = made[plan.name].written if plan.name in made else {}
            written = Written(places, settings)
            scan, found = residual_hits(frame, plan.name, recognisers, scanner, written)
            hits[plan.name] = int(found.sum())
            if hits[plan.name]:
                hit_masks[plan.name] = found
                if plan.kept_with_reason:
                    by_class[plan.name] = _hit_classes(scan)
        dirty = [plan for plan in plans if plan.masks and hits[plan.name]]
        if dirty:
            raise EngineError(ErrorCode.RESIDUAL_PII_FOUND, columns=len(dirty))
        forced = 0
        cell_redacted: dict[str, int] = {}
        for plan in plans:
            if not residual_redacts(plan) or not hits[plan.name]:
                continue  # a keep with a reason: counted and reported below, not touched
            filled = frame.height - frame.get_column(plan.name).null_count()
            if whole_column_redacted(hits[plan.name], filled, settings):
                # So many cells hit that this is probably a PII column detection missed.
                masked = redact_column(frame, plan.name, settings, parsing)
                made[plan.name] = masked
                frame = frame.with_columns(masked.series.alias(plan.name))
                plan.action, plan.source, plan.reason = REDACT, SOURCE_RESIDUAL, None
                forced += 1
                continue
            series = frame.select(
                pl.when(hit_masks[plan.name])
                .then(pl.lit(settings.redact_marker))
                .otherwise(pl.col(plan.name))
                .alias(plan.name)
            ).to_series()
            frame = frame.with_columns(series)
            cell_redacted[plan.name] = hits[plan.name]
        # Of the cells redacted one by one, those in a row whose value repeats an earlier
        # row's, as UNQ-002 counts loan ids. Readiness counts a key both repeated and
        # redacted as one lost row (slice 4a, fix round 1, M3). A count, never a value.
        report = ingest_report(ctx)
        left_out = [row.source_row - report.data_start_row for row in report.total_rows]
        on_repeats = {
            name: int((repeated_keys(before, name, parsing, left_out) & hit_masks[name]).sum())
            for name in cell_redacted
        }
        assert_same_shape(before, frame)

        # A workbook cell stored as a number is read digit for digit, so a 12-digit
        # Aadhaar stored that way validates and gets a plain token. Counted per column so
        # the pack can say why. A CSV file stores text only.
        kinds = cell_kinds(ctx)
        stored: dict[str, int] = dict.fromkeys(before.columns, 0)
        if kinds is not None:
            counted = kinds.frame.select(
                [(pl.col(name) == KIND_NUMBER).sum().alias(name) for name in before.columns]
            ).row(0, named=True)
            stored = {name: int(count) for name, count in counted.items()}

        total = 0
        for plan in plans:
            meta = ctx.columns[plan.name]
            rows = cells_changed(before, frame, plan.name)
            stats = dict(made[plan.name].stats) if plan.name in made else {}
            if hits[plan.name]:
                stats["residual_pattern_cells"] = hits[plan.name]
                for pii_class, count in by_class.get(plan.name, {}).items():
                    stats[f"residual_cells_{pii_class}"] = count
            if plan.name in cell_redacted:
                stats["cells_redacted"] = cell_redacted[plan.name]
                stats["cells_redacted_on_repeated_values"] = on_repeats[plan.name]
            stats["cells_stored_as_number"] = stored[plan.name]
            parameters: dict[str, int | bool | str | None] = {
                "pii_class": plan.pii_class,
                "action_source": plan.source,
                **stats,
            }
            if plan.action == TOKEN:
                parameters["token_scheme"] = settings.scheme_label
                parameters["normaliser"] = NORMALISERS.get(plan.pii_class or "")
            elif plan.action == PARTIAL:
                parameters["keep_first"] = settings.ifsc_keep_first
                parameters["mask_char"] = settings.ifsc_mask_char
                parameters["token_scheme"] = settings.scheme_label
            elif plan.action == REDACT:
                parameters["marker"] = settings.redact_marker
            elif plan.action == REPLACE_FOUND:
                parameters["scanner"] = scanner.name
                parameters["limit"] = TEXT_LIMIT
                parameters["token_scheme"] = settings.scheme_label
            elif plan.action == KEEP and plan.reason is not None:
                parameters["keep_reason"] = plan.reason
            if plan.source == SOURCE_RESIDUAL:
                meta.masking_action, meta.action_source = REDACT, plan.source
                meta.keep_reason, meta.needs_review = None, True
            operation = OPERATIONS[plan.action]
            meta.masked_as = MASKED_AS[plan.action]
            if plan.name in cell_redacted:
                operation, meta.masked_as = OP_CELLS_REDACTED, "cells_redacted"
                parameters["marker"] = settings.redact_marker
            meta.mask_stats = {"cells_changed": rows, **stats}
            total += rows
            ctx.lineage.emit(
                step=self.name,
                operation=operation,
                column=plan.name,
                parameters=parameters,
                rows_affected=rows,
            )
        counts = {
            "columns_scanned": len(plans),
            "columns_masked": sum(plan.masks for plan in plans),
            "masked_columns_with_hits": 0,
            "unmasked_columns_with_hits": sum(
                1 for plan in plans if hits[plan.name] and plan.source != SOURCE_RESIDUAL
            ),
            "columns_forced_to_redact": forced,
            "hits_in_kept_columns": sum(hits[p.name] for p in plans if p.kept_with_reason),
            "cells_redacted_one_by_one": sum(cell_redacted.values()),
            "columns_with_cells_redacted": len(cell_redacted),
            "redact_column_share": settings.redact_column_share,
        }
        ctx.lineage.emit(
            step=self.name,
            operation=OP_RESIDUAL,
            parameters={**counts, "scanner": scanner.name},
        )
        # The one swap. Everything above worked on its own copy.
        ctx.frame = frame
        log_event(
            LogEvent.MASKED,
            level=logging.INFO,
            columns_masked=counts["columns_masked"],
            cells_changed=total,
            forced_to_redact=forced,
        )
        return ctx
