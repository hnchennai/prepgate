# SPDX-License-Identifier: Apache-2.0
"""The manifest: ground truth for one fixture file. Positions and counts only, never a value.

`compute` walks the generator's own record of the tape (tags and typed truth) and lists,
for every check, which rows fail and why. If a row fails a check that nothing planted, the
build stops: an accidental defect would make the manifest a false oracle.
"""

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

from prepgate_synth import __version__
from prepgate_synth.tape import NUMERIC_DMY, TWO_DIGIT_YEAR, GeneratorError, Tape

MANIFEST_VERSION = "1.0"
INLINE_ROWS_MAX = 1000
MAX_LAG_DAYS = 45
# A 16-digit zero tail counts when at least this share of the column's 16-digit cells end in 0.
TRUNCATION_16_MIN_SHARE_PERCENT = 30
CLASS_CHECK = {
    "pan": "VAL-020",
    "aadhaar": "VAL-021",
    "mobile": "VAL-022",
    "email": "VAL-023",
    "ifsc": "VAL-024",
    "bank_account": "VAL-025",
    "pin_code": "VAL-026",
}
AS_OF_ROLES = (
    "last_payment_date",
    "disbursal_date",
    "sanction_date",
    "date_of_birth",
    "write_off_date",
    "closure_date",
)
FRESH_ROLES = ("last_payment_date", "disbursal_date", "sanction_date")
DOMAIN = {
    "interest_rate": "VAL-010",
    "tenure_months": "VAL-011",
    "dpd": "VAL-012",
    "outstanding_principal": "VAL-013",
}
HEURISTIC = ("EXD-002", "EXD-003", "STR-004", "OUT-001")
UNITS = {
    "STR-001": "column",
    "STR-002": "column",
    "STR-003": "column",
    "STR-004": "row",
    "STR-005": "file",
    "STR-006": "file",
    "STR-007": "row",
    "STR-008": "file",
    "UNQ-001": "row",
    "UNQ-002": "row",
    "UNQ-003": "row",
    "CON-001": "row",
    "CON-002": "row",
    "CON-003": "row",
    "VAL-030": "column",
    "TIM-001": "column",
    "TIM-003": "column",
}


@dataclass
class Finding:
    check_id: str
    cols: tuple[int, ...]  # zero-based column indexes. Empty for a file-level check.
    rows: dict[int, str] | None  # row index -> variant. None when the check has no rows.
    denominator: int
    counts: dict[str, int] | None = None  # variant -> count, for checks without rows
    planted_col: int | None = None

    @property
    def count(self) -> int:
        if self.rows is not None:
            return len(self.rows)
        return sum(self.counts.values()) if self.counts else 0


def header_unsafe(header: str) -> bool:
    """A header that looks like data. The engine replaces it with a position name."""
    h = header.strip()
    if len(h) > 64 or "@" in h or re.search(r"[0-9]{9,}", h):
        return True
    if re.fullmatch(r"[+-]?[0-9][0-9,]*(\.[0-9]+)?", h):
        return True
    if re.fullmatch(r"[0-9]{1,4}[-/.][0-9A-Za-z]{1,3}[-/.][0-9]{2,4}", h):
        return True
    return re.fullmatch(r"[A-Za-z]{5}[0-9]{4}[A-Za-z]", h) is not None


def _accident(check: str, c: int) -> GeneratorError:
    return GeneratorError(f"accidental {check} failure in column {c + 1}")


def without_total_rows(tape: Tape) -> Tape:
    """The tape as the row and cell checks count it: every row but the total rows.

    Spec decision D29. A total row stays in the file and in `structure.total_rows`, and
    STR-004 reports it. No other row or cell count holds it, in its count, its
    denominator or its rows. Total rows are written at the foot, so the rows that are
    left keep their numbers.
    """
    kept = len(tape.cells) - len(tape.total_rows)
    if set(tape.total_rows) != set(range(kept, len(tape.cells))):
        raise GeneratorError("a total row is not at the foot of the tape")
    return replace(
        tape,
        cells=tape.cells[:kept],
        tags=tape.tags[:kept],
        dates={c: v[:kept] for c, v in tape.dates.items()},
        fmts={c: v[:kept] for c, v in tape.fmts.items()},
        nums={c: v[:kept] for c, v in tape.nums.items()},
        keys={role: v[:kept] for role, v in tape.keys.items()},
        ragged={r: v for r, v in tape.ragged.items() if r < kept},
    )


def compute(tape: Tape) -> list[Finding]:
    n = len(tape.cells)
    as_of = tape.manifest_as_of or tape.as_of
    out: list[Finding] = []
    tags_by_col = list(zip(*tape.tags, strict=True))
    headers = [c.header.strip() for c in tape.columns]

    # ---- structure
    width = len(tape.columns)
    blank = [c for c, h in enumerate(headers) if h == ""]
    seen_headers: set[str] = set()
    duplicate = []
    for c, h in enumerate(headers):
        if h and h.lower() in seen_headers:
            duplicate.append(c)
        seen_headers.add(h.lower())
    empty = [c for c in range(width) if all(t is not None and t[0] in "mk" for t in tags_by_col[c])]
    unsafe = [c for c, h in enumerate(headers) if h and header_unsafe(h)]
    merges_header = len(tape.merges)
    out.append(Finding("STR-001", (), None, width, {"blank_header": len(blank)}))
    out.append(Finding("STR-002", (), None, width, {"duplicate_header": len(duplicate)}))
    out.append(Finding("STR-003", (), None, width, {"empty_column": len(empty)}))
    out.append(Finding("STR-004", (), dict(tape.total_rows), n))
    layout = {}
    if tape.preamble:
        layout["preamble_row"] = len(tape.preamble)
    if merges_header:
        layout["merged_range_header"] = merges_header
    out.append(Finding("STR-005", (), None, 1, layout))
    others = len(tape.other_sheets)
    out.append(Finding("STR-006", (), None, 1, {"other_sheet": others} if others else {}))
    out.append(Finding("STR-008", (), None, 1, {"unsafe_header": len(unsafe)} if unsafe else {}))

    # From here on every count is by row or by cell, so the total rows are left out (D29).
    tape = without_total_rows(tape)
    n = len(tape.cells)
    tags_by_col = list(zip(*tape.tags, strict=True))
    ragged = {r: f"{v}_record" for r, v in tape.ragged.items()}
    out.append(Finding("STR-007", (), ragged, n))

    # ---- one pass per column
    for c, col in enumerate(tape.columns):
        tg = tags_by_col[c]
        missing = {r: t[2:] for r, t in enumerate(tg) if t is not None and t[0] in "mk"}
        markers = {r: v for r, v in missing.items() if tg[r][0] == "k"}
        non_missing = n - len(missing)
        out.append(Finding("CMP-001", (c,), missing, n))
        out.append(Finding("CMP-002", (c,), markers, n))
        cls = col.pii_class
        if cls in CLASS_CHECK:
            bad = {}
            for r, t in enumerate(tg):
                if t is None:
                    continue
                if t[0] == "x":
                    bad[r] = t[2:]
                elif t[0] == "d" and t != "d:numeric_stored":
                    bad[r] = "damaged_" + t[2:]
            out.append(Finding(CLASS_CHECK[cls], (c,), bad, non_missing))
        if col.type in ("id", "code"):
            sci = {}
            for r, t in enumerate(tg):
                if t == "d:sci_notation":
                    sci[r] = "text_scientific"
                elif t == "d:numeric_stored":
                    sci[r] = "numeric_stored"
            out.append(Finding("EXD-001", (c,), sci, non_missing))
            short = _lost_zeros(tape, c, tg, missing, non_missing)
            if short is not None:
                out.append(Finding("EXD-002", (c,), short, non_missing))
            if cls == "bank_account":
                out.append(_truncation(tape, c, tg, missing))
        if col.type == "date":
            out.extend(_dates(tape, c, tg, missing, non_missing, as_of))
        if col.type in ("amount", "integer", "decimal"):
            out.extend(_numbers(tape, c, tg, missing, non_missing))
        if col.type == "boolean":
            odd = {r: t[10:] for r, t in enumerate(tg) if t is not None and t[:10] == "f:VAL-001:"}
            out.append(Finding("VAL-001", (c,), odd, non_missing))

    out.extend(_row_checks(tape, n))
    out.extend(_file_checks(tape, n, as_of, tags_by_col))
    return out


def _lost_zeros(tape: Tape, c: int, tg: tuple, missing: dict, non_missing: int) -> dict | None:
    """EXD-002 applies when nine cells in ten share one length. Short all-digit cells count."""
    texts = {r: row[c].strip() for r, row in enumerate(tape.cells) if r not in missing}
    if not texts:
        return None
    lengths = Counter(len(t) for t in texts.values())
    modal, modal_count = max(lengths.items(), key=lambda kv: (kv[1], kv[0]))
    if modal_count * 10 < non_missing * 9:
        return None
    short = {}
    for r, text in texts.items():
        if modal - 3 <= len(text) < modal and text.isdigit():
            tag = tg[r] or ""
            if tag[:10] == "f:EXD-002:":
                short[r] = tag[10:]
            elif tag[:2] == "x:":
                short[r] = tag[2:]
            else:
                raise _accident("EXD-002", c)
    return short


def _truncation(tape: Tape, c: int, tg: tuple, missing: dict) -> Finding:
    """EXD-003. A zero tail in a cell of 17 or more digits always counts. A 16-digit cell
    that ends in 0 counts only when enough of the column's 16-digit cells do: one real
    16-digit number in ten ends in 0 by chance."""
    long_cells = 0
    sixteen = 0
    always: list[int] = []
    by_share: list[int] = []
    for r, row in enumerate(tape.cells):
        text = row[c].strip()
        if r in missing or len(text) < 16 or not text.isdigit():
            continue
        long_cells += 1
        zero_tail = set(text[15:]) == {"0"}
        if len(text) == 16:
            sixteen += 1
            if zero_tail:
                by_share.append(r)
        elif zero_tail:
            always.append(r)
    if len(by_share) * 100 < TRUNCATION_16_MIN_SHARE_PERCENT * sixteen:
        by_share = []
    rows = {}
    for r in (*always, *by_share):
        tag = tg[r] or ""
        if tag[:10] != "f:EXD-003:":
            raise _accident("EXD-003", c)
        rows[r] = tag[10:]
    if sum(1 for t in tg if t is not None and t[:10] == "f:EXD-003:") != len(rows):
        raise GeneratorError(f"a planted truncation in column {c + 1} is not counted")
    return Finding("EXD-003", (c,), rows, long_cells)


def _dates(tape: Tape, c: int, tg: tuple, missing: dict, non_missing: int, as_of) -> list[Finding]:
    col = tape.columns[c]
    days, fmts = tape.dates[c], tape.fmts[c]
    parsed = [r for r, d in enumerate(days) if d is not None]
    unparsed = {}
    for r, d in enumerate(days):
        if d is None and r not in missing:
            tag = tg[r] or ""
            if tag[:10] != "f:VAL-002:":
                raise _accident("VAL-002", c)
            unparsed[r] = tag[10:]
    mixed = {r: fmts[r] for r in parsed if fmts[r] != col.date_fmt}
    if parsed and len(mixed) * 2 >= len(parsed):
        raise GeneratorError(f"column {c + 1} has no dominant date format")
    for r in mixed:
        if (tg[r] or "")[:10] not in ("f:VAL-004:", "f:VAL-005:"):
            raise _accident("VAL-004", c)
    doubt = {r: "two_digit_year" for r in parsed if fmts[r] in TWO_DIGIT_YEAR}
    if any(v == "month_first" for v in unparsed.values()):
        for r in parsed:
            if fmts[r] in NUMERIC_DMY and r not in doubt:
                doubt[r] = "numeric_date_in_column_with_month_first_cells"
    out = [
        Finding("VAL-001", (c,), {r: "date_" + v for r, v in unparsed.items()}, non_missing),
        Finding("VAL-002", (c,), unparsed, non_missing),
        Finding("VAL-004", (c,), mixed, len(parsed)),
        Finding("VAL-005", (c,), doubt, len(parsed)),
    ]
    if col.role in AS_OF_ROLES:
        future = {}
        for r in parsed:
            if days[r] > as_of:
                if tg[r] != "f:TIM-002:future_date":
                    raise _accident("TIM-002", c)
                future[r] = "future_date"
        out.append(Finding("TIM-002", (c,), future, len(parsed)))
    return out


def _numbers(tape: Tape, c: int, tg: tuple, missing: dict, non_missing: int) -> list[Finding]:
    col = tape.columns[c]
    values = tape.nums[c]
    unparsed = {}
    for r, v in enumerate(values):
        if v is None and r not in missing:
            tag = tg[r] or ""
            if tag[:10] != "f:VAL-003:":
                raise _accident("VAL-003", c)
            unparsed[r] = tag[10:]
    parsed = sum(1 for v in values if v is not None)
    out = [
        Finding("VAL-001", (c,), {r: "number_" + v for r, v in unparsed.items()}, non_missing),
        Finding("VAL-003", (c,), unparsed, non_missing),
    ]
    check = DOMAIN.get(col.role)
    if check:
        bad = {}
        for r, v in enumerate(values):
            if v is None:
                continue
            if check == "VAL-010":
                variant = "negative" if v < 0 else ("above_max" if v > 6000 else None)
            elif check == "VAL-011":
                variant = "zero" if v == 0 else ("negative" if v < 0 else None)
            else:
                variant = "negative" if v < 0 else None
            if variant:
                if tg[r] != f"f:{check}:{variant}":
                    raise _accident(check, c)
                bad[r] = variant
        out.append(Finding(check, (c,), bad, parsed))
    if col.type == "amount":
        grouped = {r: t[10:] for r, t in enumerate(tg) if t is not None and t[:10] == "f:EXD-004:"}
        far = {r: t[10:] for r, t in enumerate(tg) if t is not None and t[:10] == "f:OUT-001:"}
        positive = sum(1 for v in values if v is not None and v > 0)
        out.append(Finding("EXD-004", (c,), grouped, non_missing))
        out.append(Finding("OUT-001", (c,), far, positive))
    return out


def _row_checks(tape: Tape, n: int) -> list[Finding]:
    out: list[Finding] = []
    # A copy and its source are equal rows. The later of the two is the one a check counts.
    seen_rows: set[tuple] = set()
    copies = {}
    paired = set(tape.copies) | set(tape.copies.values())
    for r, row in enumerate(tape.cells):
        key = tuple(x.strip() for x in row)
        if key in seen_rows:
            if r not in paired:
                raise GeneratorError("accidental duplicate row")
            copies[r] = "exact_copy"
        seen_rows.add(key)
    if len(copies) != len(tape.copies):
        raise GeneratorError("a planted row copy is not an exact duplicate")
    loan = tape.col("loan_id") if tape.has("loan_id") and "loan_id" in tape.keys else None
    out.append(Finding("UNQ-001", (), copies, n, planted_col=loan))
    if loan is not None:
        seen: set[str] = set()
        repeats = {}
        keys = tape.keys["loan_id"]
        for r, key in enumerate(keys):
            if key is None:
                continue
            if key in seen:
                tag = tape.tags[r][loan] or ""
                if r in paired:
                    repeats[r] = "whole_row_copy"
                elif tag[:10] == "f:UNQ-002:":
                    repeats[r] = tag[10:]
                else:
                    raise _accident("UNQ-002", loan)
            seen.add(key)
        out.append(Finding("UNQ-002", (loan,), repeats, sum(1 for k in keys if k is not None)))
    if "mobile" in tape.keys and tape.has("mobile") and tape.has("customer_id"):
        mobiles, customers = tape.keys["mobile"], tape.keys["customer_id"]
        holders: dict[str, set[str]] = {}
        with_both = 0
        for m, cust in zip(mobiles, customers, strict=True):
            if m is not None and cust is not None:
                with_both += 1
                holders.setdefault(m, set()).add(cust)
        shared = {m for m, who in holders.items() if len(who) > 1}
        if not shared <= tape.shared_mobiles:
            raise _accident("UNQ-003", tape.col("mobile"))
        rows = {
            r: "shared_across_customers"
            for r, (m, cust) in enumerate(zip(mobiles, customers, strict=True))
            if m in shared and cust is not None
        }
        cols = (tape.col("mobile"), tape.col("customer_id"))
        out.append(Finding("UNQ-003", cols, rows, with_both))

    for check, first, second, tagged, strict in (
        ("CON-001", "sanction_date", "disbursal_date", "sanction_date", True),
        ("CON-002", "disbursal_date", "maturity_date", "maturity_date", False),
    ):
        if not (tape.has(first) and tape.has(second)):
            continue
        a, b, t = tape.col(first), tape.col(second), tape.col(tagged)
        rows = {}
        both = 0
        for r, (x, y) in enumerate(zip(tape.dates[a], tape.dates[b], strict=True)):
            if x is None or y is None:
                continue
            both += 1
            if x > y or (not strict and x == y):
                tag = tape.tags[r][t] or ""
                if tag[:10] != f"f:{check}:":
                    raise _accident(check, t)
                rows[r] = tag[10:]
        out.append(Finding(check, (a, b), rows, both, planted_col=t))
    if tape.has("disbursed_amount") and tape.has("sanctioned_amount"):
        a, b = tape.col("disbursed_amount"), tape.col("sanctioned_amount")
        rows = {}
        both = 0
        for r, (x, y) in enumerate(zip(tape.nums[a], tape.nums[b], strict=True)):
            if x is None or y is None:
                continue
            both += 1
            if x > y:
                tag = tape.tags[r][a] or ""
                if tag[:10] != "f:CON-003:":
                    raise _accident("CON-003", a)
                rows[r] = tag[10:]
        out.append(Finding("CON-003", (a, b), rows, both, planted_col=a))
    return out


def _file_checks(tape: Tape, n: int, as_of, tags_by_col: list) -> list[Finding]:
    out: list[Finding] = []
    fresh = [tape.col(r) for r in FRESH_ROLES if tape.has(r)]
    latest = max((d for c in fresh for d in tape.dates[c] if d is not None), default=None)
    if latest is not None:
        lag = (as_of - latest).days
        if lag > MAX_LAG_DAYS:
            counts = {"stale_beyond_max_lag": 1}
        elif lag < 0:
            counts = {"latest_date_after_as_of": 1}
        else:
            counts = {}
        out.append(Finding("TIM-001", tuple(fresh), None, 1, counts))
    if tape.has("disbursal_date"):
        c = tape.col("disbursal_date")
        months = {(d.year, d.month) for d in tape.dates[c] if d is not None}
        if months:
            lo, hi = min(months), max(months)
            span = (hi[0] - lo[0]) * 12 + hi[1] - lo[1] + 1
            gaps = span - len(months)
            planted = sum(1 for m in tape.gap_months if lo < m < hi)
            if gaps != planted:
                raise _accident("TIM-003", c)
            out.append(Finding("TIM-003", (c,), None, span, {"empty_month": gaps} if gaps else {}))
    if tape.outcome_role and tape.has(tape.outcome_role):
        c = tape.col(tape.outcome_role)
        tg = tags_by_col[c]
        gone = {r: t[2:] for r, t in enumerate(tg) if t is not None and t[0] in "mk"}
        classes = {row[c].strip().lower() for r, row in enumerate(tape.cells) if r not in gone}
        if len(classes) == 2:
            counts = {}
        else:
            counts = {"single_class" if len(classes) < 2 else "more_than_two_classes": 1}
        out.append(Finding("CMP-003", (c,), gone, n))
        out.append(Finding("VAL-030", (c,), None, 1, counts))
    return out


# ---------------------------------------------------------------- JSON
def stored_kind(tape: Tape, r: int, c: int) -> str:
    """How an XLSX cell is stored. The writer and the manifest both ask here."""
    kind = tape.stored.get((r, c))
    if kind:
        return kind
    if tape.cells[r][c] == "":
        return "blank"
    column = tape.columns[c]
    if column.stored != "text" and tape.tags[r][c] is None:
        return column.stored
    return "text"


def dumps(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1) + "\n"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def build(tape: Tape, data_path: Path, seed: int, set_name: str) -> None:
    """Write the manifest and its side files beside a data file that is already on disk."""
    stem = data_path.stem
    folder = data_path.parent
    rows_name, spans_name = f"{stem}.rows.jsonl", f"{stem}.spans.jsonl"
    side_rows: list[str] = []
    n = len(tape.cells)
    src = tape.source_row

    def pos(c: int) -> int:
        return c + 1

    def rows_ref(key: str, rows: list[int]) -> dict:
        values = sorted(src(r) for r in rows)
        if len(values) <= INLINE_ROWS_MAX:
            return {"kind": "list", "values": values}
        side_rows.append(json.dumps({"key": key, "rows": values}, separators=(",", ":")))
        return {"kind": "file", "file": rows_name, "key": key, "count": len(values)}

    findings = compute(tape)
    defects, expected = [], []
    cell_hits: dict[tuple[int, int], list[tuple[str, str]]] = {}
    for f in findings:
        unit = UNITS.get(f.check_id, "cell")
        match = "heuristic" if f.check_id in HEURISTIC else "exact"
        positions = [pos(c) for c in f.cols]
        names = [tape.columns[c].header for c in f.cols]
        base = {
            "check_id": f.check_id,
            "position": positions[0] if positions else None,
            "positions": positions,
            "column": names[0] if names else None,
            "columns": names,
        }
        expected.append(
            base | {"count": f.count, "denominator": f.denominator, "unit": unit, "match": match}
        )
        by_variant: dict[str, list[int]] = {}
        if f.rows is not None:
            for r, variant in f.rows.items():
                by_variant.setdefault(variant, []).append(r)
        counted = sorted(v for v, k in (f.counts or {}).items() if k)
        for variant in sorted(by_variant) if f.rows is not None else counted:
            entry = base | {"variant": variant, "denominator": f.denominator, "match": match}
            defect_id = f"D{len(defects) + 1:04d}"
            if f.rows is not None:
                rows = by_variant[variant]
                entry["count"] = len(rows)
                entry["rows"] = rows_ref(defect_id, rows)
            else:
                entry["count"] = f.counts[variant]
                entry["rows"] = None
            if f.planted_col is not None:
                entry["planted_position"] = pos(f.planted_col)
            defects.append({"id": defect_id} | entry)
        if f.rows and f.check_id not in ("CMP-001", "CMP-002", "CMP-003"):
            anchor = f.planted_col if f.planted_col is not None else (f.cols[0] if f.cols else -1)
            for r, variant in f.rows.items():
                cell_hits.setdefault((r, anchor), []).append((f.check_id, variant))

    pairs: dict[tuple, list[int]] = {}
    for (r, c), hits in cell_hits.items():
        if len(hits) > 1:
            pairs.setdefault((c, tuple(sorted(hits))), []).append(r)
    overlaps = []
    for (c, hits), rows in sorted(pairs.items()):
        overlaps.append(
            {
                "checks": [h[0] for h in hits],
                "variants": [h[1] for h in hits],
                "position": pos(c) if c >= 0 else None,
                "count": len(rows),
                "rows": rows_ref(f"O{len(overlaps) + 1:04d}", rows),
            }
        )

    columns = []
    tags_by_col = list(zip(*tape.tags, strict=True))
    for c, col in enumerate(tape.columns):
        tg = tags_by_col[c]
        kinds = Counter(t[0] for t in tg if t is not None and t[0] in "mk")
        truth = dict(col.truth)
        if col.undecidable:
            truth["undecidable"] = True
        entry = {
            "position": pos(c),
            "header": col.header,
            "header_kind": col.header_kind,
            "role": col.role,
            "type": col.type,
            "protected": col.protected,
            "leakage_suspect": col.leakage_suspect,
            "truth": truth,
            "cells": {
                "non_null": n - kinds["m"] - kinds["k"],
                "null": kinds["m"],
                "null_markers": kinds["k"],
            },
        }
        if col.date_fmt:
            entry["date_format"] = col.date_fmt
            labels = Counter(label for label in tape.fmts[c] if label is not None)
            entry["format_counts"] = dict(sorted(labels.items()))
        for letter, name in (("v", "variants"), ("x", "invalid"), ("d", "damaged")):
            counts = Counter(t[2:] for t in tg if t is not None and t[0] == letter)
            if letter == "v":
                # A truncated account number still has the shape of a valid one.
                for r, t in enumerate(tg):
                    if t is not None and t[:10] == "f:EXD-003:":
                        zero_led = tape.cells[r][c].strip().startswith("0")
                        counts["leading_zeros" if zero_led else "solid"] += 1
            if counts or (letter == "v" and col.truth["kind"] == "pii"):
                entry[name] = dict(sorted(counts.items()))
            if letter != "v" and counts:
                keys = {}
                for variant in sorted(counts):
                    rows = [r for r, t in enumerate(tg) if t == f"{letter}:{variant}"]
                    keys[variant] = rows_ref(f"P{pos(c):03d}:{name}:{variant}", rows)
                entry[name + "_rows"] = keys
        if tape.fmt == "xlsx":
            stored = Counter(stored_kind(tape, r, c) for r in range(n))
            entry["stored"] = {k: stored.get(k, 0) for k in ("text", "number", "date", "blank")}
        if col.truth["kind"] == "free_text":
            entry["embedded"] = _embedded(tape, c, spans_name)
        columns.append(entry)

    span_lines = []
    for s in sorted(tape.spans, key=lambda s: (s["row"], s["col"], s["start"])):
        line = {"col": pos(s["col"]), "row": src(s["row"])}
        line.update({k: v for k, v in s.items() if k not in ("col", "row", "same_as_column")})
        if "same_as_column" in s:
            line["same_value_as_position"] = pos(s["same_as_column"])
        span_lines.append(json.dumps(line, separators=(",", ":")))

    side_files = []
    for name, lines in ((rows_name, side_rows), (spans_name, span_lines)):
        if lines:
            path = folder / name
            path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
            side_files.append(
                {
                    "name": name,
                    "bytes": path.stat().st_size,
                    "sha256": sha256_file(path),
                    "lines": len(lines),
                }
            )

    headers = [c.header.strip() for c in tape.columns]
    seen_headers: set[str] = set()
    duplicate = []
    for c, h in enumerate(headers):
        if h and h.lower() in seen_headers:
            duplicate.append(pos(c))
        seen_headers.add(h.lower())
    outcome = None
    if tape.outcome_role and tape.has(tape.outcome_role):
        c = tape.col(tape.outcome_role)
        outcome = {
            "column": tape.columns[c].header,
            "position": pos(c),
            "meaning": tape.outcome_meaning,
        }
    truth_kinds = Counter(c.truth["kind"] for c in tape.columns)
    as_of = tape.manifest_as_of or tape.as_of
    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "generator": {
            "name": "prepgate-synth",
            "version": __version__,
            "seed": seed,
            "set": set_name,
            "fixture": tape.name,
        },
        "synthetic": "All data in this file is invented. Any match with a real number is chance.",
        "file": {
            "name": data_path.name,
            "format": tape.fmt,
            "bytes": data_path.stat().st_size,
            "sha256": sha256_file(data_path),
            "encoding": tape.encoding if tape.fmt == "csv" else None,
            "bom": tape.bom,
            "delimiter": tape.delimiter if tape.fmt == "csv" else None,
            "quote_char": '"' if tape.fmt == "csv" else None,
            "line_ending": "\r\n" if tape.fmt == "csv" else None,
            "sheets": [tape.sheet_name] + [s[0] for s in tape.other_sheets]
            if tape.fmt == "xlsx"
            else [],
            "sheet": tape.sheet_name if tape.fmt == "xlsx" else None,
            "row_numbering": "source_row_1_based",
            "column_numbering": "position_1_based",
            "span_unit": "unicode_code_points",
            "span_offsets": "zero_based_start_inclusive_end_exclusive",
            "header_row": tape.header_row,
            "data_start_row": tape.data_start_row,
            "data_rows": n,
            "last_data_row": tape.data_start_row + n - 1,
            "columns": len(tape.columns),
            "as_of_date": as_of.isoformat(),
            "outcome": outcome,
        },
        "side_files": side_files,
        "columns": columns,
        "structure": {
            "blank_headers": [pos(c) for c, h in enumerate(headers) if h == ""],
            "duplicate_headers": duplicate,
            "empty_columns": [
                e["position"] for e in columns if e["cells"]["non_null"] == 0 and n > 0
            ],
            "unsafe_headers": [pos(c) for c, h in enumerate(headers) if h and header_unsafe(h)],
            "preamble_rows": len(tape.preamble),
            "merged_ranges_header": len(tape.merges),
            "merged_ranges_data": 0,
            "total_rows": [
                {"source_row": src(r), "variant": v} for r, v in sorted(tape.total_rows.items())
            ],
            "ragged_rows": [
                {"source_row": src(r), "variant": f"{v}_record"}
                for r, v in sorted(tape.ragged.items())
            ],
            "other_sheets": len(tape.other_sheets),
        },
        "defects": defects,
        "overlaps": overlaps,
        "expected_findings": expected,
        "same_value_groups": [
            {
                "class": g["class"],
                "members": [
                    {k: v for k, v in member.items() if k not in ("col", "row")}
                    | {"position": pos(member["col"]), "source_row": src(member["row"])}
                    for member in g["members"]
                ],
            }
            for g in tape.groups
        ],
        "scenarios": tape.scenarios,
        "notes": tape.notes,
        "totals": {
            "pii_columns": truth_kinds["pii"],
            "quasi_columns": truth_kinds["quasi"],
            "lookalike_columns": truth_kinds["lookalike"],
            "free_text_columns": truth_kinds["free_text"],
            "clean_columns": truth_kinds["clean"],
            "defect_entries": len(defects),
            "spans": len(tape.spans),
        },
    }
    path = folder / f"{stem}.manifest.json"
    path.write_text(dumps(manifest), encoding="utf-8", newline="\n")


def _embedded(tape: Tape, c: int, spans_name: str) -> dict:
    by_class: dict[str, dict] = {}
    not_gated: Counter = Counter()
    lookalikes: Counter = Counter()
    cells_with_pii: set[int] = set()
    cells_by_class: dict[str, set[int]] = {}
    total = 0
    for s in tape.spans:
        if s["col"] != c:
            continue
        if s.get("kind") == "lookalike":
            lookalikes[s["lookalike_kind"]] += 1
        elif not s["gated"]:
            not_gated[s["class"]] += 1
        else:
            total += 1
            cells_with_pii.add(s["row"])
            cells_by_class.setdefault(s["class"], set()).add(s["row"])
            entry = by_class.setdefault(s["class"], {"spans": 0, "cells": 0, "variants": Counter()})
            entry["spans"] += 1
            entry["variants"][s["variant"]] += 1
    for cls, entry in by_class.items():
        entry["cells"] = len(cells_by_class[cls])
        entry["variants"] = dict(sorted(entry["variants"].items()))
    return {
        "cells_with_pii": len(cells_with_pii),
        "spans_total": total,
        "by_class": dict(sorted(by_class.items())),
        "not_gated": dict(sorted(not_gated.items())),
        "lookalikes": dict(sorted(lookalikes.items())),
        "spans_file": spans_name if any(s["col"] == c for s in tape.spans) else None,
    }


# ---------------------------------------------------------------- verify
def verify(data_path: Path) -> list[str]:
    """Problems found. An empty list means the file and its manifest agree."""
    problems: list[str] = []
    manifest_path = data_path.with_name(data_path.stem + ".manifest.json")
    if not manifest_path.exists():
        return ["manifest file is missing"]
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    f = m["file"]
    if f["name"] != data_path.name:
        problems.append("file name differs from the manifest")
    if f["bytes"] != data_path.stat().st_size:
        problems.append("file size differs from the manifest")
    if f["sha256"] != sha256_file(data_path):
        problems.append("file SHA-256 differs from the manifest")
    side: dict[str, dict[str, list[int]]] = {}
    for item in m["side_files"]:
        path = data_path.with_name(item["name"])
        if not path.exists():
            problems.append(f"side file {item['name']} is missing")
            continue
        if item["sha256"] != sha256_file(path):
            problems.append(f"side file {item['name']} SHA-256 differs from the manifest")
        lines = path.read_text(encoding="utf-8").splitlines()
        if len(lines) != item["lines"]:
            problems.append(f"side file {item['name']} line count differs from the manifest")
        if item["name"].endswith(".rows.jsonl"):
            side[item["name"]] = {}
            for line in lines:
                record = json.loads(line)
                side[item["name"]][record["key"]] = record["rows"]

    first, last = f["data_start_row"], f["last_data_row"]
    if f["data_start_row"] != f["header_row"] + 1 or last - first + 1 != f["data_rows"]:
        problems.append("row numbers in the file section do not add up")
    positions = [c["position"] for c in m["columns"]]
    if positions != list(range(1, f["columns"] + 1)):
        problems.append("column positions are not 1 to the column count")
    for c in m["columns"]:
        cells = c["cells"]
        if cells["non_null"] + cells["null"] + cells["null_markers"] != f["data_rows"]:
            problems.append(f"cell counts of column {c['position']} do not add up")
        parts = sum(sum(c.get(k, {}).values()) for k in ("variants", "invalid", "damaged"))
        if c["truth"]["kind"] == "pii" and parts > cells["non_null"]:
            problems.append(f"variant counts of column {c['position']} exceed its cells")

    def rows_of(ref: dict | None) -> list[int] | None:
        if ref is None:
            return None
        if ref["kind"] == "list":
            return ref["values"]
        return side.get(ref["file"], {}).get(ref["key"])

    totals: Counter = Counter()
    for d in m["defects"] + m["overlaps"]:
        label = d.get("id", "overlap")
        rows = rows_of(d["rows"])
        if "id" in d:
            totals[(d["check_id"], tuple(d["positions"]))] += d["count"]
        if d["rows"] is None:
            continue
        if rows is None:
            problems.append(f"{label}: row list not found")
        elif len(rows) != d["count"] or rows != sorted(set(rows)):
            problems.append(f"{label}: row list does not match its count")
        elif rows and (rows[0] < first or rows[-1] > last):
            problems.append(f"{label}: a row lies outside the data rows")
    for e in m["expected_findings"]:
        key = (e["check_id"], tuple(e["positions"]))
        if totals.get(key, 0) != e["count"]:
            problems.append(f"{e['check_id']} at {e['positions']}: defects do not sum to the count")
        if e["count"] > e["denominator"] and e["unit"] in ("cell", "row"):
            problems.append(f"{e['check_id']} at {e['positions']}: count exceeds denominator")
    span_total = sum(i["lines"] for i in m["side_files"] if i["name"].endswith(".spans.jsonl"))
    if span_total != m["totals"]["spans"]:
        problems.append("span count differs from the spans file")
    return problems
