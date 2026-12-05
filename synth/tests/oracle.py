# SPDX-License-Identifier: Apache-2.0
"""An independent reader and recounter for generated fixtures.

Nothing here imports the generator. Files are re-read with the standard library and
recounted from simple rules. Tests compare these recounts with the manifest.
"""

import copy
import csv
import io
import json
import math
import re
import zipfile
from datetime import date, timedelta
from pathlib import Path
from xml.etree import ElementTree

# ---------------------------------------------------------------- Verhoeff, typed tables
_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def verhoeff_valid(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


# ---------------------------------------------------------------- shapes
NULL_MARKERS = {"na", "-", "null"}
PAN_RE = re.compile(r"[A-Za-z]{3}[ABCFGHJLPTabcfghjlpt][A-Za-z][0-9]{4}[A-Za-z]")
AADHAAR_RE = re.compile(r"[2-9][0-9]{3}[ -]?[0-9]{4}[ -]?[0-9]{4}")
MOBILE_BODY = (
    r"[6-9](?:[0-9]{9}|[0-9]{4}[ .-][0-9]{5}|[0-9]{2}[ .-][0-9]{3}[ .-][0-9]{4}"
    r"|[0-9]{3}[ .-][0-9]{3}[ .-][0-9]{3})"
)
MOBILE_RE = re.compile(r"(?:\(\+91\)[ -]?|\+91[ -]?|91[ -]?|0[ -]?)?" + MOBILE_BODY)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
IFSC_RE = re.compile(r"[A-Za-z]{4}0[A-Za-z0-9]{6}")
PIN_RE = re.compile(r"[1-9][0-9]{5}")
SCI_RE = re.compile(r"[0-9](?:\.[0-9]+)?E\+[0-9]{2}")
RESERVED_EMAIL_SUFFIXES = (
    "example.com",
    "example.org",
    "example.net",
    ".test",
    ".invalid",
    ".example",
)

# Text scanners. A digit run must not touch another digit on either side.
TEXT_MOBILE_RE = re.compile(
    r"(?<![0-9A-Za-z])(?:\(\+91\)[ -]?|\+91[ -]?|91[ -]?|0[ -]?)?"
    + MOBILE_BODY
    + r"(?![0-9A-Za-z])"
)
TEXT_MOBILE_PLUS_RE = re.compile(r"(?:\(\+91\)[ -]?|\+91[ -]?)" + MOBILE_BODY + r"(?![0-9A-Za-z])")
TEXT_PAN_RE = re.compile(r"(?<![0-9A-Za-z])" + PAN_RE.pattern + r"(?![0-9A-Za-z])")
TEXT_AADHAAR_RE = re.compile(r"(?<![0-9A-Za-z])" + AADHAAR_RE.pattern + r"(?![0-9A-Za-z])")
TEXT_EMAIL_RE = re.compile(r"(?<![0-9A-Za-z])" + EMAIL_RE.pattern + r"(?![0-9A-Za-z])")
TEXT_IFSC_RE = re.compile(r"(?<![0-9A-Za-z])" + IFSC_RE.pattern + r"(?![0-9A-Za-z])")
CLASS_FULL = {
    "pan": PAN_RE,
    "aadhaar": AADHAAR_RE,
    "mobile": MOBILE_RE,
    "email": EMAIL_RE,
    "ifsc": IFSC_RE,
}
CLASS_TEXT = {
    "pan": TEXT_PAN_RE,
    "aadhaar": TEXT_AADHAAR_RE,
    "mobile": TEXT_MOBILE_RE,
    "email": TEXT_EMAIL_RE,
    "ifsc": TEXT_IFSC_RE,
}


def is_missing(cell: str) -> bool:
    t = cell.strip()
    return t == "" or t.lower() in NULL_MARKERS


def is_marker(cell: str) -> bool:
    return cell.strip().lower() in NULL_MARKERS


def norm_mobile(cell: str) -> str | None:
    """Ten digits when the cell is a valid Indian mobile in any accepted format."""
    t = cell.strip()
    if not MOBILE_RE.fullmatch(t):
        return None
    digits = re.sub(r"[^0-9]", "", t)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if len(digits) == 10 else None


def aadhaar_valid(cell: str) -> bool:
    t = cell.strip()
    if not AADHAAR_RE.fullmatch(t):
        return False
    return verhoeff_valid(re.sub(r"[^0-9]", "", t))


def account_valid(cell: str) -> bool:
    return re.fullmatch(r"[0-9]{9,18}", re.sub(r"[ -]", "", cell.strip())) is not None


# ---------------------------------------------------------------- dates and numbers
_MON = {
    m: i + 1
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    )
}
_DATE_FORMATS = (
    ("dmy_dash", re.compile(r"(\d{1,2})-(\d{1,2})-(\d{4})"), "dmy"),
    ("dmy_slash", re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})"), "dmy"),
    ("dmy_slash_yy", re.compile(r"(\d{1,2})/(\d{1,2})/(\d{2})"), "dmy"),
    ("dmy_dash_yy", re.compile(r"(\d{1,2})-(\d{1,2})-(\d{2})"), "dmy"),
    ("iso", re.compile(r"(\d{4})-(\d{2})-(\d{2})"), "ymd"),
    ("dmy_mon", re.compile(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})"), "dby"),
    ("dmy_mon_yy", re.compile(r"(\d{1,2})-([A-Za-z]{3})-(\d{2})"), "dby"),
    ("dmy_dot", re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})"), "dmy"),
)
NUMERIC_DMY = {"dmy_dash", "dmy_slash", "dmy_slash_yy", "dmy_dash_yy", "dmy_dot"}
TWO_DIGIT_YEAR = {"dmy_slash_yy", "dmy_dash_yy", "dmy_mon_yy"}


def parse_date(cell: str, as_of: date, birth: bool = False) -> tuple[date, str] | None:
    """Day first. A two-digit year lands in the 60 years up to the as-of year, else the next 39."""
    t = cell.strip()
    for label, pattern, order in _DATE_FORMATS:
        m = pattern.fullmatch(t)
        if not m:
            continue
        a, b, c = m.groups()
        if order == "ymd":
            y, mo, d = int(a), int(b), int(c)
        elif order == "dby":
            if b.lower() not in _MON:
                return None
            d, mo, y = int(a), _MON[b.lower()], int(c)
        else:
            d, mo, y = int(a), int(b), int(c)
        if len(c) == 2 and order != "ymd":
            y = 2000 + y if 2000 + y <= as_of.year + (0 if birth else 39) else 1900 + y
        try:
            return date(y, mo, d), label
        except ValueError:
            return None
    return None


def month_first_only(cell: str) -> bool:
    """A numeric date that is real only when read month first."""
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", cell.strip())
    return bool(m) and int(m.group(2)) > 12 and 1 <= int(m.group(1)) <= 12


_PLAIN_NUM = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?")
_INDIAN = re.compile(r"[+-]?[0-9]{1,2}(?:,[0-9]{2})*,[0-9]{3}(?:\.[0-9]+)?")
_WESTERN = re.compile(r"[+-]?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?")


def parse_number(cell: str) -> float | None:
    t = cell.strip()
    if _PLAIN_NUM.fullmatch(t):
        return float(t)
    if _INDIAN.fullmatch(t) or _WESTERN.fullmatch(t):
        return float(t.replace(",", ""))
    return None


def has_grouping(cell: str) -> bool:
    t = cell.strip()
    return bool(_INDIAN.fullmatch(t) or _WESTERN.fullmatch(t))


def log_outliers(values: dict[int, float], k: float = 3.5) -> set[int]:
    """Row keys whose log is more than k robust deviations from the median."""
    logs = {row: math.log(v) for row, v in values.items() if v > 0}
    if len(logs) < 30:
        return set()
    ordered = sorted(logs.values())

    def median(xs: list[float]) -> float:
        n = len(xs)
        return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2

    med = median(ordered)
    mad = median(sorted(abs(x - med) for x in ordered))
    spread = 1.4826 * mad
    if spread == 0:
        return set()
    return {row for row, x in logs.items() if abs(x - med) > k * spread}


# ---------------------------------------------------------------- reading files
class Sheet:
    """Rows of text cells, with the stored kind of each cell (t text, n number, d date)."""

    def __init__(self, rows: list[list[str]], kinds: list[list[str]] | None, merged: list[str]):
        self.rows = rows
        self.kinds = kinds
        self.merged = merged


def sniff_csv(raw: bytes) -> tuple[str, bool, str]:
    """Encoding, BOM flag and delimiter, found from the bytes alone."""
    bom = raw.startswith(b"\xef\xbb\xbf")
    body = raw[3:] if bom else raw
    try:
        text = body.decode("utf-8")
        encoding = "utf-8"
    except UnicodeDecodeError:
        text = body.decode("cp1252")
        encoding = "windows-1252"
    first = text.split("\n", 1)[0]
    delimiter = max(",;\t|", key=first.count)
    return encoding, bom, delimiter


def read_csv(path: Path) -> tuple[Sheet, str, bool, str]:
    raw = path.read_bytes()
    encoding, bom, delimiter = sniff_csv(raw)
    body = raw[3:] if bom else raw
    text = body.decode("utf-8" if encoding == "utf-8" else "cp1252")
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
    return Sheet(rows, None, []), encoding, bom, delimiter


_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _col_index(ref: str) -> int:
    n = 0
    for ch in ref:
        if ch.isalpha():
            n = n * 26 + (ord(ch.upper()) - 64)
    return n - 1


def read_xlsx(path: Path) -> dict[str, Sheet]:
    """Every worksheet, in workbook order. Our own files only, so the XML parser is safe here."""
    out: dict[str, Sheet] = {}
    with zipfile.ZipFile(path) as z:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ElementTree.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root.findall("m:si", _NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{_NS['m']}}}t")))
        styles = ElementTree.fromstring(z.read("xl/styles.xml"))
        date_styles = set()
        xfs = styles.find("m:cellXfs", _NS)
        for i, xf in enumerate(xfs.findall("m:xf", _NS) if xfs is not None else []):
            num_fmt = int(xf.get("numFmtId", "0"))
            if 14 <= num_fmt <= 22 or num_fmt >= 164:
                date_styles.add(i)
        book = ElementTree.fromstring(z.read("xl/workbook.xml"))
        rels = ElementTree.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        targets = {r.get("Id"): r.get("Target") for r in rels}
        for sheet in book.find("m:sheets", _NS):
            root = ElementTree.fromstring(z.read("xl/" + targets[sheet.get(_REL)]))
            rows: list[list[str]] = []
            kinds: list[list[str]] = []
            for row in root.find("m:sheetData", _NS):
                r = int(row.get("r")) - 1
                while len(rows) <= r:
                    rows.append([])
                    kinds.append([])
                for c in row:
                    ci = _col_index(c.get("r"))
                    while len(rows[r]) <= ci:
                        rows[r].append("")
                        kinds[r].append("")
                    v = c.find("m:v", _NS)
                    kind = c.get("t")
                    if kind == "s":
                        rows[r][ci], kinds[r][ci] = shared[int(v.text)], "t"
                    elif kind == "inlineStr":
                        text = "".join(t.text or "" for t in c.iter(f"{{{_NS['m']}}}t"))
                        rows[r][ci], kinds[r][ci] = text, "t"
                    elif v is None:
                        continue
                    elif int(c.get("s", "0")) in date_styles:
                        day = date(1899, 12, 30) + timedelta(days=int(float(v.text)))
                        rows[r][ci], kinds[r][ci] = day.isoformat(), "d"
                    else:
                        num = float(v.text)
                        text = str(int(num)) if num == int(num) else repr(num)
                        rows[r][ci], kinds[r][ci] = text, "n"
            width = max((len(r) for r in rows), default=0)
            for r, k in zip(rows, kinds, strict=True):
                r.extend([""] * (width - len(r)))
                k.extend([""] * (width - len(k)))
            merged = [m.get("ref") for m in root.iter(f"{{{_NS['m']}}}mergeCell")]
            out[sheet.get("name")] = Sheet(rows, kinds, merged)
    return out


def load_manifest(data_file: Path) -> dict:
    return json.loads(data_file.with_name(data_file.stem + ".manifest.json").read_text("utf-8"))


def load_side(data_file: Path, suffix: str) -> list[dict]:
    path = data_file.with_name(data_file.stem + suffix)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line]


# ---------------------------------------------------------------- recount by simple rules
BOOLEAN_TOKENS = {"y", "n", "yes", "no", "true", "false", "0", "1"}
TOTAL_WORDS = {"total", "totals", "grand total", "sub total", "subtotal", "sum", "count"}
AS_OF_ROLES = {
    "last_payment_date",
    "disbursal_date",
    "sanction_date",
    "date_of_birth",
    "write_off_date",
    "closure_date",
}
FRESH_ROLES = ("last_payment_date", "disbursal_date", "sanction_date")
CLASS_CHECKS = {
    "pan": ("VAL-020", lambda t: PAN_RE.fullmatch(t.strip()) is not None),
    "aadhaar": ("VAL-021", aadhaar_valid),
    "mobile": ("VAL-022", lambda t: norm_mobile(t) is not None),
    "email": ("VAL-023", lambda t: EMAIL_RE.fullmatch(t.strip()) is not None),
    "ifsc": ("VAL-024", lambda t: IFSC_RE.fullmatch(t.strip()) is not None),
    "bank_account": ("VAL-025", account_valid),
    "pin_code": ("VAL-026", lambda t: PIN_RE.fullmatch(t.strip()) is not None),
}


def header_unsafe(header: str, as_of: date) -> bool:
    h = header.strip()
    if not h:
        return False
    if len(h) > 64 or "@" in h or re.search(r"[0-9]{9,}", h):
        return True
    if parse_number(h) is not None or parse_date(h, as_of) is not None:
        return True
    return re.fullmatch(r"[A-Za-z]{5}[0-9]{4}[A-Za-z]", h) is not None


class Table:
    """Header and data rows of one fixture, cut by the row numbers the manifest states."""

    def __init__(self, sheet: Sheet, m: dict):
        f = m["file"]
        self.m = m
        self.first = f["data_start_row"]
        self.header = sheet.rows[f["header_row"] - 1]
        self.width = len(self.header)
        self.raw = sheet.rows[self.first - 1 :]
        self.kinds = sheet.kinds[self.first - 1 :] if sheet.kinds else None
        self.rows = [(r + [""] * self.width)[: self.width] for r in self.raw]
        self.as_of = date.fromisoformat(f["as_of_date"])
        self.cols = {c["position"]: c for c in m["columns"]}
        # The zero-based data index of each row held here. Every data row, to begin with.
        self.kept = list(range(len(self.rows)))

    def without_total_rows(self) -> "Table":
        """The same table with the total rows left out (spec decision D29).

        The rule, stated here on its own: a row is a total row if the manifest lists it
        under `structure.total_rows`. Such a row stays in the file. No row-level or
        cell-level check counts it, in its count, its denominator or its rows.
        """
        totals = {entry["source_row"] for entry in self.m["structure"]["total_rows"]}
        keep = [k for k, index in enumerate(self.kept) if self.first + index not in totals]
        made = copy.copy(self)
        made.raw = [self.raw[k] for k in keep]
        made.rows = [self.rows[k] for k in keep]
        made.kinds = [self.kinds[k] for k in keep] if self.kinds is not None else None
        made.kept = [self.kept[k] for k in keep]
        return made

    def column(self, position: int) -> list[str]:
        return [r[position - 1] for r in self.rows]

    def by_role(self, role: str) -> int | None:
        for c in self.m["columns"]:
            if c["role"] == role:
                return c["position"]
        return None

    def src(self, index: int) -> int:
        return self.first + self.kept[index]


def recount(sheet: Sheet, m: dict, other_sheets: int = 0) -> dict:
    """{(check id, sorted positions): (set of source rows, or a count, and the denominator)}."""
    t = Table(sheet, m)
    n = len(t.rows)
    out: dict[tuple[str, tuple[int, ...]], tuple[set[int] | int, int]] = {}
    as_of = t.as_of

    # ---- structure
    headers = [h.strip() for h in t.header]
    seen: set[str] = set()
    dup = 0
    for h in headers:
        if h and h.lower() in seen:
            dup += 1
        seen.add(h.lower())
    empty = sum(1 for p in range(1, t.width + 1) if all(is_missing(x) for x in t.column(p)))
    out[("STR-001", ())] = (sum(1 for h in headers if h == ""), t.width)
    out[("STR-002", ())] = (dup, t.width)
    out[("STR-003", ())] = (empty, t.width)
    filled = sorted(sum(1 for x in r if x.strip()) for r in t.rows)
    usual = filled[len(filled) // 2] if filled else 0
    totals = set()
    for i in range(max(0, n - 5), n):
        row = t.rows[i]
        words = [x.strip().lower() for x in row]
        if any(w in TOTAL_WORDS or w.startswith("total") for w in words):
            totals.add(t.src(i))
            continue
        if sum(1 for x in row if x.strip()) * 2 > usual:
            continue
        for p in range(1, t.width + 1):
            value = parse_number(row[p - 1])
            if value is None or value == 0:
                continue
            above = [parse_number(x) for x in t.column(p)[:i]]
            if abs(sum(v for v in above if v is not None) - value) <= 0.5:
                totals.add(t.src(i))
                break
    out[("STR-004", ())] = (totals, n)
    preamble = sum(
        1 for r in sheet.rows[: m["file"]["header_row"] - 1] if any(x.strip() for x in r)
    )
    out[("STR-005", ())] = (preamble + len(sheet.merged), 1)
    out[("STR-006", ())] = (other_sheets, 1)
    out[("STR-008", ())] = (sum(1 for h in headers if header_unsafe(h, as_of)), 1)

    # ---- from here on every count is by row or by cell, so the total rows are left out.
    # STR-004 above is the check that reports them. The header and column counts above
    # are about the file, and read every data row.
    t = t.without_total_rows()
    n = len(t.rows)
    ragged = {t.src(i) for i, r in enumerate(t.raw) if len(r) != t.width}
    out[("STR-007", ())] = (ragged if sheet.kinds is None else set(), n)

    parsed_dates: dict[int, dict[int, date]] = {}
    parsed_nums: dict[int, dict[int, float]] = {}
    for p, col in t.cols.items():
        cells = t.column(p)
        missing = {i for i, x in enumerate(cells) if is_missing(x)}
        present = n - len(missing)
        out[("CMP-001", (p,))] = ({t.src(i) for i in missing}, n)
        out[("CMP-002", (p,))] = ({t.src(i) for i, x in enumerate(cells) if is_marker(x)}, n)
        cls = col["truth"].get("class")
        if col["truth"]["kind"] in ("pii", "quasi") and cls in CLASS_CHECKS:
            check, valid = CLASS_CHECKS[cls]
            bad = {t.src(i) for i, x in enumerate(cells) if i not in missing and not valid(x)}
            out[(check, (p,))] = (bad, present)
        if col["type"] in ("id", "code"):
            sci = {t.src(i) for i, x in enumerate(cells) if SCI_RE.fullmatch(x.strip())}
            if t.kinds is not None:
                for i, x in enumerate(cells):
                    if t.kinds[i][p - 1] == "n" and len(x.strip()) >= 12:
                        sci.add(t.src(i))
            out[("EXD-001", (p,))] = (sci, present)
            lengths: dict[int, int] = {}
            for i, x in enumerate(cells):
                if i not in missing:
                    lengths[len(x.strip())] = lengths.get(len(x.strip()), 0) + 1
            if lengths:
                modal, modal_count = max(lengths.items(), key=lambda kv: (kv[1], kv[0]))
                if modal_count * 10 >= present * 9:
                    short = {
                        t.src(i)
                        for i, x in enumerate(cells)
                        if i not in missing
                        and x.strip().isdigit()
                        and modal - 3 <= len(x.strip()) < modal
                    }
                    out[("EXD-002", (p,))] = (short, present)
            if cls == "bank_account":
                long_cells = [
                    i for i, x in enumerate(cells) if x.strip().isdigit() and len(x.strip()) >= 16
                ]
                zero_tail = [i for i in long_cells if cells[i].strip()[15:].strip("0") == ""]
                one_over = [i for i in long_cells if len(cells[i].strip()) == 16]
                one_over_zero = [i for i in zero_tail if len(cells[i].strip()) == 16]
                # One 16-digit number in ten ends in 0 by chance. Those count only when
                # three in ten of the column's 16-digit cells do. A longer zero tail always counts.
                share_met = bool(one_over) and 10 * len(one_over_zero) >= 3 * len(one_over)
                cut = {t.src(i) for i in zero_tail if len(cells[i].strip()) > 16 or share_met}
                out[("EXD-003", (p,))] = (cut, len(long_cells))
        if col["type"] == "date":
            birth = col["role"] == "date_of_birth"
            got = {}
            labels = {}
            for i, x in enumerate(cells):
                if i in missing:
                    continue
                hit = parse_date(x, as_of, birth)
                if hit:
                    got[i], labels[i] = hit
            parsed_dates[p] = got
            bad = {t.src(i) for i in range(n) if i not in missing and i not in got}
            out[("VAL-001", (p,))] = (bad, present)
            out[("VAL-002", (p,))] = (bad, present)
            counts: dict[str, int] = {}
            for label in labels.values():
                counts[label] = counts.get(label, 0) + 1
            top = max(counts, key=counts.get) if counts else None
            out[("VAL-004", (p,))] = ({t.src(i) for i, v in labels.items() if v != top}, len(got))
            doubt = {i for i, v in labels.items() if v in TWO_DIGIT_YEAR}
            if any(
                i not in missing and i not in got and month_first_only(cells[i]) for i in range(n)
            ):
                doubt |= {i for i, v in labels.items() if v in NUMERIC_DMY}
            out[("VAL-005", (p,))] = ({t.src(i) for i in doubt}, len(got))
            if col["role"] in AS_OF_ROLES:
                out[("TIM-002", (p,))] = ({t.src(i) for i, d in got.items() if d > as_of}, len(got))
        if col["type"] in ("amount", "integer", "decimal"):
            got = {}
            for i, x in enumerate(cells):
                if i not in missing:
                    v = parse_number(x)
                    if v is not None:
                        got[i] = v
            parsed_nums[p] = got
            bad = {t.src(i) for i in range(n) if i not in missing and i not in got}
            out[("VAL-001", (p,))] = (bad, present)
            out[("VAL-003", (p,))] = (bad, present)
            role = col["role"]
            if role == "interest_rate":
                out[("VAL-010", (p,))] = (
                    {t.src(i) for i, v in got.items() if v < 0 or v > 60},
                    len(got),
                )
            if role == "tenure_months":
                out[("VAL-011", (p,))] = ({t.src(i) for i, v in got.items() if v <= 0}, len(got))
            if role == "dpd":
                out[("VAL-012", (p,))] = ({t.src(i) for i, v in got.items() if v < 0}, len(got))
            if role == "outstanding_principal":
                out[("VAL-013", (p,))] = ({t.src(i) for i, v in got.items() if v < 0}, len(got))
            if col["type"] == "amount":
                commas = {t.src(i) for i in got if has_grouping(cells[i])}
                out[("EXD-004", (p,))] = (commas, present)
                far = log_outliers(got)
                positive = sum(1 for v in got.values() if v > 0)
                out[("OUT-001", (p,))] = ({t.src(i) for i in far}, positive)
        if col["type"] == "boolean":
            odd = {
                t.src(i)
                for i, x in enumerate(cells)
                if i not in missing and x.strip().lower() not in BOOLEAN_TOKENS
            }
            out[("VAL-001", (p,))] = (odd, present)

    # ---- rows
    seen_rows: set[tuple] = set()
    copies = set()
    for i, r in enumerate(t.rows):
        key = tuple(x.strip() for x in r)
        if key in seen_rows:
            copies.add(t.src(i))
        seen_rows.add(key)
    out[("UNQ-001", ())] = (copies, n)
    loan = t.by_role("loan_id")
    if loan:
        seen_keys: set[str] = set()
        repeats = set()
        with_key = 0
        for i, x in enumerate(t.column(loan)):
            if is_missing(x):
                continue
            with_key += 1
            key = x.strip().upper()
            if key in seen_keys:
                repeats.add(t.src(i))
            seen_keys.add(key)
        out[("UNQ-002", (loan,))] = (repeats, with_key)
    mobile, customer = t.by_role("mobile"), t.by_role("customer_id")
    if loan and mobile and customer:
        holders: dict[str, set[str]] = {}
        pairs = []
        for i, (mob, cust) in enumerate(zip(t.column(mobile), t.column(customer), strict=True)):
            digits = norm_mobile(mob)
            if digits is None or is_missing(cust):
                continue
            pairs.append((i, digits))
            holders.setdefault(digits, set()).add(cust.strip())
        shared = {t.src(i) for i, digits in pairs if len(holders[digits]) > 1}
        out[("UNQ-003", tuple(sorted((mobile, customer))))] = (shared, len(pairs))
    for check, first, second, strict in (
        ("CON-001", "sanction_date", "disbursal_date", True),
        ("CON-002", "disbursal_date", "maturity_date", False),
    ):
        a, b = t.by_role(first), t.by_role(second)
        if a and b:
            both = [i for i in parsed_dates[a] if i in parsed_dates[b]]
            bad = {
                t.src(i)
                for i in both
                if parsed_dates[a][i] > parsed_dates[b][i]
                or (not strict and parsed_dates[a][i] == parsed_dates[b][i])
            }
            out[(check, tuple(sorted((a, b))))] = (bad, len(both))
    a, b = t.by_role("disbursed_amount"), t.by_role("sanctioned_amount")
    if a and b:
        both = [i for i in parsed_nums[a] if i in parsed_nums[b]]
        bad = {t.src(i) for i in both if parsed_nums[a][i] > parsed_nums[b][i]}
        out[("CON-003", tuple(sorted((a, b))))] = (bad, len(both))

    # ---- file
    fresh = [p for p in (t.by_role(r) for r in FRESH_ROLES) if p]
    latest = max((d for p in fresh for d in parsed_dates[p].values()), default=None)
    if latest is not None:
        lag = (as_of - latest).days
        out[("TIM-001", tuple(sorted(fresh)))] = (0 if 0 <= lag <= 45 else 1, 1)
    disbursal = t.by_role("disbursal_date")
    if disbursal and parsed_dates[disbursal]:
        months = {(d.year, d.month) for d in parsed_dates[disbursal].values()}
        lo, hi = min(months), max(months)
        span = (hi[0] - lo[0]) * 12 + hi[1] - lo[1] + 1
        out[("TIM-003", (disbursal,))] = (span - len(months), span)
    outcome = m["file"]["outcome"]
    if outcome:
        p = outcome["position"]
        cells = t.column(p)
        out[("CMP-003", (p,))] = ({t.src(i) for i, x in enumerate(cells) if is_missing(x)}, n)
        classes = {x.strip().lower() for x in cells if not is_missing(x)}
        out[("VAL-030", (p,))] = (0 if len(classes) == 2 else 1, 1)
    return out


def manifest_rows(data_file: Path, m: dict) -> dict:
    """{(check id, sorted positions): set of source rows, or a count} from the defects list."""
    side = {rec["key"]: rec["rows"] for rec in load_side(data_file, ".rows.jsonl")}
    out: dict[tuple[str, tuple[int, ...]], set[int] | int] = {}
    for d in m["defects"]:
        key = (d["check_id"], tuple(sorted(d["positions"])))
        if d["rows"] is None:
            out[key] = out.get(key, 0) + d["count"]
        else:
            rows = d["rows"]["values"] if d["rows"]["kind"] == "list" else side[d["rows"]["key"]]
            assert len(rows) == d["count"]
            out.setdefault(key, set()).update(rows)
    return out


# ---------------------------------------------------------------- PII format variants
def classify(cls: str, cell: str, kind: str = "") -> tuple[str, str]:
    """(group, variant) for one non-missing cell: variants, damaged or invalid."""
    t = cell.strip()
    if kind == "n":
        return "damaged", "numeric_stored"
    if SCI_RE.fullmatch(t):
        return "damaged", "sci_notation"
    if re.fullmatch(r"[0-9]+\.0+", t):
        return "damaged", "float_suffix"
    if cls == "pan" and PAN_RE.fullmatch(t):
        if cell == t.upper():
            return "variants", "upper"
        if cell == t.lower():
            return "variants", "lower"
        if cell == t.lower() + " ":
            return "variants", "lower_trailing_space"
        if cell == " " + t.upper():
            return "variants", "upper_leading_space"
    if cls == "aadhaar" and aadhaar_valid(t):
        if t.isdigit():
            return "variants", "solid"
        return "variants", "spaced_4_4_4" if " " in t else "hyphen_4_4_4"
    if cls == "mobile" and norm_mobile(t):
        for name, pattern in (
            ("plain", r"[6-9]\d{9}"),
            ("plus91", r"\+91\d{10}"),
            ("plus91_space", r"\+91 \d{10}"),
            ("plus91_hyphen", r"\+91-\d{10}"),
            ("paren_plus91", r"\(\+91\) \d{10}"),
            ("prefix_91", r"91\d{10}"),
            ("prefix_0", r"0\d{10}"),
            ("split_5_5", r"\d{5} \d{5}"),
            ("split_3_3_4", r"\d{3}-\d{3}-\d{4}"),
            ("split_4_3_3", r"\d{4}\.\d{3}\.\d{3}"),
        ):
            if re.fullmatch(pattern, t):
                return "variants", name
    if cls == "email" and EMAIL_RE.fullmatch(t):
        if t == t.lower():
            return "variants", "lower"
        return "variants", "upper" if t == t.upper() else "mixed_case"
    if cls == "ifsc" and IFSC_RE.fullmatch(t):
        return "variants", "upper" if t == t.upper() else "lower"
    if cls == "bank_account" and account_valid(t):
        if " " in t:
            return "variants", "spaced"
        return "variants", "leading_zeros" if t.startswith("0") else "solid"
    if cls == "pin_code" and PIN_RE.fullmatch(t):
        return "variants", "six_digits"
    return "invalid", ""


# ---------------------------------------------------------------- inference by shape alone
# Nothing below reads the manifest's column truth. A column is judged by its cells only.
FIXED_AS_OF = date(2026, 10, 31)
GENDER_WORDS = {
    "m": "class_m",
    "male": "class_m",
    "f": "class_f",
    "female": "class_f",
    "t": "class_other",
    "transgender": "class_other",
    "others": "class_other",
}
HONORIFICS = {"mr", "mrs", "ms", "shri", "smt", "kum", "mx"}
_ID_NOISE = re.compile(r"[ +()\-]")


def _share(cells: list[str], test) -> float:
    return sum(1 for x in cells if test(x)) / len(cells) if cells else 0.0


def _modal_length(texts: list[str]) -> tuple[int, float]:
    counts: dict[int, int] = {}
    for x in texts:
        counts[len(x)] = counts.get(len(x), 0) + 1
    modal = max(counts, key=lambda k: (counts[k], k))
    return modal, counts[modal] / len(texts)


def infer_type(cells: list[str]) -> str:
    """One of boolean, date, id, integer, decimal, amount, text, empty. From the cells alone."""
    present = [x.strip() for x in cells if not is_missing(x)]
    if not present:
        return "empty"
    # A flag column holds tokens and at most a few stray values. A count column that is mostly
    # zero (days past due) holds many different other values, so it is not a flag.
    strays = {x.lower() for x in present} - BOOLEAN_TOKENS
    if _share(present, lambda x: x.lower() in BOOLEAN_TOKENS) >= 0.9 and len(strays) <= 5:
        return "boolean"
    if _share(present, lambda x: parse_date(x, FIXED_AS_OF) is not None) >= 0.8:
        return "date"
    digits = [_ID_NOISE.sub("", x) for x in present]
    digit_like = [d for d in digits if d.isdigit()]
    if len(digit_like) >= 0.8 * len(present):
        ordered = sorted(len(d) for d in digit_like)
        modal, share = _modal_length(digit_like)
        if ordered[len(ordered) // 2] >= 9 or (share >= 0.9 and modal >= 4):
            return "id"
    numbers = [v for v in (parse_number(x) for x in present) if v is not None]
    if len(numbers) >= 0.8 * len(present):
        ordered = sorted(abs(v) for v in numbers)
        if any(has_grouping(x) for x in present) or ordered[len(ordered) // 2] >= 2000:
            return "amount"
        return "decimal" if _share(present, lambda x: "." in x) >= 0.5 else "integer"

    def code_like(x: str) -> bool:
        return (
            re.fullmatch(r"[A-Za-z0-9]+", x) is not None
            and sum(ch.isdigit() for ch in x) >= 3
            and any(ch.isalpha() for ch in x)
        )

    return "id" if _share(present, code_like) >= 0.8 else "text"


def infer_class(cells: list[str]) -> str | None:
    """A PII or quasi class the cells show by shape and validator, or None. Names cannot be told."""
    present = [x.strip() for x in cells if not is_missing(x)]
    if len(present) < 20:
        return None
    if _share(present, lambda x: PAN_RE.fullmatch(x) is not None) >= 0.8:
        return "pan"
    if _share(present, lambda x: EMAIL_RE.fullmatch(x) is not None) >= 0.8:
        return "email"
    if _share(present, lambda x: IFSC_RE.fullmatch(x) is not None) >= 0.8:
        return "ifsc"
    if _share(present, lambda x: PIN_RE.fullmatch(x) is not None) >= 0.8:
        return "pin_code"
    if _share(present, lambda x: GENDER_WORDS.get(x.lower()) is not None) >= 0.95:
        return "gender"
    shaped = [x for x in present if AADHAAR_RE.fullmatch(x)]
    if len(shaped) >= 0.8 * len(present) and _share(shaped, aadhaar_valid) >= 0.9:
        return "aadhaar"
    mobiles = [m for m in (norm_mobile(x) for x in present) if m]
    if len(mobiles) >= 0.8 * len(present):
        # A real mobile column spreads over the leading digits. A sequential id series does not.
        spread = sum(1 for d in "6789" if _share(mobiles, lambda m, d=d: m[0] == d) >= 0.05)
        if spread >= 3:
            return "mobile"
    accounts = [re.sub(r"[ -]", "", x) for x in present if account_valid(x)]
    if len(accounts) >= 0.8 * len(present):
        lengths = [k for k in range(9, 19) if _share(accounts, lambda a, k=k: len(a) == k) >= 0.02]
        if len(lengths) >= 4:
            return "bank_account"
    dates = [d for d in (parse_date(x, FIXED_AS_OF, True) for x in present) if d]
    if len(dates) >= 0.8 * len(present) and _share(dates, lambda d: d[0].year <= 2006) >= 0.95:
        return "dob"
    has_digit = _share(present, lambda x: any(ch.isdigit() for ch in x))
    has_comma = _share(present, lambda x: "," in x)
    if (
        has_digit >= 0.7
        and has_comma >= 0.6
        and _share(present, lambda x: len(x.split()) >= 3) >= 0.7
    ):
        return "address"
    return None


def _indic(text: str) -> bool:
    return any(0x0900 <= ord(ch) < 0x2000 for ch in text)


def name_variant(cell: str) -> str:
    """Priority: script, accent, honorific, initials, upper case, title case. First match wins."""
    text = cell.strip()
    if _indic(text):
        return "non_ascii"
    if not text.isascii():
        return "latin_accent"
    tokens = text.split()
    if tokens[0].rstrip(".").lower() in HONORIFICS:
        return "with_honorific"
    if any(len(tok.rstrip(".")) == 1 for tok in tokens):
        return "initials"
    return "upper_case" if text == text.upper() else "title_case"


def address_variant(cell: str) -> str:
    """Priority: script, care of, upper case, line 2, with PIN, line 1, without PIN."""
    text = cell.strip()
    if _indic(text):
        return "non_ascii"
    if text.startswith("C/o "):
        return "care_of"
    if text == text.upper():
        return "upper_case"
    if re.search(r"[1-9][0-9]{5}$", text):
        return "line_2" if re.fullmatch(r"[^0-9,]+, [^0-9,]+ - [0-9]{6}", text) else "with_pin"
    return "line_1" if text.count(",") <= 1 else "without_pin"
