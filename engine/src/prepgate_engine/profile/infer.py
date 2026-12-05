# SPDX-License-Identifier: Apache-2.0
"""Type inference on text columns. Counts are read back, values never are.

The frame is not changed. Every test is an anchored pattern or a lenient parse over the
trimmed, non-missing cells. A column's type is the first type, in a fixed order, that
at least `type_share_min` of its cells fit.
"""

from dataclasses import dataclass
from datetime import date

import polars as pl

from prepgate_engine.parsing import (
    DateEvidence,
    amount_mask,
    any_date_gate,
    boolean_mask,
    date_evidence_exprs,
    integer_mask,
    is_missing,
    is_null_marker,
    plain_number_mask,
    read_date_evidence,
    trimmed,
)
from prepgate_engine.settings import ParsingSettings

# Letters and digits, with a hyphen, slash or underscore between the parts. No spaces.
TOKEN_ID_PATTERN = r"^[A-Za-z0-9]+(?:[/_-][A-Za-z0-9]+)*$"
# Digits written with spaces, hyphens, brackets or a plus: a phone number, a spaced id.
DIGIT_ID_PATTERN = r"^\(?\+?\d[\d ()+-]*\d$"
_FORMATTING = r"[ ()+-]"
SHARE_DECIMALS = 6
_BATCH_COLUMNS = 8
_COUNTS = (
    "rows",
    "missing",
    "null_marker",
    "distinct",
    "distinct_lower",
    "boolean_spellings",
    "len_min",
    "len_max",
    "len_mean",
    "len_modal",
    "boolean",
    "integer",
    "plain",
    "amount",
    "typed",
    "date_gate",
    "token_id",
    "digit_id",
    "formatted",
    "leading_zero",
    "digits_modal",
    "digits_modal_hits",
    "code",
    "space",
)


@dataclass(frozen=True)
class ColumnStats:
    """Counts for one column. Nothing in here is a cell value."""

    rows: int
    missing: int
    null_marker: int
    distinct: int
    distinct_lower: int
    boolean_spellings: int  # distinct values among the cells that read as true or false
    len_min: int | None
    len_max: int | None
    len_mean: float
    len_modal: int
    boolean: int
    integer: int
    plain: int
    amount: int
    typed: int
    date_gate: int
    token_id: int
    digit_id: int
    formatted: int
    leading_zero: int
    digits_modal: int
    digits_modal_hits: int
    code: int
    space: int
    dates: DateEvidence | None = None

    @property
    def non_missing(self) -> int:
        return self.rows - self.missing


@dataclass(frozen=True)
class Inferred:
    type: str
    parse_share: float | None
    type_shares: dict[str, float]
    free_text_like: bool


def values_expr(name: str, settings: ParsingSettings) -> pl.Expr:
    """The trimmed cell where it is not missing, else null."""
    column = pl.col(name)
    return pl.when(~is_missing(column, settings)).then(trimmed(column))


def _helper_exprs(index: int, name: str, settings: ParsingSettings) -> list[pl.Expr]:
    """Per-cell working columns for one column, named `<index>~<what>`.

    Each is computed once and read by several counts. Without this step the same
    pattern would run over the column once per count that needs it.
    """
    column = pl.col(name)
    values = values_expr(name, settings)
    digit_id = values.str.contains(DIGIT_ID_PATTERN).fill_null(False)
    made = {
        "values": values,
        "length": values.str.len_chars(),
        "digit_id": digit_id,
        "digits": pl.when(digit_id).then(values.str.replace_all(r"\D", "").str.len_chars()),
        "boolean": boolean_mask(column, settings) & values.is_not_null(),
        "amount": amount_mask(column, settings) & values.is_not_null(),
        "date_gate": any_date_gate(column, settings) & values.is_not_null(),
    }
    return [expr.alias(f"{index}~{key}") for key, expr in made.items()]


def stats_exprs(index: int, name: str, settings: ParsingSettings) -> list[pl.Expr]:
    """Stage one: every count for one column, as aggregates named `<index>|<count>`.

    Reads the working columns that `_helper_exprs` made for the same index.
    """
    column = pl.col(name)

    def helper(key: str) -> pl.Expr:
        return pl.col(f"{index}~{key}")

    values, length, digit_id, digits = (
        helper("values"),
        helper("length"),
        helper("digit_id"),
        helper("digits"),
    )
    present = values.is_not_null()
    modal_length = length.drop_nulls().mode().min()
    modal_digits = digits.drop_nulls().mode().min()
    token_id = (values.str.contains(TOKEN_ID_PATTERN) & values.str.contains(r"\d")).fill_null(False)
    code = values.str.contains(rf"^\S{{1,{settings.code_max_chars}}}$").fill_null(False)
    made = {
        "rows": pl.len(),
        "missing": values.is_null().sum(),
        "null_marker": is_null_marker(column, settings).sum(),
        "distinct": values.drop_nulls().n_unique(),
        "distinct_lower": values.str.to_lowercase().drop_nulls().n_unique(),
        "boolean_spellings": values.str.to_lowercase().filter(helper("boolean")).n_unique(),
        "len_min": length.min(),
        "len_max": length.max(),
        "len_mean": length.mean(),
        "len_modal": (length == modal_length).sum(),
        "boolean": helper("boolean").sum(),
        "integer": (integer_mask(column) & present).sum(),
        "plain": (plain_number_mask(column) & present).sum(),
        "amount": helper("amount").sum(),
        "typed": (helper("boolean") | helper("amount") | helper("date_gate")).sum(),
        "date_gate": helper("date_gate").sum(),
        "token_id": (token_id | digit_id).sum(),
        "digit_id": digit_id.sum(),
        "formatted": (digit_id & values.str.contains(_FORMATTING).fill_null(False)).sum(),
        "leading_zero": values.str.contains(r"^0\d+$").fill_null(False).sum(),
        "digits_modal": modal_digits,
        "digits_modal_hits": (digits == modal_digits).sum(),
        "code": code.sum(),
        "space": values.str.contains(" ").fill_null(False).sum(),
    }
    return [made[key].alias(f"{index}|{key}") for key in _COUNTS]


def read_stats(row: dict[str, object], index: int) -> ColumnStats:
    def number(key: str) -> int:
        value = row[f"{index}|{key}"]
        return int(value) if isinstance(value, int | float) else 0

    def optional(key: str) -> int | None:
        value = row[f"{index}|{key}"]
        return int(value) if isinstance(value, int | float) else None

    mean = row[f"{index}|len_mean"]
    return ColumnStats(
        rows=number("rows"),
        missing=number("missing"),
        null_marker=number("null_marker"),
        distinct=number("distinct"),
        distinct_lower=number("distinct_lower"),
        boolean_spellings=number("boolean_spellings"),
        len_min=optional("len_min"),
        len_max=optional("len_max"),
        len_mean=float(mean) if isinstance(mean, int | float) else 0.0,
        len_modal=number("len_modal"),
        boolean=number("boolean"),
        integer=number("integer"),
        plain=number("plain"),
        amount=number("amount"),
        typed=number("typed"),
        date_gate=number("date_gate"),
        token_id=number("token_id"),
        digit_id=number("digit_id"),
        formatted=number("formatted"),
        leading_zero=number("leading_zero"),
        digits_modal=number("digits_modal"),
        digits_modal_hits=number("digits_modal_hits"),
        code=number("code"),
        space=number("space"),
    )


def collect_stats(frame: pl.DataFrame, settings: ParsingSettings, as_of: date) -> list[ColumnStats]:
    """Two passes over the frame. The second reads dates, only where a cell has a date shape."""
    names = frame.columns
    # A few columns at a time: the working columns of a batch are held in memory together,
    # and a batch of all columns would hold a second copy of the whole frame.
    row: dict[str, object] = {}
    for start in range(0, len(names), _BATCH_COLUMNS):
        batch = list(enumerate(names))[start : start + _BATCH_COLUMNS]
        helpers = [expr for index, name in batch for expr in _helper_exprs(index, name, settings)]
        counts = [expr for index, name in batch for expr in stats_exprs(index, name, settings)]
        part = frame.lazy().select([name for _, name in batch]).with_columns(helpers)
        row.update(part.select(counts).collect().row(0, named=True))
    stats = [read_stats(row, index) for index in range(len(names))]

    dated = [index for index, column in enumerate(stats) if column.date_gate > 0]
    if dated:
        second = [
            expr
            for index in dated
            for expr in date_evidence_exprs(names[index], settings, as_of, prefix=str(index))
        ]
        date_row = frame.lazy().select(second).collect().row(0, named=True)
        for index in dated:
            evidence = read_date_evidence(date_row, str(index), settings)
            stats[index] = ColumnStats(**{**stats[index].__dict__, "dates": evidence})
    return stats


def infer(stats: ColumnStats, settings: ParsingSettings) -> Inferred:
    total = stats.non_missing
    if total == 0:
        return Inferred("empty", None, {}, False)

    def share(count: int) -> float:
        return count / total

    need = settings.type_share_min
    date_fits = stats.dates.fits if stats.dates is not None else 0
    shares = {
        "boolean": share(stats.boolean),
        "date": share(date_fits),
        "integer": share(stats.integer),
        "decimal": share(stats.plain),
        "amount": share(stats.amount),
        "id": share(stats.token_id),
        "code": share(stats.code),
    }
    distinct_ratio = stats.distinct / total
    free_text_like = (
        stats.len_mean > settings.free_text_mean_chars
        or share(stats.space) > settings.free_text_space_share
    )
    # A long run of digits that is all one length, or is written with spaces, hyphens or
    # a plus, is an identifier. Read as a number it would invite arithmetic and repair.
    digit_ids = stats.digit_id or 1
    digit_id_column = (
        share(stats.digit_id) >= need
        and distinct_ratio >= settings.id_distinct_ratio_min
        and stats.digits_modal >= settings.id_min_digits
        and (
            stats.digits_modal_hits / digit_ids >= settings.id_modal_length_share_min
            or stats.formatted / digit_ids >= settings.id_formatted_share_min
        )
    )
    id_column = (
        shares["id"] >= need
        and distinct_ratio >= settings.id_distinct_ratio_min
        and share(stats.len_modal) >= settings.id_modal_length_share_min
    )
    # An all-digit column that holds leading zeros is an identifier, whatever its lengths.
    zero_led_column = (
        share(stats.digit_id) >= need
        and stats.leading_zero > 0
        and distinct_ratio >= settings.id_distinct_ratio_min
    )
    # When the digit runs are long and a share of them is zero-led, that is asked before
    # the number rules: a few cells written with a ".0" can lift such a column over the
    # decimal bar, and a number would lose its zeros. Short runs wait their turn below,
    # so an income or a count with a few padded cells stays a quantity.
    long_zero_led_column = (
        zero_led_column
        and stats.digits_modal >= settings.id_min_digits
        and stats.leading_zero / digit_ids >= settings.id_leading_zero_share_min
    )
    category_column = (
        stats.distinct <= settings.category_max_distinct
        and distinct_ratio <= settings.category_max_distinct_ratio
    )
    typed = share(stats.typed)

    chosen: str
    fit: float
    # A flag is one spelling of true and one of false. A few stray cells (under the bar
    # that `need` sets) do not unmake it, as long as the flags are words: a column of 0
    # and 1 with a few 2s in it is a count, and stays a number.
    two_values = stats.distinct_lower <= 2
    two_word_flags = stats.boolean_spellings <= 2 and shares["integer"] <= 1 - need
    if shares["boolean"] >= need and (two_values or two_word_flags):
        chosen, fit = "boolean", shares["boolean"]
    elif shares["date"] >= need:
        chosen, fit = "date", shares["date"]
    elif digit_id_column or long_zero_led_column:
        chosen, fit = "id", share(stats.digit_id)
    elif shares["integer"] >= need:
        chosen, fit = "integer", shares["integer"]
    elif shares["decimal"] >= need:
        chosen, fit = "decimal", shares["decimal"]
    elif shares["amount"] >= need:
        chosen, fit = "amount", shares["amount"]
    elif id_column or zero_led_column:
        chosen, fit = "id", shares["id"]
    elif shares["code"] >= need:
        chosen, fit = "code", shares["code"]
    elif category_column:
        chosen, fit = "category", 1.0
    elif typed > 1 - need:
        # Numbers, dates or booleans mixed with other text, and no one kind reaches the bar.
        chosen, fit = "mixed", max(shares.values())
    elif free_text_like:
        chosen, fit = "free_text", 1 - typed
    else:
        chosen, fit = "text", 1 - typed
    return Inferred(
        type=chosen,
        parse_share=round(fit, SHARE_DECIMALS),
        type_shares={
            name: round(value, SHARE_DECIMALS) for name, value in shares.items() if value > 0
        },
        free_text_like=free_text_like,
    )
