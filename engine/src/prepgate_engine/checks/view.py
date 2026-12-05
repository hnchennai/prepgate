# SPDX-License-Identifier: Apache-2.0
"""The parsed view that every check reads. It is built once, from the parsing builders.

The data frame is never changed. The view gives each check Polars expressions over it:
the missing mask, the trimmed value, the cell read as a number, the cell read as a date.
Each of these is a working column, shared by every check that asks for it. The runner
reads the checks back a few columns at a time, and the working columns of a batch are
dropped when the batch is read. Nothing here is written out.

Every name the view gives a column is written in code (`c3`, `n3`, `d3`). A header is
file content, so no expression carries one.

Rows that ingest flagged as totals are not loan records (spec decision D29). They stay
in the frame, and the view leaves them out of what the checks read: every count, every
denominator, every row a finding names and every statistic worked out in the pass. A
check about the file or its columns can still ask for every row.

Dates are read day first, the Indian default. A check measures. It does not rewrite, so
it reads a numeric date day first even where standardise would leave the cell alone.
"""

from dataclasses import dataclass, replace
from datetime import date

import polars as pl

from prepgate_engine.context import ColumnMeta
from prepgate_engine.ingest.report import CellKinds, IngestReport
from prepgate_engine.parsing import date_parts, is_missing, is_null_marker, parse_number, trimmed
from prepgate_engine.pii.config import Recognisers
from prepgate_engine.roles.reviewed import ROLE_NONE
from prepgate_engine.settings import BANDS, Dictionary, ParsingSettings

BASIS_CONFIRMED = "confirmed"
BASIS_SUGGESTED = "suggested"
BASIS_RUN_INPUT = "run_input"
# No role: PII detection tagged the column with the class of the check's role.
BASIS_DETECTED = "detected"
ROLE_BIRTH_DATE = "date_of_birth"
ROLE_OUTCOME = "outcome"
NUMBER_KINDS = ("integer", "decimal", "amount", "number")
# The view's own column that says which rows are counted. Written in code, like the rest.
KEEP = "keep"


@dataclass(frozen=True)
class ColumnRef:
    """One column as the checks see it. `name` is the safe name from the ingest report."""

    index: int
    name: str
    position: int
    inferred: str | None
    role: str | None
    role_basis: str | None
    # The role's expected type when the column has a role, else the inferred type.
    kind: str | None
    # The types a check of `applies_to: types` may pick the column by: the inferred type
    # and the role's expected type. A column whose role expects something other than a
    # number is never picked as a number, whatever was inferred: a PIN code is no quantity.
    kinds: frozenset[str]
    in_header: bool
    # True only after PII detection has cleared the column.
    cleared: bool = False
    # The class PII detection gave the column, if any.
    pii_class: str | None = None


@dataclass(frozen=True)
class DateView:
    value: pl.Expr  # Date, null where the cell is not a real day read day first
    format_index: pl.Expr  # index into the configured formats, null when none fits
    day_proof: pl.Expr  # numeric date whose first number is above 12
    month_first: pl.Expr  # numeric shape that is a real day only when read month first


def resolve_columns(
    names: list[str],
    columns: dict[str, ColumnMeta],
    dictionary: Dictionary,
    overflow: frozenset[int],
) -> list[ColumnRef]:
    """Which role each column holds for the checks, and on what basis.

    A confirmed role wins. Without one, the suggestion counts when its band is good
    enough, unless a confirmed column already holds that role and only one column may.
    """
    roles = {role.id: role for role in dictionary.roles}
    allowed = BANDS[: BANDS.index(dictionary.min_band_for_checks) + 1]
    confirmed = {meta.role for meta in columns.values() if meta.role is not None}
    refs: list[ColumnRef] = []
    for index, name in enumerate(names):
        meta = columns.get(name, ColumnMeta())
        role: str | None = None
        basis: str | None = None
        suggestion = meta.role_suggestion or {}
        suggested = suggestion.get("role")
        if meta.role in roles:
            role, basis = meta.role, BASIS_CONFIRMED
        elif meta.role == ROLE_NONE:
            # A person said this column has no role. The suggestion is not used.
            basis = BASIS_CONFIRMED
        elif (
            isinstance(suggested, str)
            and suggested in roles
            and suggestion.get("band") in allowed
            and (roles[suggested].multiple or suggested not in confirmed)
        ):
            role, basis = suggested, BASIS_SUGGESTED
        expected = roles[role].expected_type if role is not None else None
        kinds = {kind for kind in (meta.type, expected) if kind is not None}
        if expected is not None and expected not in NUMBER_KINDS:
            kinds -= set(NUMBER_KINDS)
        refs.append(
            ColumnRef(
                index=index,
                name=name,
                position=index + 1,
                inferred=meta.type,
                role=role,
                role_basis=basis,
                kind=expected if expected is not None else meta.type,
                kinds=frozenset(kinds),
                in_header=index + 1 not in overflow,
                cleared=meta.pii_cleared,
                pii_class=meta.pii_class,
            )
        )
    return refs


class View:
    """Expressions over the data frame, and the working columns behind them."""

    def __init__(
        self,
        frame: pl.DataFrame,
        columns: list[ColumnRef],
        parsing: ParsingSettings,
        as_of: date | None,
        report: IngestReport,
        kinds: CellKinds | None,
        outcome: ColumnRef | None,
        recognisers: Recognisers | None = None,
        role_classes: dict[str, str] | None = None,
    ) -> None:
        self.columns = columns
        # role id -> the PII class a column of that role has, from the dictionary.
        self.role_classes = role_classes or {}
        # The PII patterns, for the ID format checks. One source: `recognisers.yaml`.
        self.recognisers = recognisers
        self.parsing = parsing
        self.as_of = as_of
        self.report = report
        self.outcome = outcome
        # Every data row of the frame, total rows included.
        self.rows = frame.height
        self.data_start_row = report.data_start_row
        # Frame rows that ingest flagged as totals. Only a flagged row is left out.
        flagged = {row.source_row - report.data_start_row for row in report.total_rows}
        self._left_out = sorted(index for index in flagged if 0 <= index < frame.height)
        # The rows the row and cell checks count.
        self.counted_rows = frame.height - len(self._left_out)
        self.has_kinds = kinds is not None
        self._dtypes = frame.dtypes
        renamed = [frame.rename({name: f"c{i}" for i, name in enumerate(frame.columns)})]
        if kinds is not None:
            stored = kinds.frame
            renamed.append(stored.rename({name: f"k{i}" for i, name in enumerate(stored.columns)}))
        self._base = pl.concat(renamed, how="horizontal")
        # Which frame rows are counted, and their frame positions in order. None when
        # no row is left out: then nothing is filtered and nothing is mapped.
        self.counted_mask: pl.Series | None = None
        self._counted_at: pl.Series | None = None
        if self._left_out:
            self.counted_mask = ~pl.int_range(frame.height, eager=True).is_in(self._left_out)
            self._counted_at = self.counted_mask.arg_true()
            self._base = self._base.with_columns(self.counted_mask.alias(KEEP))
        self._working: dict[str, pl.Expr] = {}
        self._dates: dict[int, DateView] = {}
        self.by_role: dict[str, list[ColumnRef]] = {}
        for column in columns:
            if column.role is not None:
                self.by_role.setdefault(column.role, []).append(column)

    # --- working columns ---

    def _share(self, name: str, expr: pl.Expr) -> pl.Expr:
        self._working.setdefault(name, expr.alias(name))
        return pl.col(name)

    def text(self, index: int) -> pl.Expr:
        """The cell as text. A column that standardise has typed is written out again."""
        column = pl.col(f"c{index}")
        if self._dtypes[index] == pl.String:
            return column
        return column.cast(pl.String, strict=False)

    def missing(self, index: int) -> pl.Expr:
        return self._share(f"m{index}", is_missing(self.text(index), self.parsing))

    def null_marker(self, index: int) -> pl.Expr:
        return is_null_marker(self.text(index), self.parsing)

    def value(self, index: int) -> pl.Expr:
        """The trimmed cell where it is not missing, else null."""
        text = self.text(index)
        made = pl.when(~is_missing(text, self.parsing)).then(trimmed(text))
        return self._share(f"v{index}", made)

    def number(self, index: int) -> pl.Expr:
        """The cell as a 64-bit float, null where it is not a number the engine reads."""
        if self._dtypes[index].is_numeric():
            made = pl.col(f"c{index}").cast(pl.Float64, strict=False)
        else:
            made = parse_number(self.text(index), self.parsing).value
        return self._share(f"n{index}", made)

    def dates(self, column: ColumnRef) -> DateView:
        """The column read as dates, day first. Needs the as-of date."""
        index = column.index
        if index in self._dates:
            return self._dates[index]
        assert self.as_of is not None, "a check that reads dates is marked dates=True"
        if self._dtypes[index] in (pl.Date, pl.Datetime):
            typed = pl.col(f"c{index}").cast(pl.Date, strict=False)
            view = DateView(
                value=self._share(f"d{index}", typed),
                format_index=pl.lit(None, dtype=pl.Int8),
                day_proof=pl.lit(False),
                month_first=pl.lit(False),
            )
        else:
            # A two-digit birth year that lands after the as-of date is read a century
            # earlier. A four-digit year stays, and TIM-002 counts it when it is in the future.
            born = column.role == ROLE_BIRTH_DATE and self.parsing.birth_dates_never_future
            parts = date_parts(self.text(index), self.parsing, self.as_of, never_future=born)
            view = DateView(
                value=self._share(f"d{index}", parts.day_first),
                format_index=self._share(f"f{index}", parts.format_index),
                day_proof=self._share(f"p{index}", parts.day_proof),
                month_first=self._share(f"o{index}", parts.month_first),
            )
        self._dates[index] = view
        return view

    def stored_kind(self, index: int) -> pl.Expr | None:
        """XLSX only: the stored kind of each cell, as a code of the reader's `KIND_NAMES`."""
        return pl.col(f"k{index}") if self.has_kinds else None

    # --- facts ---

    def detected_as(self, role: str) -> list[ColumnRef]:
        """Columns with no role that PII detection tagged with the class of `role`."""
        class_id = self.role_classes.get(role)
        if class_id is None:
            return []
        return [
            replace(column, role_basis=BASIS_DETECTED)
            for column in self.header_columns
            if column.role is None and column.pii_class == class_id
        ]

    @property
    def statistics_min_cells(self) -> int | None:
        """The fewest cells behind any statistic a check may write for a cleared column.
        None when the recognisers config is not at hand: then no statistic is written."""
        return None if self.recognisers is None else self.recognisers.clearing.statistics_min_cells

    @property
    def header_columns(self) -> list[ColumnRef]:
        """The columns the header names. Cells beyond the header are counted by STR-007."""
        return [column for column in self.columns if column.in_header]

    def format_indexes(self, *, numeric: bool = False, two_digit_year: bool = False) -> list[int]:
        return [
            index
            for index, fmt in enumerate(self.parsing.date_formats)
            if (numeric and fmt.numeric) or (two_digit_year and fmt.two_digit_year)
        ]

    def source_row(self, frame_row: int) -> int:
        return self.data_start_row + frame_row

    @property
    def left_out_source_rows(self) -> list[int]:
        """Source rows of the total rows that are left out of the counts, lowest first."""
        return [self.source_row(index) for index in self._left_out]

    def counted_source_rows(self, positions: list[int]) -> list[int]:
        """Source rows of positions among the counted rows, as the pass hands them back.

        With a total row left out, the rows after it sit one position up in what the
        pass reads. This gives each one the row number a spreadsheet shows.
        """
        if self._counted_at is None:
            return [self.source_row(position) for position in positions]
        if not positions:
            return []
        at = self._counted_at.gather(pl.Series(positions, dtype=pl.UInt32))
        return [self.source_row(frame_row) for frame_row in at.to_list()]

    @property
    def base(self) -> pl.DataFrame:
        """The data frame under the view's own column names (`c0`, `c1`, and so on).
        Every data row, total rows included: see `counted_mask`."""
        return self._base

    def collect(self, aggregates: list[pl.Expr], *, every_row: bool = False) -> dict[str, object]:
        """Read back a batch of aggregates. Only the working columns they name are made,
        and they are dropped again when the batch is read.

        The total rows are filtered out first, so no aggregate sees them. `every_row`
        is for a check about the file or its columns, which reads them too.
        """
        roots = {name for expr in aggregates for name in expr.meta.root_names()}
        working = [self._working[name] for name in sorted(roots) if name in self._working]
        rows = self._base.lazy()
        if self.counted_mask is not None and not every_row:
            rows = rows.filter(pl.col(KEEP))
        query = rows.with_columns(working).select(aggregates)
        return query.collect().row(0, named=True)
