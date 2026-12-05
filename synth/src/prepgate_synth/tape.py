# SPDX-License-Identifier: Apache-2.0
"""The in-memory tape: cells as text, plus the generator's own record of what each cell is.

`tags` is the bookkeeping the manifest is built from. A tag says what was written on purpose:
  m:<variant>   missing, not a marker (blank, whitespace, structural blank)
  k:<variant>   a null marker
  v:<variant>   a valid format variant of the column's class
  x:<variant>   a value that fails the class format
  d:<shape>     a value damaged the way a spreadsheet damages it
  f:<CHECK>:<variant>   a planted defect for one check
  t:<note>      other notes (a remark with labelled spans, a total row label or sum)
"""

import hashlib
from dataclasses import dataclass, field
from datetime import date
from random import Random

from prepgate_synth import __version__
from prepgate_synth.words import MONTHS


class GeneratorError(Exception):
    """The generator could not keep a promise it makes in the manifest."""


def stream(seed: int, fixture: str, name: str) -> Random:
    """A private random stream. Same version, seed, fixture and name give the same stream."""
    text = f"prepgate-synth|{__version__}|{seed}|{fixture}|{name}"
    return Random(int.from_bytes(hashlib.sha256(text.encode()).digest()[:16], "big"))


def pick(rng: Random, items):
    return items[rng.randrange(len(items))]


def weighted(rng: Random, table: tuple[tuple[str, int], ...]) -> str:
    """Pick by whole-number weights. No float maths, so every machine agrees."""
    total = sum(w for _, w in table)
    x = rng.randrange(total)
    for item, w in table:
        if x < w:
            return item
        x -= w
    raise AssertionError


# ---------------------------------------------------------------- text forms
NUMERIC_DMY = ("dmy_dash", "dmy_slash", "dmy_slash_yy", "dmy_dash_yy", "dmy_dot")
TWO_DIGIT_YEAR = ("dmy_slash_yy", "dmy_dash_yy", "dmy_mon_yy")


def fmt_parts(day: int, month: int, year: int, label: str) -> str:
    """Write day, month and year in one of the date styles. The day need not exist."""
    if label == "dmy_dash":
        return f"{day:02d}-{month:02d}-{year}"
    if label == "dmy_slash":
        return f"{day:02d}/{month:02d}/{year}"
    if label == "iso":
        return f"{year}-{month:02d}-{day:02d}"
    if label == "dmy_mon":
        return f"{day:02d}-{MONTHS[month - 1]}-{year}"
    if label == "dmy_dot":
        return f"{day:02d}.{month:02d}.{year}"
    if label == "dmy_slash_yy":
        return f"{day:02d}/{month:02d}/{year % 100:02d}"
    if label == "dmy_dash_yy":
        return f"{day:02d}-{month:02d}-{year % 100:02d}"
    if label == "dmy_mon_yy":
        return f"{day:02d}-{MONTHS[month - 1]}-{year % 100:02d}"
    raise ValueError(label)


def fmt_date(d: date, label: str) -> str:
    return fmt_parts(d.day, d.month, d.year, label)


def indian_group(n: int) -> str:
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.append(head[-2:])
        head = head[:-2]
    parts.append(head)
    return ",".join(reversed(parts)) + "," + tail


def fmt_hundredths(v: int, decimals: bool) -> str:
    """`v` is the value times 100. Whole numbers print without a point unless asked."""
    sign = "-" if v < 0 else ""
    v = abs(v)
    if decimals or v % 100:
        return f"{sign}{v // 100}.{v % 100:02d}"
    return f"{sign}{v // 100}"


# ---------------------------------------------------------------- columns and tape
@dataclass
class Column:
    role: str
    header: str
    type: str  # id, code, category, date, amount, integer, decimal, boolean, text, free_text
    truth: dict
    header_kind: str = "plain"
    protected: bool = False
    leakage_suspect: bool = False
    stored: str = "text"  # XLSX storage of clean cells: text, number or date
    date_fmt: str | None = None  # the format clean cells are written in
    decimals: bool = False
    undecidable: bool = False

    @property
    def pii_class(self) -> str | None:
        if self.truth["kind"] in ("pii", "quasi"):
            return self.truth["class"]
        return None


@dataclass
class Tape:
    name: str
    columns: list[Column]
    as_of: date
    cells: list[list[str]] = field(default_factory=list)
    tags: list[list[str | None]] = field(default_factory=list)
    dates: dict[int, list[date | None]] = field(default_factory=dict)
    fmts: dict[int, list[str | None]] = field(default_factory=dict)
    nums: dict[int, list[int | None]] = field(default_factory=dict)
    keys: dict[str, list[str | None]] = field(default_factory=dict)
    stored: dict[tuple[int, int], str] = field(default_factory=dict)
    spans: list[dict] = field(default_factory=list)
    groups: list[dict] = field(default_factory=list)
    scenarios: list[dict] = field(default_factory=list)
    protected_rows: set[int] = field(default_factory=set)
    protected_cells: set[tuple[int, int]] = field(default_factory=set)
    total_rows: dict[int, str] = field(default_factory=dict)  # row index -> variant
    ragged: dict[int, str] = field(default_factory=dict)  # row index -> short or long
    gap_months: tuple[tuple[int, int], ...] = ()
    outcome_role: str | None = None
    outcome_meaning: str | None = None
    manifest_as_of: date | None = None  # when the manifest tells the engine another date
    shared_mobiles: set[str] = field(default_factory=set)
    copies: dict[int, int] = field(default_factory=dict)  # copied row -> its source row
    notes: list[str] = field(default_factory=list)
    # layout
    fmt: str = "csv"
    encoding: str = "utf-8"
    bom: bool = False
    delimiter: str = ","
    preamble: list[list[str]] = field(default_factory=list)
    merges: list[tuple[int, int, int, int, str]] = field(default_factory=list)
    sheet_name: str = "loan_tape"
    other_sheets: list[tuple[str, list[list[str]]]] = field(default_factory=list)

    def col(self, role: str) -> int:
        for i, c in enumerate(self.columns):
            if c.role == role:
                return i
        raise KeyError(role)

    def has(self, role: str) -> bool:
        return any(c.role == role for c in self.columns)

    @property
    def header_row(self) -> int:
        return len(self.preamble) + 1

    @property
    def data_start_row(self) -> int:
        return self.header_row + 1

    def source_row(self, index: int) -> int:
        return self.data_start_row + index

    def put(
        self,
        r: int,
        c: int,
        text: str,
        tag: str | None,
        *,
        day: date | None = None,
        fmt: str | None = None,
        num: int | None = None,
    ) -> None:
        """Overwrite one cell and the generator's record of it."""
        self.cells[r][c] = text
        self.tags[r][c] = tag
        if c in self.dates:
            self.dates[c][r] = day
            self.fmts[c][r] = fmt
        if c in self.nums:
            self.nums[c][r] = num
        role = self.columns[c].role
        if role in self.keys:
            self.keys[role][r] = None
