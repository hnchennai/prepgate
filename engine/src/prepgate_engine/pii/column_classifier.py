# SPDX-License-Identifier: Apache-2.0
"""Level A of PII detection: one class per column, from counts made by Polars.

Two halves. `collect_features` reads every cell of every column against every pattern,
a few columns at a time, and hands back counts. `classify` is plain arithmetic on those
counts and on the header. No cell passes through Python here, and nothing in a
`Features` or a `Decision` is a cell value.

The clearing rule fails closed: `cleared` is true only when no rule objects, and only
after the column was probed (`collect_clearing_probes`). A header or a role can add an
objection. It never takes away what the values say (fix round 1, B1).
"""

from dataclasses import dataclass, field
from datetime import date

import polars as pl

from prepgate_engine.context import PROTECTED_HEADER
from prepgate_engine.ingest.report import CellKinds
from prepgate_engine.ingest.xlsx_reader import KIND_NUMBER
from prepgate_engine.parsing import CELL, ROWS, distinct_cells, parse_date, rows_where
from prepgate_engine.pii.config import PATTERN_CLASSES, Recognisers, rust_pattern
from prepgate_engine.pii.headers import HeaderHint
from prepgate_engine.pii.normalise import scan_copy_expr
from prepgate_engine.pii.validators import verhoeff_expr
from prepgate_engine.profile.infer import ColumnStats, Inferred, values_expr
from prepgate_engine.settings import BANDS, ParsingSettings, Role

SHARE_DECIMALS = 6
_BATCH_COLUMNS = 6
_ID_CLASSES = (*PATTERN_CLASSES, "bank_account")
_LEAD_DIGITS = "6789"
VALUE, COPY = "value", "copy"  # working columns beside `cell` and `rows`
_QUASI = ("quasi_dob", "quasi_pin_code", "quasi_gender")
_NUMERIC_TYPES = ("integer", "decimal", "amount")
_TEXT_TYPES = ("text", "free_text", "mixed")
# A column of person names is never read as an id, a date or a number.
_NAME_TYPES = ("text", "free_text", "mixed", "category", "code")

# Basis codes. Written here, never taken from a file.
HEADER_HINT = "header_hint"
VALUE_SHARE = "value_share"
VALUE_SHAPE = "value_shape"
VALUE_DOMAIN = "value_domain"
SHAPE_ONLY = "shape_only"
NEIGHBOUR_IFSC = "neighbour_ifsc"
IN_TEXT_HITS = "in_text_hits"
LOW_SUPPORT = "low_support"
SHAPE_NOT_MET = "shape_not_met"
HEADER_BLOCK = "header_block"
CHECKSUM_AT_CHANCE = "checksum_share_at_chance"
SERIAL_LEADING_DIGITS = "leading_digits_not_spread"
PATTERN_HITS = "pattern_hits"
TYPE_NOT_CLEARABLE = "type_not_clearable"
UNCLASSIFIED_TEXT = "unclassified_text"
ROLE_UNKNOWN = "role_unknown"
ROLE_IS_PII = "role_is_pii"
HIGH_CARDINALITY = "high_cardinality"
PROTECTED_ATTRIBUTE = "protected_attribute"
ROLE_EXPECTS_ID = "role_expects_id"
ROLE_NOT_CLEARABLE = "role_not_clearable"
OLD_DATES = "old_dates"
LONG_DIGIT_RUN = "long_digit_run"
ID_LIKE_NUMBERS = "id_like_numbers"
NOT_PROBED = "clearing_not_probed"
NAME_LIKE_SHAPE = "name_like_shape"
ACCOUNT_LIKE_DIGITS = "account_like_digits"
EMPTY_COLUMN = "empty_column"
CLEARABLE_TYPE = "clearable_type"
KNOWN_ROLE = "known_role"
NO_PATTERN_HITS = "no_pattern_hits"


@dataclass(frozen=True)
class Features:
    """Counts for one column. Nothing in here is a cell value."""

    non_null: int = 0
    shape: dict[str, int] = field(default_factory=dict)
    valid: dict[str, int] = field(default_factory=dict)
    damaged: dict[str, int] = field(default_factory=dict)
    in_text: dict[str, int] = field(default_factory=dict)
    leading: tuple[int, ...] = (0, 0, 0, 0)
    candidates: int = 0
    name_shape: int = 0
    tokens: int = 0
    digit_cells: int = 0
    keyword_or_pin: int = 0
    pin_cells: int = 0
    gender_cells: int = 0
    stored_number: int = 0
    old_dates: int = 0
    dated: int = 0


@dataclass(frozen=True)
class ClearingProbe:
    """Counts made only for a column that is about to be cleared (fix round 1, B2, B3).
    Each cell is read as its digits alone: everything that is not a digit is taken out."""

    long_digit_cells: int = 0  # cells with `long_digit_run_min_digits` digits or more
    pattern_cells: int = 0  # cells whose digits alone match a PII pattern
    compact_old_dates: int = 0  # 8 digits that read as an old day, YYYYMMDD or DDMMYYYY
    one_length_cells: int = 0  # cells with the column's most common number of digits


@dataclass
class Decision:
    pii_class: str | None = None
    basis: list[str] = field(default_factory=list)
    needs_review: bool = False
    cleared: bool = False
    suggested_action: str | None = None
    flags: list[str] = field(default_factory=list)
    lookalike_of: str | None = None
    stats: dict[str, int | float] = field(default_factory=dict)


@dataclass(frozen=True)
class ColumnInput:
    """Everything `classify` may know about one column."""

    features: Features
    stats: ColumnStats
    inferred: Inferred
    hint: HeaderHint
    header_informative: bool
    # The confirmed role when a person gave one, else the role the header suggests.
    role: Role | None
    role_band: str | None
    ifsc_nearby: bool
    role_confirmed: bool = False
    # The header holds a protected word (`clearing.protected_header_words`).
    protected_word: bool = False
    # None until the column was probed. A column that was not probed is never cleared.
    probe: ClearingProbe | None = None


def _any_text_pattern(value: pl.Expr, recognisers: Recognisers) -> pl.Expr:
    return pl.any_horizontal(
        [
            value.str.contains(rust_pattern(recognisers.of(class_id).text or "")).fill_null(False)
            for class_id in recognisers.scan_classes
        ]
    )


def changed_copy(value: pl.Expr, copy: pl.Expr) -> pl.Expr:
    """The scan copy where it differs from the cell, else null. Patterns skip a null, so
    the copy costs pattern time only on the few cells it changes."""
    return pl.when(copy != value).then(copy)


def candidate_expr(
    value: pl.Expr, recognisers: Recognisers, copy: pl.Expr | None = None
) -> pl.Expr:
    """True where any text pattern of the scan classes occurs in the cell, as written or
    in its scan copy (full-width and Indic digits, dots between digit groups, digits
    glued to letters: slice 3a-2 fix round 1, S1). Pass `copy` when it is already a
    column: built inside this expression it is built once per pattern."""
    copy = scan_copy_expr(value) if copy is None else copy
    return _any_text_pattern(value, recognisers) | _any_text_pattern(
        changed_copy(value, copy), recognisers
    )


def _feature_exprs(recognisers: Recognisers) -> list[pl.Expr]:
    """Counts of rows, from the different cells of one column (`_read_cells`)."""
    value = pl.col(VALUE)
    made: dict[str, pl.Expr] = {"non_null": rows_where(value.is_not_null())}

    def hit(pattern: str) -> pl.Expr:
        return value.str.contains(rust_pattern(pattern)).fill_null(False)

    any_text: list[pl.Expr] = []
    for class_id in _ID_CLASSES:
        item = recognisers.of(class_id)
        shape = hit(item.cell or "")
        made[f"shape.{class_id}"] = rows_where(shape)
        damaged = [hit(pattern) for pattern in item.damaged.values()]
        # A damaged shape is one that is not also the clean shape: the pattern for a PAN
        # with spaces inside it also takes a PAN with none.
        made[f"damaged.{class_id}"] = (
            rows_where(pl.any_horizontal(damaged) & ~shape)
            if damaged
            else pl.lit(0, dtype=pl.UInt32)
        )
        in_text = hit(item.text or "")
        made[f"text.{class_id}"] = rows_where(in_text)
        if class_id in recognisers.scan_classes:
            any_text.append(in_text)
    copy = changed_copy(value, pl.col(COPY))
    made["candidates"] = rows_where(
        pl.any_horizontal(any_text) | _any_text_pattern(copy, recognisers)
    )
    address = recognisers.of("address")
    pin, gender = recognisers.of("quasi_pin_code"), recognisers.of("quasi_gender")
    made["tokens"] = (value.str.count_matches(r"\S+") * pl.col(ROWS)).sum()
    made["digit_cells"] = rows_where(hit(r"[0-9]"))
    keywords = "|".join(address.words)
    keyword = value.str.to_lowercase().str.contains(rf"(?-u:\b)(?:{keywords})(?-u:\b)")
    made["keyword_or_pin"] = rows_where(keyword.fill_null(False) | hit(pin.patterns["in_text"]))
    made["pin_cells"] = rows_where(hit(pin.cell or ""))
    made["gender_cells"] = rows_where(value.str.to_lowercase().is_in(list(gender.words)))
    return [expr.alias(key) for key, expr in made.items()]


def _second_exprs(recognisers: Recognisers, wanted: set[str]) -> list[pl.Expr]:
    """The costly counts, asked only of the columns that can have them: the checksum where
    a cell has the 12-digit shape, the leading digits where a cell is a mobile, the name
    shape where the column is text."""
    value = pl.col(VALUE)
    made: dict[str, pl.Expr] = {}
    if "verhoeff" in wanted:
        shape = value.str.contains(rust_pattern(recognisers.of("aadhaar").cell or ""))
        made["valid.aadhaar"] = rows_where(shape & verhoeff_expr(value))
    if "lead" in wanted:
        mobile = value.str.contains(rust_pattern(recognisers.of("mobile").cell or ""))
        lead = pl.when(mobile).then(value.str.replace_all(r"[^0-9]", "").str.slice(-10, 1))
        for digit in _LEAD_DIGITS:
            made[f"lead.{digit}"] = rows_where(lead == digit)
    if "name" in wanted:
        pattern = recognisers.of("name").patterns["name_cell"]
        made["name_shape"] = rows_where(value.str.contains(pattern))
    return [expr.alias(key) for key, expr in made.items()]


def _read_cells(frame: pl.DataFrame, name: str, parsing: ParsingSettings) -> pl.LazyFrame:
    """The different cells of one column with their row counts, and each one's value: the
    trimmed cell where it is not missing, else null. Each cell is matched once."""
    return distinct_cells(frame, name).with_columns(values_expr(CELL, parsing).alias(VALUE))


def _count(queries: dict[int, pl.LazyFrame], row: dict[str, object]) -> None:
    """Run one query of counts per column, a few columns at a time, and add each count to
    `row` under `<index>|<count>`."""
    indexes = list(queries)
    for start in range(0, len(indexes), _BATCH_COLUMNS):
        batch = indexes[start : start + _BATCH_COLUMNS]
        for index, found in zip(batch, pl.collect_all([queries[i] for i in batch]), strict=True):
            row.update({f"{index}|{key}": n for key, n in found.row(0, named=True).items()})


def collect_features(
    frame: pl.DataFrame,
    parsing: ParsingSettings,
    recognisers: Recognisers,
    kinds: CellKinds | None,
    inferred: list[Inferred],
    as_of: date,
) -> list[Features]:
    """Every cell of every column against every pattern. Counts come back, values do not."""
    names = frame.columns
    row: dict[str, object] = {}
    counts = _feature_exprs(recognisers)
    # The scan copy is a column of its own, built once per cell (fix round 1, S1).
    copied = scan_copy_expr(pl.col(VALUE)).alias(COPY)
    _count(
        {
            index: _read_cells(frame, name, parsing).with_columns(copied).select(counts)
            for index, name in enumerate(names)
        },
        row,
    )

    # Second pass, for the few columns each costly count can apply to.
    wanted: dict[int, set[str]] = {}
    for index, kind in enumerate(inferred):
        asks: set[str] = set()
        if row[f"{index}|shape.aadhaar"]:
            asks.add("verhoeff")
        if row[f"{index}|shape.mobile"]:
            asks.add("lead")
        if kind.type in _NAME_TYPES:
            asks.add("name")
        if asks:
            wanted[index] = asks
    _count(
        {
            index: _read_cells(frame, names[index], parsing).select(
                _second_exprs(recognisers, asks)
            )
            for index, asks in wanted.items()
        },
        row,
    )

    stored = [0] * len(names)
    if kinds is not None:
        counted = kinds.frame.select(
            [(pl.col(name) == KIND_NUMBER).sum().alias(str(i)) for i, name in enumerate(names)]
        ).row(0)
        stored = [int(count) for count in counted]

    # Dates of birth with no header to say so: how many of a date column's days are old.
    dated = [index for index, kind in enumerate(inferred) if kind.type == "date"]
    if dated:
        cutoff = old_date_cutoff(as_of, recognisers)
        parsed = parse_date(pl.col(CELL), parsing, as_of, order_proven=True).value
        ages = [
            rows_where(parsed < cutoff).alias("old"),
            rows_where(parsed.is_not_null()).alias("dated"),
        ]
        _count({index: distinct_cells(frame, names[index]).select(ages) for index in dated}, row)

    def number(index: int, key: str) -> int:
        found = row.get(f"{index}|{key}")
        return int(found) if isinstance(found, int | float) else 0

    features: list[Features] = []
    for index in range(len(names)):
        features.append(
            Features(
                non_null=number(index, "non_null"),
                shape={c: number(index, f"shape.{c}") for c in _ID_CLASSES},
                # Only Aadhaar has a checksum. For the others a cell of the shape is valid.
                valid={
                    c: number(index, "valid.aadhaar" if c == "aadhaar" else f"shape.{c}")
                    for c in _ID_CLASSES
                },
                damaged={c: number(index, f"damaged.{c}") for c in _ID_CLASSES},
                in_text={c: number(index, f"text.{c}") for c in _ID_CLASSES},
                leading=tuple(number(index, f"lead.{digit}") for digit in _LEAD_DIGITS),
                candidates=number(index, "candidates"),
                name_shape=number(index, "name_shape"),
                tokens=number(index, "tokens"),
                digit_cells=number(index, "digit_cells"),
                keyword_or_pin=number(index, "keyword_or_pin"),
                pin_cells=number(index, "pin_cells"),
                gender_cells=number(index, "gender_cells"),
                stored_number=stored[index],
                old_dates=number(index, "old"),
                dated=number(index, "dated"),
            )
        )
    return features


def old_date_cutoff(as_of: date, recognisers: Recognisers) -> date:
    """A day before this one is old enough to be a date of birth."""
    years = recognisers.clearing.birth_date_min_age_years
    return date(as_of.year - years, as_of.month, min(as_of.day, 28))


def collect_clearing_probes(
    frame: pl.DataFrame,
    parsing: ParsingSettings,
    recognisers: Recognisers,
    indexes: list[int],
    as_of: date,
) -> dict[int, ClearingProbe]:
    """The last look at the columns that are about to be cleared, by frame index.

    A mobile written `9,87,65,01,234` reads as an amount and matches no pattern. So each
    cell is read once more as its digits alone. Counts come back, values do not.
    """
    names = frame.columns
    rules = recognisers.clearing
    cutoff = old_date_cutoff(as_of, recognisers)
    patterns = [
        rust_pattern(pattern)
        for class_id in PATTERN_CLASSES
        for pattern in (recognisers.of(class_id).cell, recognisers.of(class_id).text)
        if pattern
    ]
    row: dict[str, object] = {}
    for start in range(0, len(indexes), _BATCH_COLUMNS):
        batch = indexes[start : start + _BATCH_COLUMNS]
        helpers = [
            values_expr(names[i], parsing).str.replace_all(r"\D", "").alias(f"{i}~g") for i in batch
        ]
        counts: list[pl.Expr] = []
        for i in batch:
            digits = pl.col(f"{i}~g")
            length = digits.str.len_chars()
            eight = pl.when(length == 8).then(digits)
            old = (eight.str.to_date("%Y%m%d", strict=False) < cutoff).fill_null(False) | (
                eight.str.to_date("%d%m%Y", strict=False) < cutoff
            ).fill_null(False)
            usual = length.filter(length > 0).mode().min()
            made = {
                "long": (length >= rules.long_digit_run_min_digits).fill_null(False).sum(),
                "pattern": pl.any_horizontal(
                    [digits.str.contains(pattern).fill_null(False) for pattern in patterns]
                ).sum(),
                "old": old.sum(),
                "one_length": (length == usual).fill_null(False).sum(),
            }
            counts.extend(expr.alias(f"{i}|{key}") for key, expr in made.items())
        part = frame.lazy().select([names[i] for i in batch]).select(helpers)
        row.update(part.select(counts).collect().row(0, named=True))

    def number(index: int, key: str) -> int:
        found = row.get(f"{index}|{key}")
        return int(found) if isinstance(found, int | float) else 0

    return {
        index: ClearingProbe(
            long_digit_cells=number(index, "long"),
            pattern_cells=number(index, "pattern"),
            compact_old_dates=number(index, "old"),
            one_length_cells=number(index, "one_length"),
        )
        for index in indexes
    }


def _share(count: int, total: int) -> float:
    return count / total if total else 0.0


def _tag(decision: Decision, class_id: str, basis: list[str], recognisers: Recognisers) -> Decision:
    item = recognisers.of(class_id)
    decision.pii_class = class_id
    decision.basis = basis
    decision.suggested_action = item.suggested_action
    decision.flags = list(item.flags)
    return decision


def _id_stats(decision: Decision, column: ColumnInput, class_id: str) -> None:
    features = column.features
    decision.stats.update(
        cells_shape=features.shape[class_id],
        cells_valid=features.valid[class_id],
        cells_damaged_shape=features.damaged[class_id],
        cells_stored_as_number=features.stored_number,
        # A cell stored as a number is damaged the way Excel damages an id, whatever its
        # digits read like now. Nothing is repaired.
        cells_damaged=features.damaged[class_id] + features.stored_number,
        support=round(
            _share(features.shape[class_id] + features.damaged[class_id], features.non_null),
            SHARE_DECIMALS,
        ),
        valid_share=round(
            _share(features.valid[class_id], features.shape[class_id]), SHARE_DECIMALS
        ),
    )


def _pattern_class(column: ColumnInput, recognisers: Recognisers, decision: Decision) -> bool:
    """Steps 1 and 2: a pattern class by header hint, then by the values alone."""
    features, rules, total = column.features, recognisers.rules, column.features.non_null
    hinted = column.hint.hinted
    if hinted in PATTERN_CLASSES:
        support = _share(features.shape[hinted] + features.damaged[hinted], total)
        if support >= rules["tag_with_header_hint"]:
            _tag(decision, hinted, [HEADER_HINT, VALUE_SHARE], recognisers)
            _id_stats(decision, column, hinted)
            # Damaged cells count against the share too: a column half of whose PANs
            # are typed with spaces is one a person should look at.
            valid = _share(
                features.valid[hinted], features.shape[hinted] + features.damaged[hinted]
            )
            decision.needs_review = valid < rules["review_valid_share"]
            return True
    if total < rules["min_non_null_without_hint"]:
        return False
    need = rules["tag_without_header_hint"]
    best: tuple[float, str] | None = None
    for class_id in ("email", "pan", "ifsc"):
        support = _share(features.valid[class_id] + features.damaged[class_id], total)
        if support >= need and (best is None or support > best[0]):
            best = (support, class_id)
    if best is not None:
        blocked = best[1] in column.hint.stops
        if blocked:
            decision.lookalike_of, decision.basis = best[1], [HEADER_BLOCK]
            return False
        _tag(decision, best[1], [VALUE_SHARE], recognisers)
        _id_stats(decision, column, best[1])
        decision.needs_review = True
        return True

    aadhaar = recognisers.of("aadhaar")
    shaped = features.shape["aadhaar"]
    if _share(shaped + features.damaged["aadhaar"], total) >= need and shaped:
        checksum = _share(features.valid["aadhaar"], shaped)
        at_chance = (
            checksum <= aadhaar.numbers["lookalike_checksum_share"]
            and shaped >= rules["lookalike_min_shape_cells"]
        )
        if "aadhaar" in column.hint.stops:
            decision.lookalike_of, decision.basis = "aadhaar", [HEADER_BLOCK]
        elif at_chance:
            decision.lookalike_of, decision.basis = "aadhaar", [CHECKSUM_AT_CHANCE]
            decision.stats["checksum_share"] = round(checksum, SHARE_DECIMALS)
        else:
            _tag(decision, "aadhaar", [VALUE_SHARE], recognisers)
            _id_stats(decision, column, "aadhaar")
            decision.needs_review = True
            return True

    mobile = recognisers.of("mobile")
    if _share(features.shape["mobile"] + features.damaged["mobile"], total) >= need:
        spread = sum(
            _share(count, features.shape["mobile"]) >= mobile.numbers["leading_digit_share_each"]
            for count in features.leading
        )
        if "mobile" in column.hint.stops:
            decision.lookalike_of, decision.basis = "mobile", [HEADER_BLOCK]
        elif spread < mobile.numbers["leading_digits_needed"]:
            decision.lookalike_of, decision.basis = "mobile", [SERIAL_LEADING_DIGITS]
        else:
            decision.lookalike_of = None
            _tag(decision, "mobile", [VALUE_SHARE], recognisers)
            _id_stats(decision, column, "mobile")
            decision.needs_review = True
            return True
    return False


def _name_shape_ok(column: ColumnInput, recognisers: Recognisers, *, shape_only: bool) -> bool:
    features, numbers, total = (
        column.features,
        recognisers.of("name").numbers,
        column.features.non_null,
    )
    prefix = "shape_only_" if shape_only else ""
    tokens = _share(features.tokens, total)
    fits = (
        _share(features.name_shape, total) >= numbers[prefix + "min_name_shape_share"]
        and numbers[prefix + "avg_tokens_min"] <= tokens <= numbers[prefix + "avg_tokens_max"]
        and _share(features.digit_cells, total) <= numbers["max_digit_cell_share"]
    )
    if not shape_only:
        return fits
    return (
        fits
        and column.stats.distinct >= numbers["shape_only_min_distinct"]
        and _share(column.stats.distinct, total) >= numbers["shape_only_min_distinct_ratio"]
    )


def _address_shape_ok(column: ColumnInput, recognisers: Recognisers) -> bool:
    features, numbers, total = (
        column.features,
        recognisers.of("address").numbers,
        column.features.non_null,
    )
    return (
        _share(features.tokens, total) >= numbers["shape_only_min_avg_tokens"]
        and column.stats.len_mean >= numbers["shape_only_min_avg_chars"]
        and _share(features.keyword_or_pin, total) >= numbers["shape_only_min_keyword_or_pin_share"]
        and _share(features.digit_cells, total) >= numbers["shape_only_min_digit_cell_share"]
    )


def _free_text_shape_ok(column: ColumnInput, recognisers: Recognisers) -> bool:
    numbers, total = recognisers.of("free_text").numbers, column.features.non_null
    return (
        column.inferred.free_text_like
        and _share(column.features.tokens, total) >= numbers["min_avg_tokens"]
        and column.stats.len_mean >= numbers["min_avg_chars"]
    )


def _role_known(column: ColumnInput, recognisers: Recognisers) -> bool:
    """A role a person confirmed, or a suggestion of the band the clearing rule asks for."""
    if column.role is None:
        return False
    allowed = BANDS[: BANDS.index(recognisers.clearing.role_min_band) + 1]
    return column.role_confirmed or column.role_band in allowed


def _header_led(column: ColumnInput, recognisers: Recognisers, decision: Decision) -> bool:
    """Steps 3 to 7: classes that go by the header, then by the shape of the values."""
    features, rules, total = column.features, recognisers.rules, column.features.non_null
    hinted = column.hint.hinted
    account_support = _share(
        features.shape["bank_account"] + features.damaged["bank_account"], total
    )
    typed = _share(column.stats.typed, total)

    if hinted == "bank_account" and account_support >= rules["tag_with_header_hint"]:
        _tag(decision, "bank_account", [HEADER_HINT, VALUE_SHARE], recognisers)
        _id_stats(decision, column, "bank_account")
        decision.needs_review = (
            _share(features.shape["bank_account"], total) < rules["review_valid_share"]
        )
        return True
    if hinted == "name" and _name_shape_ok(column, recognisers, shape_only=False):
        _tag(decision, "name", [HEADER_HINT, VALUE_SHAPE], recognisers)
        return True
    if hinted == "address" and typed <= recognisers.of("address").numbers["max_typed_share"]:
        _tag(decision, "address", [HEADER_HINT], recognisers)
        return True
    if hinted == "free_text" and typed <= 0.5 and _free_text_shape_ok(column, recognisers):
        # The header word alone is not enough (fix round 2, R5): `remarks_category`
        # holding names is not free text. Without the shape the column falls through to
        # the branch below: no class, flagged for review, redacted by default.
        _tag(decision, "free_text", [HEADER_HINT], recognisers)
        return True
    if hinted in _QUASI:
        fits = {
            "quasi_dob": _share(column.stats.dates.fits if column.stats.dates else 0, total),
            "quasi_pin_code": _share(features.pin_cells, total),
            "quasi_gender": _share(features.gender_cells, total),
        }[hinted]
        _tag(decision, hinted, [HEADER_HINT], recognisers)
        if fits >= rules["quasi_min_share"]:
            decision.basis.append(VALUE_SHAPE)
        else:
            decision.needs_review = True
        return True
    if hinted is not None:
        # The header names a class and the values do not bear it out. Not tagged, never
        # cleared, and a person should look.
        decision.basis = [HEADER_HINT, LOW_SUPPORT if hinted in _ID_CLASSES else SHAPE_NOT_MET]
        decision.needs_review = True
        return False

    if total < rules["min_non_null_without_hint"]:
        return False
    blind = not column.header_informative
    if (
        blind
        and column.ifsc_nearby
        and _share(features.shape["bank_account"], total) >= rules["neighbour_account_share"]
        and decision.lookalike_of is None
    ):
        _tag(decision, "bank_account", [NEIGHBOUR_IFSC, VALUE_SHARE], recognisers)
        _id_stats(decision, column, "bank_account")
        decision.needs_review = True
        return True
    if blind and _name_shape_ok(column, recognisers, shape_only=True):
        _tag(decision, "name", [SHAPE_ONLY], recognisers)
        decision.needs_review = True
        return True
    if _address_shape_ok(column, recognisers):
        _tag(decision, "address", [SHAPE_ONLY], recognisers)
        decision.needs_review = True
        return True
    if _free_text_shape_ok(column, recognisers):
        _tag(decision, "free_text", [VALUE_SHAPE], recognisers)
        return True
    # What the values say holds whatever the header or the role says (fix round 1, B1):
    # birth dates under `disbursement_date` are still birth dates.
    value_only = rules["quasi_value_only_share"]
    if _share(features.gender_cells, total) >= value_only:
        _tag(decision, "quasi_gender", [VALUE_DOMAIN], recognisers)
        decision.needs_review = True
        return True
    if _share(features.pin_cells, total) >= value_only:
        _tag(decision, "quasi_pin_code", [VALUE_SHAPE], recognisers)
        decision.needs_review = True
        return True
    old = _share(features.old_dates, features.dated)
    if features.dated and old >= recognisers.clearing.birth_date_share:
        _tag(decision, "quasi_dob", [VALUE_SHAPE], recognisers)
        decision.needs_review = True
        return True
    return False


def clearing_objections(column: ColumnInput, recognisers: Recognisers) -> list[str]:
    """Every reason the column may not be shown. An empty list is the only way to clear."""
    rules, kind = recognisers.clearing, column.inferred.type
    features, total = column.features, column.features.non_null
    role = column.role
    objections: list[str] = []
    if kind == "empty" or total == 0:
        objections.append(EMPTY_COLUMN)
    elif kind not in rules.clearable_types:
        objections.append(UNCLASSIFIED_TEXT if kind in _TEXT_TYPES else TYPE_NOT_CLEARABLE)
    if features.candidates > rules.max_pattern_cells or any(
        features.shape[c] + features.damaged[c] > rules.max_pattern_cells for c in PATTERN_CLASSES
    ):
        objections.append(PATTERN_HITS)
    # No role, no clearing, for every type. And only a role of the allow-list.
    if role is None or not _role_known(column, recognisers):
        objections.append(ROLE_UNKNOWN)
    else:
        if role.pii_class is not None:
            objections.append(ROLE_IS_PII)
        if role.expected_type == "id":
            objections.append(ROLE_EXPECTS_ID)
        if role.id not in rules.clearable_roles:
            objections.append(ROLE_NOT_CLEARABLE)
    if (role is not None and role.protected) or column.protected_word:
        objections.append(PROTECTED_ATTRIBUTE)
    if kind in ("category", "code"):
        too_many = column.stats.distinct > rules.category_max_distinct
        too_varied = _share(column.stats.distinct, total) > rules.category_max_distinct_ratio
        if too_many or too_varied:
            objections.append(HIGH_CARDINALITY)
    old = features.dated > 0 and (
        _share(features.old_dates, features.dated) >= rules.old_date_max_share
    )
    if old:
        objections.append(OLD_DATES)
    if objections:
        return objections

    # Nothing objects so far. The digits of every cell are looked at before the column
    # is shown. Without that look the column stays hidden.
    probe = column.probe
    if probe is None:
        return [NOT_PROBED]
    if probe.long_digit_cells > 0:
        objections.append(LONG_DIGIT_RUN)
    if probe.pattern_cells > rules.max_pattern_cells:
        objections.append(PATTERN_HITS)
    if _share(probe.compact_old_dates, total) >= rules.old_date_max_share:
        objections.append(OLD_DATES)
    if (
        kind in _NUMERIC_TYPES
        and _share(column.stats.distinct, total) >= rules.id_like_distinct_ratio
        and _share(probe.one_length_cells, total) >= rules.id_like_one_length_share
    ):
        objections.append(ID_LIKE_NUMBERS)
    return objections


def _review_hints(column: ColumnInput, recognisers: Recognisers) -> list[str]:
    """Shapes that got no class and that a person should look at (fix round 1, S6)."""
    features, total = column.features, column.features.non_null
    hints: list[str] = []
    if (
        column.inferred.type in _NAME_TYPES
        and not _role_known(column, recognisers)
        and _name_shape_ok(column, recognisers, shape_only=False)
    ):
        hints.append(NAME_LIKE_SHAPE)
    need = recognisers.rules["tag_without_header_hint"]
    if (
        _share(column.stats.digit_id, total) >= need
        and _share(features.shape["bank_account"], total) >= need
    ):
        hints.append(ACCOUNT_LIKE_DIGITS)
    return hints


def classify(column: ColumnInput, recognisers: Recognisers) -> Decision:
    """One decision for one column. First match wins, in the order of the design."""
    decision = Decision()
    features = column.features
    decision.stats = {"non_null": features.non_null, "pattern_cells": features.candidates}
    if column.probe is not None:
        # What the digits-only look counted, for the lineage event. Counts, never values.
        decision.stats.update(
            cells_long_digit_run=column.probe.long_digit_cells,
            cells_pattern_in_digits=column.probe.pattern_cells,
            cells_compact_old_date=column.probe.compact_old_dates,
        )
    if features.non_null == 0:
        decision.basis = [EMPTY_COLUMN]
        return decision
    tagged = _pattern_class(column, recognisers, decision) or _header_led(
        column, recognisers, decision
    )
    if column.protected_word:
        decision.flags = [*decision.flags, PROTECTED_HEADER]
    if tagged:
        return decision
    # Not tagged. A hint the values did not bear out, or a look-alike, is kept as the basis.
    if decision.lookalike_of is not None:
        decision.basis = [f"lookalike_{decision.lookalike_of}", *decision.basis]
    hints = _review_hints(column, recognisers)
    objections = clearing_objections(column, recognisers)
    if decision.basis or objections or hints:
        decision.basis = [*decision.basis, *objections, *hints]
        # A typed column with a cell that looks like an ID, a column of name-like text,
        # a column of account-like digits: a person should look.
        flagged = bool(hints) or PATTERN_HITS in objections or LONG_DIGIT_RUN in objections
        decision.needs_review = decision.needs_review or flagged
        return decision
    decision.cleared = True
    decision.basis = [CLEARABLE_TYPE, NO_PATTERN_HITS, KNOWN_ROLE]
    return decision
