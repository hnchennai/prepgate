# SPDX-License-Identifier: Apache-2.0
"""Masking actions: what each one writes, and which action a column gets.

Two parts.

The plan. `build_plans` turns what detection found and what a person chose in the
reviewed file into one action per column. It fails closed:
- A PII column with no action, an action the engine does not know, or an action not
  offered for its class is masked with its class default. It is never left as it is.
- A person can make a column a PII class. Nobody can take a class away in the file.
- `pii_cleared` is not read here at all. It decides what the profile may show. It is
  not proof that a column is safe, and no column is skipped because it is cleared.
- Keep on a PII, quasi-identifier or free-text column needs a typed reason. The default
  for a quasi-identifier (flag only, spec decision D21) is not a person's keep.

The actions. Each takes the frame and one column and returns the new column and counts.
Polars does the work on whole columns. Distinct values are hashed once and joined back.
Python touches single cells only where a text scanner found a span in them.
Masking is one way: nothing here, or anywhere, turns a masked cell back.
"""

import re
import unicodedata
from dataclasses import dataclass, field

import polars as pl

from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.parsing import is_missing
from prepgate_engine.pii.config import Recognisers
from prepgate_engine.pii.normalise import (
    NORMALISERS,
    generic_expr,
    normalise_expr,
    scan_copy,
    valid_expr,
)
from prepgate_engine.pii.text_scanner import Span, TextScanner
from prepgate_engine.pii.tokens import MaskingSettings, Tokeniser
from prepgate_engine.roles.reviewed import ColumnChoice, ReviewedColumns
from prepgate_engine.settings import ParsingSettings
from prepgate_engine.wording import holds_banned_word

TOKEN = "token"
PARTIAL = "partial"
REDACT = "redact"
DROP = "drop"
KEEP = "keep"
REPLACE_FOUND = "replace_found"
ACTIONS = (TOKEN, PARTIAL, REDACT, DROP, KEEP, REPLACE_FOUND)

SOURCE_DEFAULT = "default"
SOURCE_USER = "user"
SOURCE_FALLBACK = "fallback_default"
SOURCE_RESIDUAL = "residual_scan"
SOURCE_NOT_PII = "not_pii"
SOURCE_UNSURE = "default_unsure"

CLASS_DETECTED = "detected"
CLASS_CONFIRMED = "confirmed"

# The eight classes a person may give a column, and the only ones with a token.
MASKING_CLASSES = tuple(NORMALISERS)
TEXT_CLASSES = ("free_text", "mixed")
PARTIAL_CLASSES = ("ifsc",)
# Actions that change cells. A column with one of these is a masked column.
MASKING_ACTIONS = (TOKEN, PARTIAL, REDACT, DROP, REPLACE_FOUND)


@dataclass
class ColumnPlan:
    """What the mask step will do with one column. `reason` is text a person typed."""

    index: int  # 0-based place in the frame
    name: str = field(repr=False)
    pii_class: str | None
    class_source: str | None
    action: str
    source: str
    reason: str | None = field(default=None, repr=False)
    # The engine could not say what the column holds (fix round 1, S2).
    unsure: bool = False

    @property
    def masks(self) -> bool:
        return self.action in MASKING_ACTIONS

    @property
    def kept_with_reason(self) -> bool:
        """A person chose keep and typed a reason that passed the checks."""
        return self.action == KEEP and self.source == SOURCE_USER and self.reason is not None

    @property
    def needs_reason(self) -> bool:
        """A person chose keep for a column that has a class, or that the engine could
        not classify."""
        named = self.pii_class is not None or self.unsure
        return self.action == KEEP and self.source == SOURCE_USER and named


def offered(pii_class: str | None) -> tuple[str, ...]:
    """The actions a person may choose for a column of this class."""
    if pii_class in MASKING_CLASSES:
        partial = (PARTIAL,) if pii_class in PARTIAL_CLASSES else ()
        return (TOKEN, *partial, REDACT, DROP, KEEP)
    if pii_class in TEXT_CLASSES:
        return (REPLACE_FOUND, REDACT, DROP, KEEP)
    return (REDACT, DROP, KEEP)


def _masks_by_default(pii_class: str | None) -> bool:
    return pii_class in MASKING_CLASSES or pii_class in TEXT_CLASSES


def resolve_action(
    pii_class: str | None, default: str | None, chosen: str | None
) -> tuple[str, str]:
    """(action, source) for one column. `default` is the class default from detection."""
    if not _masks_by_default(pii_class):
        # A quasi-identifier is flagged and kept (D21). A column with no class is kept.
        default = KEEP
    elif default not in offered(pii_class) or default == KEEP:
        # Detection gave no usable default for a class that must be masked.
        default = REDACT
    if chosen is None:
        return default, (SOURCE_DEFAULT if pii_class is not None else SOURCE_NOT_PII)
    if chosen in offered(pii_class):
        return chosen, SOURCE_USER
    # Unknown, or not offered for this class. A class that is masked by default gets its
    # default. For the rest the default would leave the cells, so they are redacted.
    return (default if _masks_by_default(pii_class) else REDACT), SOURCE_FALLBACK


UNSURE_BASES = ("unclassified_text", "name_like_shape")
HEADER_HINT = "header_hint"
# Inferred types whose cells the residual scan can judge one by one.
TYPED_KINDS = frozenset({"integer", "decimal", "amount", "date", "boolean", "id"})
ACCOUNT_LIKE = "account_like_digits"
ROLE_EXPECTS_ID = "role_expects_id"
LOOKALIKE = "lookalike_"


def _unknown_account_like(why: list[str]) -> bool:
    """Digits shaped like bank accounts in a column whose role is not a known id and
    that detection did not rule a look-alike: `ref_2` of the reproduction. A loan number
    or a customer id holds account-like digits too, and is a core field: it stays with
    the residual scan (D33), cell by cell."""
    return (
        ACCOUNT_LIKE in why
        and ROLE_EXPECTS_ID not in why
        and not any(code.startswith(LOOKALIKE) for code in why)
    )


def unsure_defaults(
    names: list[str],
    classes: dict[str, str | None],
    basis: dict[str, list[str]],
    needs_review: dict[str, bool],
    settings: MaskingSettings,
    types: dict[str, str | None] | None = None,
) -> dict[str, str]:
    """Columns the engine is unsure about, with their default action (D34, D35): a mixed
    column, text it could not classify, name-like text with no role, and any column of
    text with no class that detection flagged for review, whatever its header (fix round
    2, R4), and a column of digits shaped like bank accounts whose role is not a known
    id (`_unknown_account_like`). Any other
    column of numbers, ids or dates flagged for review (an amount with a stray mobile, a
    loan number that passes the Aadhaar checksum by chance) is left to the residual scan,
    which hides its hit cells one by one (D33): redacting it whole for a few stray hits
    would empty the core fields."""
    types = types or {}
    found: dict[str, str] = {}
    for name in names:
        why = basis.get(name) or []
        texty = types.get(name) not in TYPED_KINDS
        if classes.get(name) == "mixed":
            found[name] = settings.mixed_action
        elif classes.get(name) is None and (
            any(code in why for code in UNSURE_BASES)
            or (bool(needs_review.get(name)) and (texty or HEADER_HINT in why))
            or (bool(needs_review.get(name)) and _unknown_account_like(why))
        ):
            found[name] = settings.unclassified_text_action
    return found


def build_plans(
    names: list[str],
    classes: dict[str, str | None],
    suggested: dict[str, str | None],
    reviewed: ReviewedColumns | None,
    recognisers: Recognisers,
    unsure: dict[str, str] | None = None,
) -> list[ColumnPlan]:
    """One plan per column, in frame order. `classes` and `suggested` are detection's.
    `unsure` comes from `unsure_defaults`."""
    unsure = unsure or {}
    plans: list[ColumnPlan] = []
    for index, name in enumerate(names):
        choice = reviewed.choices.get(name, ColumnChoice()) if reviewed else ColumnChoice()
        pii_class = classes.get(name)
        source = CLASS_DETECTED if pii_class is not None else None
        default = suggested.get(name)
        if choice.pii_class in MASKING_CLASSES and choice.pii_class != pii_class:
            # A person says what the column holds. It is masked as that class, also when
            # detection found nothing and cleared it.
            pii_class, source = choice.pii_class, CLASS_CONFIRMED
            default = recognisers.of(pii_class).suggested_action
        doubt = name in unsure and source != CLASS_CONFIRMED
        if doubt and pii_class is not None:
            default = unsure[name]
        action, action_source = resolve_action(pii_class, default, choice.action)
        if doubt and unsure[name] == REDACT and action_source != SOURCE_USER:
            # Nobody chose: the export hides what the engine could not classify.
            action = REDACT
            if choice.action is None:
                action_source = SOURCE_UNSURE
        reason = choice.reason if action == KEEP and action_source == SOURCE_USER else None
        plans.append(
            ColumnPlan(
                index=index,
                name=name,
                pii_class=pii_class,
                class_source=source,
                action=action,
                source=action_source,
                reason=reason.strip() if isinstance(reason, str) and reason.strip() else None,
                unsure=doubt,
            )
        )
    return plans


def _reason_fits(reason: str | None, limit: int) -> bool:
    return (
        reason is not None
        and 0 < len(reason) <= limit
        # Cf (fix round 2 of slice 5a, R1): a soft hyphen or a zero-width space inside a
        # word hides it from the word check, and the pack prints the reason as typed.
        and not any(unicodedata.category(char) in ("Cc", "Cs", "Cf", "Zl", "Zp") for char in reason)
    )


_COMPACT_ID = re.compile(r"[0-9]{10,}|[A-Za-z]{3}[ABCFGHJLPTabcfghjlpt][A-Za-z][0-9]{4}[A-Za-z]")
_SEPARATORS = re.compile(r"[\s.\-_/:,()+]")


def reason_holds_id(reason: str, scanner: TextScanner) -> bool:
    """True when the scanner reads an ID in the reason, in its scan copy, or when the
    reason with every space and separator taken out holds ten digits in a row or the
    shape of a PAN. Strict on purpose: the reason goes to lineage and the pack."""
    copy = scan_copy(reason)
    return bool(
        scanner.too_costly(reason)
        or scanner.too_costly(copy)  # a copy the scanner would not start on is not clean
        or scanner.scan(reason)
        or scanner.scan(copy)
        or _COMPACT_ID.search(_SEPARATORS.sub("", copy))
    )


def check_keep_reasons(
    plans: list[ColumnPlan],
    reviewed: ReviewedColumns | None,
    settings: MaskingSettings,
    scanner: TextScanner,
) -> None:
    """Refuse the whole Apply when a keep has no usable reason (spec AC 9, scenario 6).

    The reason goes to lineage and to `columns.json`, so it is held to their rules: a
    length cap, no control character, and nothing the PII text scanner reads as an ID.
    Every typed reason is checked, also one the column did not need.
    """
    limit = settings.reason_max_chars
    missing = [plan.index for plan in plans if plan.needs_reason and plan.reason is None]
    if missing:
        first = missing[0] + 1  # the column's place in the file, counted from 1
        raise EngineError(ErrorCode.KEEP_NEEDS_REASON, columns=len(missing), column_index=first)
    typed: dict[int, str] = {
        plan.index + 1: plan.reason for plan in plans if plan.reason is not None
    }
    if reviewed is not None:
        # A reason typed beside another action is not used and not written anywhere. It
        # is checked all the same: the reviewed file is one a person keeps and sends on.
        for plan in plans:
            given = reviewed.choices.get(plan.name, ColumnChoice()).reason
            if given is not None and given.strip():
                typed[plan.index + 1] = given.strip()
    for place, reason in sorted(typed.items()):
        if not _reason_fits(reason, limit):
            raise EngineError(ErrorCode.KEEP_REASON_INVALID, column_index=place, limit=limit)
        if reason_holds_id(reason, scanner):
            raise EngineError(ErrorCode.KEEP_REASON_HAS_PII, column_index=place)
        if holds_banned_word(reason):
            # The pack prints the reason as typed (fix round 1 of slice 5a, S7).
            raise EngineError(ErrorCode.KEEP_REASON_WORDING, column_index=place)


# --- the actions ---


@dataclass
class Masked:
    """The new column and the counts behind its lineage event. Never a value."""

    series: pl.Series = field(repr=False)
    stats: dict[str, int] = field(default_factory=dict)


def _column(frame: pl.DataFrame, name: str, expr: pl.Expr) -> pl.Series:
    return frame.select(expr.cast(pl.String, strict=False).alias(name)).to_series()


def redact_column(
    frame: pl.DataFrame, name: str, settings: MaskingSettings, parsing: ParsingSettings
) -> Masked:
    """Every cell with a value becomes the one fixed marker. It gives away no length."""
    cell = pl.col(name)
    missing = is_missing(cell, parsing)
    series = _column(
        frame, name, pl.when(missing).then(cell).otherwise(pl.lit(settings.redact_marker))
    )
    return Masked(series, {"nulls_unchanged": int(frame.select(missing.sum()).item())})


def drop_column(frame: pl.DataFrame, name: str) -> Masked:
    """The header stays and every cell becomes empty (spec decision D18)."""
    return Masked(pl.Series(name, [None], dtype=pl.String).new_from_index(0, frame.height))


def _token_frame(
    work: pl.DataFrame, class_id: str, maker: Tokeniser
) -> tuple[pl.DataFrame, dict[str, int]]:
    """`work` has `missing`, `valid` and `value`. Returns it with a `token` column: each
    distinct value hashed once, joined back in row order."""
    live = work.filter(~pl.col("missing"))
    tables: list[pl.DataFrame] = []
    for flag in (True, False):
        distinct = live.filter(pl.col("valid") == flag).get_column("value").unique().sort()
        tables.append(
            pl.DataFrame(
                {
                    "value": distinct,
                    "valid": pl.Series([flag] * distinct.len(), dtype=pl.Boolean),
                    "token": maker.tokens(class_id, distinct, valid=flag),
                }
            )
        )
    table = pl.concat(tables)
    joined = work.join(table, on=["value", "valid"], how="left", maintain_order="left")
    unmatched = int(joined.select((~pl.col("missing") & pl.col("token").is_null()).sum()).item())
    if joined.height != work.height or unmatched:
        # A cell with a value and no token would be written as it is. Stop instead.
        raise EngineError(ErrorCode.SHAPE_CHANGED)
    stats = {
        "cells_valid": int(live.get_column("valid").sum()),
        "cells_not_validated": live.height - int(live.get_column("valid").sum()),
        "distinct_tokens": table.height,
        "nulls_unchanged": work.height - live.height,
    }
    return joined, stats


def _work(
    frame: pl.DataFrame,
    name: str,
    class_id: str,
    recognisers: Recognisers,
    parsing: ParsingSettings,
) -> pl.DataFrame:
    cell = pl.col(name)
    valid = valid_expr(class_id, cell, recognisers)
    return frame.select(
        cell.alias("cell"),
        is_missing(cell, parsing).alias("missing"),
        valid.alias("valid"),
        pl.when(valid)
        .then(normalise_expr(class_id, cell))
        .otherwise(generic_expr(cell))
        .alias("value"),
    )


def token_column(
    frame: pl.DataFrame,
    name: str,
    class_id: str,
    maker: Tokeniser,
    recognisers: Recognisers,
    parsing: ParsingSettings,
) -> Masked:
    """Every cell with a value becomes a token. A cell that does not validate gets a
    token marked INVALID (D17). A missing cell stays as it is."""
    joined, stats = _token_frame(
        _work(frame, name, class_id, recognisers, parsing), class_id, maker
    )
    expr = pl.when(pl.col("missing")).then(pl.col("cell")).otherwise(pl.col("token"))
    return Masked(_column(joined, name, expr), stats)


def partial_column(
    frame: pl.DataFrame,
    name: str,
    class_id: str,
    maker: Tokeniser,
    recognisers: Recognisers,
    settings: MaskingSettings,
    parsing: ParsingSettings,
) -> Masked:
    """IFSC: the bank code and the zero stay, the branch is masked. A cell that does not
    validate shows nothing of itself: it gets the INVALID token."""
    joined, stats = _token_frame(
        _work(frame, name, class_id, recognisers, parsing), class_id, maker
    )
    keep = settings.ifsc_keep_first
    shown = pl.concat_str(
        [
            pl.col("value").str.slice(0, keep),
            pl.lit(settings.ifsc_mask_char * max(0, 11 - keep)),
        ]
    )
    expr = (
        pl.when(pl.col("missing"))
        .then(pl.col("cell"))
        .when(pl.col("valid"))
        .then(shown)
        .otherwise(pl.col("token"))
    )
    stats.pop("distinct_tokens")
    return Masked(_column(joined, name, expr), stats)


def _render_spans(
    class_id: str,
    pieces: list[str],
    maker: Tokeniser,
    settings: MaskingSettings,
) -> dict[str, str]:
    """What each found piece of text becomes. The pieces pass through the same Polars
    normaliser as a column of that class, so a number in a remark gets the token it has
    in its own column. The returned pairs live until the caller has rebuilt its cells."""
    found = pl.DataFrame({"piece": pl.Series(pieces, dtype=pl.String).unique().sort()})
    found = found.with_columns(normalise_expr(class_id, pl.col("piece")).alias("value"))
    if class_id in PARTIAL_CLASSES:
        keep = settings.ifsc_keep_first
        shown = pl.concat_str(
            [
                pl.col("value").str.slice(0, keep),
                pl.lit(settings.ifsc_mask_char * max(0, 11 - keep)),
            ]
        )
        found = found.with_columns(shown.alias("token"))
    else:
        distinct = found.get_column("value").unique().sort()
        table = pl.DataFrame({"value": distinct, "token": maker.tokens(class_id, distinct)})
        found = found.join(table, on="value", how="left", maintain_order="left")
    return dict(zip(found["piece"].to_list(), found["token"].to_list(), strict=True))


def replace_found_column(
    frame: pl.DataFrame,
    name: str,
    spans: dict[int, list[Span]],
    odd: list[int],
    costly: pl.Expr,
    maker: Tokeniser,
    recognisers: Recognisers,
    settings: MaskingSettings,
) -> Masked:
    """Free text (D15): each found ID is replaced in place, the rest of the text stays
    byte for byte. `spans` come from a scan of this very column. A cell too long to scan
    is redacted whole. Only the cells with a span pass through Python."""
    column = frame.get_column(name)
    rows = sorted(spans)
    texts = column.gather(rows).to_list() if rows else []
    pieces: dict[str, list[str]] = {}
    for row, text in zip(rows, texts, strict=True):
        for span in spans[row]:
            pieces.setdefault(span.pii_class, []).append(text[span.start : span.end])
    rendered = {
        class_id: _render_spans(class_id, found, maker, settings)
        for class_id, found in sorted(pieces.items())
    }
    rebuilt: list[str] = []
    for row, text in zip(rows, texts, strict=True):
        parts: list[str] = []
        at = 0
        for span in spans[row]:
            token = rendered[span.pii_class].get(text[span.start : span.end])
            # No token for a found span: write the marker, never the text.
            parts.extend((text[at : span.start], token or settings.redact_marker))
            at = span.end
        parts.append(text[at:])
        rebuilt.append("".join(parts))
    series = column.clone()
    if rows:
        series = series.scatter(rows, pl.Series(rebuilt, dtype=pl.String))
    if odd:
        # An ID in a spelling no span can be placed in: the cell is hidden whole.
        series = series.scatter(odd, pl.Series([settings.redact_marker] * len(odd)))
    out = frame.with_columns(series.alias(name)).select(
        pl.when(costly).then(pl.lit(settings.redact_marker)).otherwise(pl.col(name)).alias(name)
    )
    stats = {
        "cells_with_spans": len(rows),
        "cells_redacted_odd_spelling": len(odd),
        "cells_redacted_too_long": int(frame.select(costly.sum()).item()),
    }
    for class_id in recognisers.scan_classes:
        stats[f"spans_{class_id}"] = len(pieces.get(class_id, []))
    del rendered, pieces, texts, rebuilt
    return Masked(out.to_series(), stats)


__all__ = [
    "ACTIONS",
    "CLASS_CONFIRMED",
    "DROP",
    "KEEP",
    "MASKING_CLASSES",
    "PARTIAL",
    "REDACT",
    "REPLACE_FOUND",
    "SOURCE_DEFAULT",
    "SOURCE_FALLBACK",
    "SOURCE_NOT_PII",
    "SOURCE_RESIDUAL",
    "SOURCE_USER",
    "TOKEN",
    "ColumnPlan",
    "Masked",
    "build_plans",
    "check_keep_reasons",
    "drop_column",
    "offered",
    "partial_column",
    "redact_column",
    "replace_found_column",
    "resolve_action",
    "token_column",
]
