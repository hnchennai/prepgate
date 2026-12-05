# SPDX-License-Identifier: Apache-2.0
"""Planting: exact numbers of defects, damaged IDs and labelled spans, one per cell.

Every method picks free cells, overwrites them and tags them. The manifest is built from the
tags, never from re-reading the text. A cell is planted once. Cells a planted row check
depends on are reserved, so a later planting cannot undo an earlier one.
"""

from datetime import date, timedelta
from random import Random

from prepgate_synth import ids, words
from prepgate_synth.loans import Pools, address_base, person_name
from prepgate_synth.tape import (
    GeneratorError,
    Tape,
    fmt_date,
    fmt_hundredths,
    fmt_parts,
    indian_group,
    pick,
    stream,
)

MISSING_TEXT = {
    "blank": ("", "m:blank"),
    "whitespace": ("  ", "m:whitespace"),
    "na_upper": ("NA", "k:na_upper"),
    "dash": ("-", "k:dash"),
    "null_upper": ("NULL", "k:null_upper"),
    "na_lower": ("na", "k:na_lower"),
    "null_lower": ("null", "k:null_lower"),
    "na_padded": (" NA ", "k:na_padded"),
}
NO_SUCH_DAY = ((31, 2), (30, 2), (31, 4), (31, 6), (31, 9), (31, 11))
LANDLINE_CODES = ("11", "22", "33", "40", "44", "80", "20", "79")
CLASS_SPANS = ("mobile", "pan", "aadhaar", "email", "ifsc")
NOT_GATED = (
    "name_in_text",
    "address_in_text",
    "bank_account_bare_in_text",
    "pan_with_inner_spaces",
    "landline",
    "upi_id",
)


class Planter:
    def __init__(self, tape: Tape, pools: Pools, seed: int, latin_only: bool = False) -> None:
        self.t = tape
        self.pools = pools
        self.rng: Random = stream(seed, tape.name, "plant")
        self.n = len(tape.cells)
        self.used: set[tuple[int, int]] = set(tape.protected_cells)
        self.latin_only = latin_only

    # ------------------------------------------------------------ site picking
    def value(self, r: int, c: int) -> bool:
        """True when the cell holds a clean value."""
        tag = self.t.tags[r][c]
        return tag is None or tag[0] == "v"

    def sites(self, c: int, count: int, ok=None, need_value: bool = True) -> list[int]:
        rows: list[int] = []
        tries = 0
        limit = 400 * count + 200_000
        protected = self.t.protected_rows
        while len(rows) < count:
            tries += 1
            if tries > limit:
                raise GeneratorError(f"not enough free cells in column {c + 1}")
            r = self.rng.randrange(self.n)
            if r in protected or (r, c) in self.used:
                continue
            if need_value and not self.value(r, c):
                continue
            if ok is not None and not ok(r):
                continue
            self.used.add((r, c))
            rows.append(r)
        return rows

    def free(self, r: int, c: int) -> bool:
        return (r, c) not in self.used and r not in self.t.protected_rows and self.value(r, c)

    # ------------------------------------------------------------ completeness
    def missing(self, role: str, variant: str, count: int) -> None:
        c = self.t.col(role)
        text, tag = MISSING_TEXT[variant]
        for r in self.sites(c, count):
            self.t.put(r, c, text, tag)

    # ------------------------------------------------------------ dates
    def bad_date(self, role: str, variant: str, count: int) -> None:
        t, rng = self.t, self.rng
        c = t.col(role)
        label = t.columns[c].date_fmt
        for r in self.sites(c, count):
            d = t.dates[c][r]
            if variant == "no_such_day":
                day, month = pick(rng, NO_SUCH_DAY)
                text = fmt_parts(day, month, d.year, label)
            elif variant == "ymd_slash":
                text = f"{d.year}/{d.month:02d}/{d.day:02d}"
            elif variant == "compact_digits":
                text = f"{d.year}{d.month:02d}{d.day:02d}"
            elif variant == "excel_serial":
                text = str((d - date(1899, 12, 30)).days)
            elif variant == "text_word":
                text = pick(rng, ("Not Available", "TBD", "pending"))
            elif variant == "month_first":
                text = f"{1 + rng.randrange(12):02d}/{13 + rng.randrange(16):02d}/{d.year}"
            else:
                raise ValueError(variant)
            t.put(r, c, text, f"f:VAL-002:{variant}")

    def mixed_format(self, role: str, label: str, count: int) -> None:
        t = self.t
        c = t.col(role)
        if label == t.columns[c].date_fmt:
            raise GeneratorError("a mixed format must differ from the column format")
        for r in self.sites(c, count):
            d = t.dates[c][r]
            t.put(r, c, fmt_date(d, label), f"f:VAL-004:{label}", day=d, fmt=label)

    def two_digit_year(self, role: str, label: str, count: int) -> None:
        t = self.t
        c = t.col(role)
        for r in self.sites(c, count, ok=lambda r: 2000 <= t.dates[c][r].year <= t.as_of.year):
            d = t.dates[c][r]
            t.put(r, c, fmt_date(d, label), "f:VAL-005:two_digit_year", day=d, fmt=label)

    def future_date(self, role: str, count: int) -> None:
        t = self.t
        c = t.col(role)
        label = t.columns[c].date_fmt
        for r in self.sites(c, count):
            d = t.as_of + timedelta(days=1 + self.rng.randrange(400))
            t.put(r, c, fmt_date(d, label), "f:TIM-002:future_date", day=d, fmt=label)

    # ------------------------------------------------------------ numbers
    def bad_number(self, role: str, variant: str, count: int) -> None:
        t, rng = self.t, self.rng
        c = t.col(role)
        for r in self.sites(c, count):
            clean = t.cells[r][c]
            if variant == "text_word":
                text = pick(rng, ("Not Available", "TBD", "pending"))
            elif variant == "trailing_unit":
                text = clean + pick(rng, (" months", " M", " days"))
            elif variant == "percent_sign":
                text = clean + "%"
            elif variant == "rupee_slash_dash":
                text = clean + "/-"
            elif variant == "bad_grouping":
                text = ",".join(clean.replace(".", "")[:6]) or "1,2"
            elif variant == "double_decimal":
                text = clean.split(".")[0] + ".5.0"
            else:
                raise ValueError(variant)
            t.put(r, c, text, f"f:VAL-003:{variant}")

    def domain(self, check: str, role: str, variant: str, count: int) -> None:
        t, rng = self.t, self.rng
        c = t.col(role)
        column = t.columns[c]
        for r in self.sites(c, count):
            if variant == "negative":
                value = -(abs(t.nums[c][r]) or 100 * (1 + rng.randrange(30)))
            elif variant == "zero":
                value = 0
            elif variant == "above_max":
                value = 6025 + 25 * rng.randrange(400)
            else:
                raise ValueError(variant)
            text = fmt_hundredths(value, column.decimals)
            t.put(r, c, text, f"f:{check}:{variant}", num=value)

    def grouping(self, role: str, variant: str, count: int) -> None:
        t = self.t
        c = t.col(role)
        column = t.columns[c]

        def fits(r: int) -> bool:
            rupees = t.nums[c][r] // 100
            if variant == "grouping_below_lakh":
                return 1000 <= rupees < 100000
            return rupees >= 100000

        for r in self.sites(c, count, ok=fits):
            value = t.nums[c][r]
            rupees = value // 100
            text = f"{rupees:,}" if variant == "western_grouping" else indian_group(rupees)
            if column.decimals or value % 100:
                text += f".{value % 100:02d}"
            t.put(r, c, text, f"f:EXD-004:{variant}", num=value)

    def outlier(self, role: str, variant: str, count: int) -> None:
        t = self.t
        c = t.col(role)
        column = t.columns[c]
        for r in self.sites(c, count, ok=lambda r: t.nums[c][r] > 0):
            if variant == "extreme_high":
                value = t.nums[c][r] * 1_000_000
            else:
                value = 100 * (1 + self.rng.randrange(2))
            t.put(r, c, fmt_hundredths(value, column.decimals), f"f:OUT-001:{variant}", num=value)

    def not_boolean(self, role: str, count: int) -> None:
        c = self.t.col(role)
        for r in self.sites(c, count):
            self.t.put(r, c, pick(self.rng, ("X", "P", "2")), "f:VAL-001:not_a_boolean_token")

    # ------------------------------------------------------------ row consistency
    def date_order(self, check: str, variant: str, count: int) -> None:
        t, rng = self.t, self.rng
        if check == "CON-001":
            target, partner = t.col("sanction_date"), t.col("disbursal_date")
        else:
            target, partner = t.col("maturity_date"), t.col("disbursal_date")
        label = t.columns[target].date_fmt

        def fits(r: int) -> bool:
            if not self.free(r, partner) or t.tags[r][partner] is not None:
                return False
            return check != "CON-001" or t.dates[partner][r] < t.as_of

        for r in self.sites(target, count, ok=fits):
            self.used.add((r, partner))
            other = t.dates[partner][r]
            if variant == "sanction_after_disbursal":
                d = other + timedelta(days=1 + rng.randrange(min(20, (t.as_of - other).days)))
            elif variant == "maturity_before_disbursal":
                d = other - timedelta(days=1 + rng.randrange(60))
            else:
                d = other
            t.put(r, target, fmt_date(d, label), f"f:{check}:{variant}", day=d, fmt=label)

    def disbursed_above_sanctioned(self, count: int) -> None:
        t = self.t
        target, partner = t.col("disbursed_amount"), t.col("sanctioned_amount")

        def fits(r: int) -> bool:
            return self.free(r, partner) and t.tags[r][partner] is None

        for r in self.sites(target, count, ok=fits):
            self.used.add((r, partner))
            value = t.nums[partner][r] + 100 * 500 * (1 + self.rng.randrange(40))
            text = fmt_hundredths(value, False)
            t.put(r, target, text, "f:CON-003:disbursed_above_sanctioned", num=value)

    # ------------------------------------------------------------ keys
    def repeat_loan_id(self, variant: str, count: int) -> None:
        t = self.t
        c = t.col("loan_id")
        for r in self.sites(c, count):
            (source,) = self.sites(c, 1)
            # The later row carries the repeat, because a check counts the second sighting.
            r, source = max(r, source), min(r, source)
            key = t.keys["loan_id"][source]
            text = key + " " if variant == "repeat_trailing_space" else key
            t.put(r, c, text, f"f:UNQ-002:{variant}")
            t.keys["loan_id"][r] = key

    def share_mobile(self, count: int) -> None:
        """Give a second borrower the mobile number of another borrower."""
        t = self.t
        c, cust = t.col("mobile"), t.col("customer_id")
        ids_of = t.keys["customer_id"]

        def fits(r: int) -> bool:
            return ids_of[r] is not None and self.free(r, cust)

        for r in self.sites(c, count, ok=fits):
            (source,) = self.sites(c, 1, ok=lambda s, r=r: fits(s) and ids_of[s] != ids_of[r])
            mobile = t.keys["mobile"][source]
            variant = pick(self.rng, ("plain", "plus91", "prefix_0", "split_5_5"))
            t.put(r, c, ids.fmt_mobile(mobile, variant), "v:" + variant)
            t.keys["mobile"][r] = mobile
            t.shared_mobiles.add(mobile)
            self.used.add((r, cust))
            self.used.add((source, cust))

    def lost_leading_zeros(self, role: str, count: int) -> None:
        t = self.t
        c = t.col(role)
        for r in self.sites(c, count, ok=lambda r: t.cells[r][c].startswith("0")):
            t.put(r, c, t.cells[r][c].lstrip("0"), "f:EXD-002:lost_leading_zeros")

    def truncated_account(self, length: int, count: int) -> None:
        t, rng = self.t, self.rng
        c = t.col("bank_account")
        for r in self.sites(c, count):
            head = self.pools.account.draw(lambda: ids.new_account(rng, 15))
            t.put(r, c, head + "0" * (length - 15), f"f:EXD-003:tail_zero_{length}")

    def truncate_account_column(self) -> None:
        """Excel damage to the whole column: every clean 16-digit account loses its last
        digit to 0. It runs after the other plants and takes only cells they left clean."""
        t = self.t
        c = t.col("bank_account")
        for r in range(self.n):
            text = t.cells[r][c]
            tag = t.tags[r][c] or "v:"
            if len(text) != ids.TRUNCATED_LENGTH or not text.isdigit() or tag[:2] != "v:":
                continue
            self.used.add((r, c))
            t.put(r, c, text[: ids.EXCEL_DIGITS] + "0", "f:EXD-003:tail_zero_16")

    # ------------------------------------------------------------ PII cells
    def pii_invalid(self, role: str, variant: str, count: int) -> None:
        t, rng = self.t, self.rng
        c = t.col(role)
        cls = t.columns[c].pii_class
        for r in self.sites(c, count):
            t.put(r, c, self._invalid(cls, variant, rng), "x:" + variant)

    def _invalid(self, cls: str, variant: str, rng: Random) -> str:
        key = (cls, variant)
        if key == ("pan", "too_short"):
            return ids.new_pan(rng)[:-1]
        if key == ("pan", "bad_fourth_letter"):
            return ids.new_pan(rng, pick(rng, ids.NOT_HOLDER_LETTERS))
        if key == ("pan", "inner_space"):
            pan = ids.new_pan(rng)
            return pan[:5] + " " + pan[5:]
        if key == ("aadhaar", "bad_checksum"):
            a = ids.new_aadhaar(rng)
            return a[:-1] + ids.DIGITS[(int(a[-1]) + 1 + rng.randrange(9)) % 10]
        if key == ("aadhaar", "starts_0_or_1"):
            return pick(rng, "01") + ids.digits(rng, 11)
        if key == ("aadhaar", "too_short"):
            return pick(rng, "23456789") + ids.digits(rng, 10)
        if key == ("mobile", "too_short"):
            return ids.new_mobile(rng)[:-1]
        if key == ("mobile", "starts_1_to_5"):
            return pick(rng, "12345") + ids.digits(rng, 9)
        if key == ("mobile", "too_long"):
            return ids.new_mobile(rng) + ids.digits(rng, 1)
        if cls == "email":
            local = f"{pick(rng, words.MALE['N']).lower()}{rng.randrange(1, 999)}"
            return {
                "no_at": f"{local}.example.com",
                "no_domain_dot": f"{local}@example",
                "space_inside": f"{local} id@example.com",
                "double_at": f"{local}@@example.org",
            }[variant]
        if cls == "ifsc":
            code = ids.new_ifsc(rng, pick(rng, words.BANK_CODES))
            return {
                "letter_o_for_zero": code[:4] + "O" + code[5:],
                "too_short": code[:-1],
                "digit_in_bank_code": code[:2] + "1" + code[3:],
            }[variant]
        if key == ("bank_account", "too_short"):
            return ids.new_account(rng, 7)
        if key == ("bank_account", "has_letters"):
            return "SB" + ids.digits(rng, 9)
        if key == ("bank_account", "too_long"):
            return ids.new_account(rng, 20)
        if key == ("pin_code", "five_digits"):
            return pick(rng, "123456789") + ids.digits(rng, 4)
        if key == ("pin_code", "starts_zero"):
            return "0" + ids.digits(rng, 5)
        if key == ("pin_code", "seven_digits"):
            return pick(rng, "123456789") + ids.digits(rng, 6)
        raise ValueError(key)

    def pii_damaged(self, role: str, shape: str, count: int) -> None:
        t, rng = self.t, self.rng
        c = t.col(role)
        cls = t.columns[c].pii_class
        for r in self.sites(c, count):
            if cls == "aadhaar":
                number = ids.new_aadhaar(rng)
            elif cls == "mobile":
                number = ("91" if shape == "sci_notation" else "") + ids.new_mobile(rng)
            else:
                number = ids.new_account(rng, 11 + rng.randrange(6))
            text = ids.sci_text(number) if shape == "sci_notation" else number + ".0"
            t.put(r, c, text, "d:" + shape)

    def numeric_stored(self, role: str, count: int) -> None:
        """XLSX only. The cell is stored as a number, so a reader sees 4.12346E+11."""
        t = self.t
        c = t.col(role)
        for r in self.sites(c, count, ok=lambda r: t.tags[r][c] == "v:solid"):
            t.tags[r][c] = "d:numeric_stored"
            t.stored[(r, c)] = "number"

    # ------------------------------------------------------------ free text
    def spans(
        self, kind: str, count: int, variants: tuple[str, ...] = (), own_percent: int = 0
    ) -> None:
        t, rng = self.t, self.rng
        c = t.col("collector_remarks")
        templates = [s for s in words.SLOT_TEMPLATES[kind] if s.isascii() or not self.latin_only]
        variants = variants or words.SPAN_VARIANTS.get(kind, ())
        for n, r in enumerate(self.sites(c, count, need_value=False)):
            variant = variants[n % len(variants)] if variants else ""
            value, span = self._slot(kind, variant, r, own_percent)
            before, after = pick(rng, templates).split("{x}")
            span.update(col=c, row=r, start=len(before), end=len(before) + len(value))
            t.put(r, c, before + value + after, "t:spans")
            t.spans.append(span)

    def _slot(self, kind: str, variant: str, r: int, own_percent: int) -> tuple[str, dict]:
        t, rng, pools = self.t, self.rng, self.pools
        if kind in ("mobile", "upi_mobile_handle"):
            own = None
            if "mobile" in t.keys and rng.randrange(100) < own_percent:
                own = t.keys["mobile"][r]
            mobile = own or pools.mobile.draw(lambda: ids.new_mobile(rng))
            if kind == "upi_mobile_handle":
                variant = "upi_handle"
                text = mobile
            else:
                variant = variant or pick(rng, words.TEXT_MOBILE_VARIANTS)
                text = ids.fmt_mobile(mobile, variant)
            span = {"class": "mobile", "variant": variant, "gated": True}
            if own:
                span["same_as_column"] = t.col("mobile")
            return text, span
        if kind == "pan":
            variant = variant or pick(rng, ("upper", "lower"))
            pan = pools.pan.draw(lambda: ids.new_pan(rng))
            return ids.fmt_pan(pan, variant), {"class": "pan", "variant": variant, "gated": True}
        if kind == "aadhaar":
            variant = variant or pick(rng, ids.AADHAAR_VARIANTS)
            a = pools.aadhaar.draw(lambda: _text_aadhaar(rng))
            text = ids.fmt_aadhaar(a, variant)
            return text, {"class": "aadhaar", "variant": variant, "gated": True}
        if kind == "email":
            variant = variant or pick(rng, ("lower", "upper"))
            first, last = person_name(rng, pick(rng, words.REGIONS), "M")
            e = pools.email.draw(lambda: ids.new_email(rng, first, last, words.EMAIL_DOMAINS))
            text = ids.fmt_email(e, variant)
            return text, {"class": "email", "variant": variant, "gated": True}
        if kind == "ifsc":
            variant = variant or pick(rng, ids.IFSC_VARIANTS)
            code = ids.new_ifsc(rng, pick(rng, words.BANK_CODES))
            return ids.fmt_ifsc(code, variant), {"class": "ifsc", "variant": variant, "gated": True}
        if kind in NOT_GATED:
            return self._not_gated(kind), {"class": kind, "gated": False}
        return self._lookalike(kind)

    def _not_gated(self, kind: str) -> str:
        rng = self.rng
        region = pick(rng, words.REGIONS)
        if kind == "name_in_text":
            return " ".join(person_name(rng, region, "M"))
        if kind == "address_in_text":
            city = pick(rng, words.CITIES[region])[0]
            return address_base(rng, region, city).replace(", ", " ")
        if kind == "bank_account_bare_in_text":
            return ids.new_account(rng, 13 + rng.randrange(4))
        if kind == "pan_with_inner_spaces":
            pan = self.pools.pan.draw(lambda: ids.new_pan(rng))
            return f"{pan[:5]} {pan[5:9]} {pan[9]}"
        if kind == "landline":
            return f"0{pick(rng, LANDLINE_CODES)}-{pick(rng, '2345')}{ids.digits(rng, 7)}"
        first = pick(rng, words.MALE[region]).lower()
        return f"{first}{rng.randrange(10, 99)}@{pick(rng, words.UPI_HANDLES)}"

    def _lookalike(self, kind: str) -> tuple[str, dict]:
        rng = self.rng
        span: dict = {"kind": "lookalike", "lookalike_kind": kind}
        if kind in ("ticket_12_digits", "loan_id_in_text"):
            text = pick(rng, "2345678") + ids.digits(rng, 11)
            span["resembles"] = "aadhaar"
            span["checksum_passes"] = ids.verhoeff_ok(text)
        elif kind == "reference_10_digits_starting_1_to_5":
            text = pick(rng, "12345") + ids.digits(rng, 9)
            span["resembles"] = "mobile"
        elif kind == "reference_10_digits_starting_6_to_9":
            text = self.pools.mobile.draw(lambda: ids.new_mobile(rng))
            span["resembles"] = "mobile"
            span["undecidable"] = True
        elif kind == "amount_lakh_commas":
            text = indian_group(1000 * (100 + rng.randrange(4900)))
        elif kind == "date_followed_by_number":
            d = self.t.as_of - timedelta(days=rng.randrange(300))
            text = f"{fmt_date(d, 'dmy_dash')} {ids.digits(rng, 4)} {ids.digits(rng, 4)}"
            span["resembles"] = "aadhaar"
            tail = text[6:].replace(" ", "")
            span["checksum_passes"] = ids.verhoeff_ok(tail)
        elif kind == "number_13_to_16_digits":
            text = pick(rng, "123456789") + ids.digits(rng, 12 + rng.randrange(4))
        elif kind == "gstin":
            pan = self.pools.pan.draw(lambda: ids.new_pan(rng, pick(rng, "CFP")))
            state = f"{1 + rng.randrange(37):02d}"
            text = f"{state}{pan}{1 + rng.randrange(9)}Z{pick(rng, ids.LETTERS + ids.DIGITS)}"
            span["embeds"] = "pan"
        else:
            raise ValueError(kind)
        return text, span

    # ------------------------------------------------------------ whole rows
    def reserve_rows(self, count: int, start: int) -> list[int]:
        """Set rows aside. Nothing is planted in them. They later become exact copies."""
        rows: list[int] = []
        while len(rows) < count:
            r = start + self.rng.randrange(self.n - start)
            if r not in self.t.protected_rows:
                self.t.protected_rows.add(r)
                rows.append(r)
        return rows

    def copy_rows(self, targets: list[int]) -> None:
        """Overwrite each reserved row with a copy of a row that has nothing planted in it."""
        t = self.t
        width = len(t.columns)
        remarks = t.col("collector_remarks") if t.has("collector_remarks") else None
        taken: set[int] = set()
        for target in targets:
            tries = 0
            while True:
                tries += 1
                if tries > 200_000:
                    raise GeneratorError("no untouched row left to copy")
                source = self.rng.randrange(self.n)
                if source in t.protected_rows or source in taken:
                    continue
                if any((source, c) in self.used for c in range(width)):
                    continue
                if remarks is not None and t.cells[source][remarks] != "":
                    continue
                break
            taken.add(source)
            t.cells[target] = list(t.cells[source])
            t.tags[target] = list(t.tags[source])
            for store in (t.dates, t.fmts, t.nums):
                for values in store.values():
                    values[target] = values[source]
            for values in t.keys.values():
                values[target] = values[source]
            t.copies[target] = source

    def ragged(self, variant: str, count: int) -> None:
        rows: list[int] = []
        while len(rows) < count:
            r = self.rng.randrange(self.n)
            if r not in self.t.ragged and r not in self.t.protected_rows:
                self.t.ragged[r] = variant
                rows.append(r)


def _text_aadhaar(rng: Random) -> str:
    """An Aadhaar for use inside text. Never one a reader would take for 91 plus a mobile."""
    while True:
        a = ids.new_aadhaar(rng)
        if not (a.startswith("91") and a[2] in "6789"):
            return a


def add_total_row(tape: Tape, variant: str, label: str | None) -> None:
    """Append a total row at the foot. It stays in the file as a data row and is flagged in
    the manifest. No row or cell count holds it (spec decision D29), so its cells carry
    notes and no defect."""
    width = len(tape.columns)
    r = len(tape.cells)
    tape.cells.append([""] * width)
    tape.tags.append(["m:blank_total_row"] * width)
    for store in (tape.dates, tape.fmts, tape.nums):
        for values in store.values():
            values.append(None)
    for values in tape.keys.values():
        values.append(None)
    if label is not None:
        c = tape.col("loan_id")
        tape.cells[r][c] = label
        tape.tags[r][c] = "t:total_label"
        tape.keys["loan_id"][r] = label.upper()
    sum_roles = ["sanctioned_amount"]
    if variant == "sum_row":
        sum_roles += ["disbursed_amount", "emi_amount"]
    for role in sum_roles:
        c = tape.col(role)
        total = sum(v for v in tape.nums[c] if v is not None)
        tape.cells[r][c] = fmt_hundredths(total, False)
        tape.tags[r][c] = "t:total_sum"
        tape.nums[c][r] = total
        if tape.columns[c].stored == "number":
            tape.stored[(r, c)] = "number"
    tape.total_rows[r] = variant
    tape.protected_rows.add(r)
