# SPDX-License-Identifier: Apache-2.0
"""A clean retail loan tape, as an Indian lender's MIS extract would hold it.

Everything here is internally consistent: sanction on or before disbursal, disbursal before
maturity, disbursed not above sanctioned, every date in an as-of roled column on or before
the as-of date, every ID drawn without replacement. Defects are added later by `plant.py`.
Only whole-number arithmetic touches a value, so every machine writes the same bytes.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from random import Random

from prepgate_synth import ids, words
from prepgate_synth.tape import Column, Tape, fmt_date, fmt_hundredths, pick, stream, weighted

SPEC_PAN = "ABCPK1234L"  # named by spec scenario 2. Never drawn for another customer.


def _lookalike(resembles: str, kind: str) -> dict:
    return {"kind": "lookalike", "resembles": resembles, "lookalike_kind": kind}


def _pii(cls: str) -> dict:
    return {"kind": "pii", "class": cls}


def _quasi(cls: str) -> dict:
    return {"kind": "quasi", "class": cls}


_CLEAN = {"kind": "clean"}

# role: (type, truth, protected, leakage_suspect, always two decimals)
MODEL: dict[str, tuple[str, dict, bool, bool, bool]] = {
    "loan_id": ("id", _lookalike("aadhaar", "loan_number_12_digits_random"), False, False, False),
    "customer_id": (
        "id",
        _lookalike("mobile", "customer_id_10_digits_starting_1_to_5"),
        False,
        False,
        False,
    ),
    "application_no": (
        "id",
        _lookalike("bank_account", "application_number_under_non_account_header"),
        False,
        False,
        False,
    ),
    "product": ("category", _CLEAN, False, False, False),
    "scheme": ("category", _CLEAN, False, False, False),
    "branch_code": ("code", _CLEAN, False, False, False),
    "branch_manager_name": ("text", _pii("name"), False, False, False),
    "state": ("category", _lookalike("name", "state_name"), False, False, False),
    "city": ("category", _lookalike("name", "city_name"), False, False, False),
    "pin_code": ("code", _quasi("pin_code"), False, False, False),
    "customer_name": ("text", _pii("name"), False, False, False),
    "date_of_birth": ("date", _quasi("dob"), False, False, False),
    "gender": ("category", _quasi("gender"), True, False, False),
    "marital_status": ("category", _CLEAN, True, False, False),
    "occupation": ("category", _CLEAN, False, False, False),
    "monthly_income": ("amount", _CLEAN, False, False, False),
    "pan": ("id", _pii("pan"), False, False, False),
    "aadhaar": ("id", _pii("aadhaar"), False, False, False),
    "mobile": ("id", _pii("mobile"), False, False, False),
    "email": ("text", _pii("email"), False, False, False),
    "address": ("text", _pii("address"), False, False, False),
    "bank_account": ("id", _pii("bank_account"), False, False, False),
    "ifsc": ("code", _pii("ifsc"), False, False, False),
    "sanction_date": ("date", _CLEAN, False, False, False),
    "disbursal_date": ("date", _CLEAN, False, False, False),
    "first_emi_date": ("date", _CLEAN, False, False, False),
    "maturity_date": ("date", _CLEAN, False, False, False),
    "sanctioned_amount": ("amount", _CLEAN, False, False, False),
    "disbursed_amount": ("amount", _CLEAN, False, False, False),
    "interest_rate": ("decimal", _CLEAN, False, False, True),
    "tenure_months": ("integer", _CLEAN, False, False, False),
    "emi_amount": ("amount", _CLEAN, False, False, False),
    "outstanding_principal": ("amount", _CLEAN, False, False, True),
    "dpd": ("integer", _CLEAN, False, False, False),
    "asset_classification": ("category", _CLEAN, False, False, False),
    "bureau_score": ("integer", _CLEAN, False, False, False),
    "last_payment_date": ("date", _CLEAN, False, False, False),
    "collection_status": ("category", _CLEAN, False, True, False),
    "write_off_date": ("date", _CLEAN, False, True, False),
    "closure_date": ("date", _CLEAN, False, True, False),
    "settlement_flag": ("boolean", _CLEAN, False, True, False),
    "collector_remarks": ("text", {"kind": "free_text"}, False, False, False),
    "converted_flag": ("boolean", _CLEAN, False, False, False),
}
MODEL["collector_remarks"] = ("free_text", {"kind": "free_text"}, False, False, False)
DATE_ROLES = tuple(r for r, m in MODEL.items() if m[0] == "date")
NUMBER_ROLES = tuple(r for r, m in MODEL.items() if m[0] in ("amount", "integer", "decimal"))
NATIVE_DATE_ROLES = ("sanction_date", "disbursal_date")

PAN_MIX = (("upper", 86), ("lower", 8), ("lower_trailing_space", 4), ("upper_leading_space", 2))
AADHAAR_MIX = (("solid", 60), ("spaced_4_4_4", 25), ("hyphen_4_4_4", 15))
MOBILE_MIX = (
    ("plain", 70),
    ("plus91", 6),
    ("plus91_space", 4),
    ("plus91_hyphen", 3),
    ("paren_plus91", 2),
    ("prefix_91", 5),
    ("prefix_0", 4),
    ("split_5_5", 3),
    ("split_3_3_4", 2),
    ("split_4_3_3", 1),
)
EMAIL_MIX = (("lower", 88), ("upper", 6), ("mixed_case", 6))
IFSC_MIX = (("upper", 92), ("lower", 8))
NAME_MIX = (("title_case", 62), ("upper_case", 20), ("initials", 10), ("with_honorific", 8))
ADDRESS_MIX = (("with_pin", 60), ("without_pin", 25), ("upper_case", 8), ("care_of", 7))
ACCOUNT_LENGTHS = (
    (9, 3),
    (10, 4),
    (11, 14),
    (12, 14),
    (13, 10),
    (14, 24),
    (15, 10),
    (16, 14),
    (17, 4),
    (18, 3),
)
# Variant ids are not cell text. A manifest must never repeat a cell value, gender included.
GENDER_TAG = {"M": "v:class_m", "F": "v:class_f", "T": "v:class_other"}
PRODUCT_MIX = tuple((code, spec[0]) for code, spec in words.PRODUCTS.items())
REGION_MIX = (("N", 28), ("S", 28), ("E", 18), ("W", 26))


@dataclass(frozen=True)
class Style:
    """How one lender's extract names and writes its columns."""

    order: tuple[str, ...]
    headers: dict[str, str]
    date_fmt: dict[str, str]
    yes_no: tuple[str, str] = ("Y", "N")
    gender: tuple[str, str, str] = ("M", "F", "T")
    latin_only: bool = False
    native_xlsx: bool = False
    header_kinds: dict[str, str] = field(default_factory=dict)


def add_months(d: date, months: int) -> date:
    total = d.year * 12 + d.month - 1 + months
    year, month = divmod(total, 12)
    month += 1
    last = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(d.day, last))


def person_name(rng: Random, region: str, gender: str) -> tuple[str, str]:
    pool = words.MALE[region] if gender != "F" else words.FEMALE[region]
    return pick(rng, pool), pick(rng, words.SURNAMES[region])


def locality(rng: Random, region: str) -> str:
    return f"{pick(rng, words.LOCALITY_HEAD)} {pick(rng, words.LOCALITY_TAIL[region])}"


def address_base(rng: Random, region: str, city: str) -> str:
    """A street address with no PIN code. Door numbers and names are random pairings."""
    door = str(1 + rng.randrange(240))
    if rng.random() < 0.3:
        door += f"/{1 + rng.randrange(20)}"
    shape = rng.randrange(16)
    area = locality(rng, region)
    if shape < 6:
        return f"No. {door}, {pick(rng, words.STREETS)}, {area}, {city}"
    if shape < 9:
        flat = 100 + rng.randrange(900)
        return f"Flat {flat}, {pick(rng, words.BUILDINGS)}, {area}, {city}"
    if shape < 12:
        return f"H.No {door}, {area}, {pick(rng, words.LANDMARKS)}, {city}"
    if shape < 15:
        return f"Plot {door}, {pick(rng, words.STREETS)}, {area}, {city}"
    return f"Vill. {pick(rng, words.VILLAGES)}, Post {pick(rng, words.VILLAGES)}, Dist. {city}"


def org_name(rng: Random) -> str:
    tail = pick(rng, words.ORG_TAIL)
    name = f"{pick(rng, words.ORG_HEAD)} {pick(rng, words.ORG_BODY)}"
    return f"{name} {tail}" if tail else name


class Unique:
    """Draw without replacement, so no ID repeats by accident."""

    def __init__(self, *banned: str) -> None:
        self.seen: set[str] = set(banned)

    def draw(self, make):
        while True:
            value = make()
            if value not in self.seen:
                self.seen.add(value)
                return value


class Pools:
    """Shared ID pools for one tape, so planted values never collide with clean ones."""

    def __init__(self) -> None:
        self.pan = Unique(SPEC_PAN)
        self.aadhaar = Unique()
        self.mobile = Unique()
        self.account = Unique()
        self.loan = Unique()
        self.customer = Unique()
        self.application = Unique()
        self.email = Unique()


def build_loan_tape(
    name: str,
    n: int,
    seed: int,
    style: Style,
    *,
    as_of: date,
    months: int,
    gap_months: tuple[tuple[int, int], ...] = (),
    remark_percent: int = 12,
) -> tuple[Tape, Pools]:
    rng = stream(seed, name, "loans")
    fx = stream(seed, name, "formats")
    pools = Pools()
    roles = style.order
    out: dict[str, list[str]] = {r: [] for r in MODEL}
    tag: dict[str, list[str | None]] = {r: [] for r in MODEL}
    day_of: dict[str, list[date | None]] = {r: [] for r in DATE_ROLES}
    num_of: dict[str, list[int | None]] = {r: [] for r in NUMBER_ROLES}
    keys: dict[str, list[str | None]] = {"loan_id": [], "customer_id": [], "mobile": []}
    yes, no = style.yes_no
    dfmt = style.date_fmt

    # Coverage months, oldest first. Gap months hold no disbursal.
    first = add_months(date(as_of.year, as_of.month, 1), -(months - 1))
    all_months = [add_months(first, k) for k in range(months)]
    live_months = [m for m in all_months if (m.year, m.month) not in gap_months]

    # Branches. Each has a fixed code, city and manager.
    n_branches = max(6, min(400, n // 250))
    code_pool = Unique()
    branches = []
    for k in range(n_branches):
        region = weighted(rng, REGION_MIX)
        city, state, pin_head = pick(rng, words.CITIES[region])
        # Every other branch code starts with a zero, as codes in core banking systems do.
        top = 999 if k % 2 == 0 else 9999
        code = code_pool.draw(lambda top=top: f"{1 + rng.randrange(top):04d}")
        first_name, last_name = person_name(rng, region, "F" if rng.random() < 0.3 else "M")
        upper = rng.random() < 0.15
        manager = f"{first_name} {last_name}"
        branches.append(
            (
                code,
                region,
                city,
                state,
                pin_head,
                manager.upper() if upper else manager,
                "v:upper_case" if upper else "v:title_case",
            )
        )

    customers: list[tuple] = []

    def new_customer(branch: tuple) -> tuple:
        _, region, city, state, pin_head, _, _ = branch
        g = rng.random()
        gender = "F" if g < 0.38 else ("T" if g < 0.383 else "M")
        first_name, last_name = person_name(rng, region, gender)
        script = None
        if style.latin_only:
            if rng.random() < 0.05:
                first_name = pick(rng, words.ACCENT_FIRST)
                last_name = pick(rng, words.ACCENT_LAST)
                script = "latin_accent"
        elif region in words.SCRIPT_NAMES and rng.random() < 0.06:
            firsts, lasts = words.SCRIPT_NAMES[region]
            script = f"{pick(rng, firsts)} {pick(rng, lasts)}"
        age_days = 21 * 365 + rng.randrange(44 * 365)
        dob = as_of - timedelta(days=age_days)
        pin = pin_head + ids.digits(rng, 3)
        base = address_base(rng, region, city)
        if script and not style.latin_only and rng.random() < 0.4:
            base = (
                f"No. {1 + rng.randrange(200)}, {pick(rng, words.SCRIPT_LOCALITY[region])}, {city}"
            )
        length = int(weighted(rng, tuple((str(k), w) for k, w in ACCOUNT_LENGTHS)))
        zeros = 1 + rng.randrange(3) if rng.random() < 0.04 else 0
        account = pools.account.draw(lambda: ids.new_account(rng, length, zeros))
        bank = pick(rng, words.BANK_CODES)
        email = ""
        if rng.random() < 0.8:
            email = pools.email.draw(
                lambda: ids.new_email(rng, first_name, last_name, words.EMAIL_DOMAINS)
            )
        return (
            pools.customer.draw(lambda: words_digit(rng, "12345") + ids.digits(rng, 9)),
            first_name,
            last_name,
            script,
            gender,
            dob,
            weighted(rng, (("Married", 62), ("Single", 30), ("Divorced", 4), ("Widowed", 4))),
            pick(rng, words.OCCUPATIONS),
            pick(rng, words.INCOME_STEPS) * 100,
            pools.pan.draw(lambda: ids.new_pan(rng)) if rng.random() < 0.98 else "",
            pools.aadhaar.draw(lambda: ids.new_aadhaar(rng)) if rng.random() < 0.97 else "",
            pools.mobile.draw(lambda: ids.new_mobile(rng)),
            email,
            base,
            city,
            state,
            pin,
            account,
            "v:leading_zeros" if zeros else "v:solid",
            ids.new_ifsc(rng, bank),
            region,
        )

    blank = "m:blank_structural"
    for i in range(n):
        branch = pick(rng, branches)
        if customers and rng.random() < 0.06:
            cust = pick(rng, customers)
        else:
            cust = new_customer(branch)
            customers.append(cust)
        (
            cid,
            first_name,
            last_name,
            script,
            gender,
            dob,
            marital,
            occupation,
            income,
            pan,
            aadhaar,
            mobile,
            email,
            base,
            city,
            state,
            pin,
            account,
            account_tag,
            ifsc,
            region,
        ) = cust

        # ---- loan facts
        product = weighted(rng, PRODUCT_MIX)
        _, lo, hi, tenures, (rate_lo, rate_hi) = words.PRODUCTS[product]
        month = live_months[i] if i < len(live_months) else pick(rng, live_months)
        last_day = (add_months(month, 1) - timedelta(days=1)).day
        if month.year == as_of.year and month.month == as_of.month:
            last_day = as_of.day
        disbursal = date(month.year, month.month, 1 + rng.randrange(last_day))
        sanction = disbursal - timedelta(days=0 if rng.random() < 0.25 else 1 + rng.randrange(14))
        tenure = pick(rng, tenures)
        emi_day = pick(rng, (1, 5, 7, 10, 15))
        first_emi = add_months(date(disbursal.year, disbursal.month, emi_day), 1)
        if (first_emi - disbursal).days < 20:
            first_emi = add_months(first_emi, 1)
        maturity = add_months(first_emi, tenure - 1)
        step = lo + rng.randrange(hi - lo + 1)
        sanctioned = words.AMOUNT_STEPS[step]
        if step + 1 < len(words.AMOUNT_STEPS) and rng.random() < 0.5:
            gap = words.AMOUNT_STEPS[step + 1] - sanctioned
            sanctioned += 1000 * rng.randrange(max(1, gap // 1000))
        disbursed = sanctioned
        if rng.random() < 0.3:
            disbursed = sanctioned * (80 + rng.randrange(20)) // 100 // 500 * 500
        rate_bp = rate_lo + 25 * rng.randrange((rate_hi - rate_lo) // 25 + 1)
        emi = sanctioned * (120000 + rate_bp * tenure) // (120000 * tenure)
        paid = max(0, (as_of.year - first_emi.year) * 12 + as_of.month - first_emi.month)
        u = rng.random()
        if maturity <= as_of:
            status = "closed"
        elif u < 0.08 and paid >= 3:
            status = "preclosed"
        elif u < 0.095 and paid >= 6:
            status = "written_off"
        else:
            status = "active"

        closure = write_off = last_paid = None
        dpd = 0
        if status == "closed":
            closure = min(as_of, maturity + timedelta(days=rng.randrange(6)))
            last_paid = closure
        elif status == "preclosed":
            span = max(1, (as_of - first_emi).days)
            closure = as_of - timedelta(days=rng.randrange(span))
            last_paid = closure
        elif status == "written_off":
            dpd = 180 + rng.randrange(700)
            span = max(1, min(400, (as_of - first_emi).days))
            write_off = as_of - timedelta(days=rng.randrange(span))
        else:
            v = rng.randrange(1000)
            if v >= 975:
                dpd = 91 + rng.randrange(300)
            elif v >= 950:
                dpd = 61 + rng.randrange(30)
            elif v >= 900:
                dpd = 31 + rng.randrange(30)
            elif v >= 820:
                dpd = 1 + rng.randrange(30)
            if paid >= 1:
                last_paid = max(disbursal, as_of - timedelta(days=rng.randrange(31) + dpd))
        if status in ("closed", "preclosed"):
            outstanding = 0
        else:
            share = max(25, max(tenure - paid, 1) * 100 // tenure)
            # Hundredths of a rupee. A few paise under the share, never above the disbursed amount.
            outstanding = disbursed * share - rng.randrange(100)
        if dpd == 0:
            asset = "STD"
        elif dpd <= 30:
            asset = "SMA0"
        elif dpd <= 60:
            asset = "SMA1"
        elif dpd <= 90:
            asset = "SMA2"
        else:
            asset = "SUB" if dpd <= 455 else "DBT"
        if status == "written_off":
            collection = "Written Off"
        elif status != "active":
            collection = "Closed"
        elif dpd == 0:
            collection = "Current"
        else:
            collection = pick(rng, ("Follow-up", "PTP", "Field Visit", "Legal"))
        settled = status == "written_off" and rng.random() < 0.3

        # ---- cells
        loan_id = pools.loan.draw(lambda: words_digit(rng, "23456789") + ids.digits(rng, 11))
        out["loan_id"].append(loan_id)
        tag["loan_id"].append(None)
        keys["loan_id"].append(loan_id)
        out["customer_id"].append(cid)
        tag["customer_id"].append(None)
        keys["customer_id"].append(cid)
        out["application_no"].append(
            pools.application.draw(lambda: words_digit(rng, "123456789") + ids.digits(rng, 10))
        )
        out["product"].append(product)
        out["scheme"].append(pick(rng, words.SCHEMES[product]))
        out["branch_code"].append(branch[0])
        out["branch_manager_name"].append(branch[5])
        tag["branch_manager_name"].append(branch[6])
        out["state"].append(state)
        out["city"].append(city)
        out["pin_code"].append(pin)
        tag["pin_code"].append("v:six_digits")

        if script == "latin_accent":
            out["customer_name"].append(f"{first_name} {last_name}")
            tag["customer_name"].append("v:latin_accent")
        elif script:
            out["customer_name"].append(script)
            tag["customer_name"].append("v:non_ascii")
        else:
            variant = weighted(fx, NAME_MIX)
            if variant == "title_case":
                text = f"{first_name} {last_name}"
            elif variant == "upper_case":
                text = f"{first_name} {last_name}".upper()
            elif variant == "initials":
                text = (
                    f"{first_name[0]} {last_name}"
                    if fx.random() < 0.5
                    else f"{first_name} {last_name[0]}."
                )
            else:
                text = f"{pick(fx, words.HONORIFIC[gender])} {first_name} {last_name}"
            out["customer_name"].append(text)
            tag["customer_name"].append("v:" + variant)

        out["date_of_birth"].append(fmt_date(dob, dfmt["date_of_birth"]))
        tag["date_of_birth"].append(None)
        day_of["date_of_birth"].append(dob)
        out["gender"].append(style.gender["MFT".index(gender)])
        tag["gender"].append(GENDER_TAG[gender])
        out["marital_status"].append(marital)
        out["occupation"].append(occupation)
        out["monthly_income"].append(str(income // 100))
        num_of["monthly_income"].append(income)

        if pan:
            variant = weighted(fx, PAN_MIX)
            out["pan"].append(ids.fmt_pan(pan, variant))
            tag["pan"].append("v:" + variant)
        else:
            out["pan"].append("")
            tag["pan"].append(blank)
        if aadhaar:
            variant = weighted(fx, AADHAAR_MIX)
            out["aadhaar"].append(ids.fmt_aadhaar(aadhaar, variant))
            tag["aadhaar"].append("v:" + variant)
        else:
            out["aadhaar"].append("")
            tag["aadhaar"].append(blank)
        variant = weighted(fx, MOBILE_MIX)
        out["mobile"].append(ids.fmt_mobile(mobile, variant))
        tag["mobile"].append("v:" + variant)
        keys["mobile"].append(mobile)
        if email:
            variant = weighted(fx, EMAIL_MIX)
            out["email"].append(ids.fmt_email(email, variant))
            tag["email"].append("v:" + variant)
        else:
            out["email"].append("")
            tag["email"].append(blank)

        variant = weighted(fx, ADDRESS_MIX)
        if not base.isascii():
            variant = "non_ascii"
            text = f"{base} - {pin}"
        elif variant == "with_pin":
            text = f"{base} - {pin}" if fx.random() < 0.6 else f"{base}, PIN {pin}"
        elif variant == "without_pin":
            text = base
        elif variant == "upper_case":
            text = f"{base} {pin}".upper()
        else:
            text = f"C/o {pick(fx, words.MALE[region])[0]} {last_name}, {base} - {pin}"
        out["address"].append(text)
        tag["address"].append("v:" + variant)

        if account_tag == "v:solid" and len(account) in (12, 16) and fx.random() < 0.06:
            spaced = " ".join(account[k : k + 4] for k in range(0, len(account), 4))
            out["bank_account"].append(spaced)
            tag["bank_account"].append("v:spaced")
        else:
            out["bank_account"].append(account)
            tag["bank_account"].append(account_tag)
        variant = weighted(fx, IFSC_MIX)
        out["ifsc"].append(ids.fmt_ifsc(ifsc, variant))
        tag["ifsc"].append("v:" + variant)

        for role, day in (
            ("sanction_date", sanction),
            ("disbursal_date", disbursal),
            ("first_emi_date", first_emi),
            ("maturity_date", maturity),
            ("last_payment_date", last_paid),
            ("write_off_date", write_off),
            ("closure_date", closure),
        ):
            day_of[role].append(day)
            if day is None:
                out[role].append("")
                tag[role].append(blank)
            else:
                out[role].append(fmt_date(day, dfmt[role]))
                tag[role].append(None)

        for role, value, decimals in (
            ("sanctioned_amount", sanctioned * 100, False),
            ("disbursed_amount", disbursed * 100, False),
            ("interest_rate", rate_bp, True),
            ("tenure_months", tenure * 100, False),
            ("emi_amount", emi * 100, False),
            ("outstanding_principal", outstanding, True),
            ("dpd", dpd * 100, False),
        ):
            out[role].append(fmt_hundredths(value, decimals))
            num_of[role].append(value)
        if rng.random() < 0.08:
            out["bureau_score"].append("")
            tag["bureau_score"].append(blank)
            num_of["bureau_score"].append(None)
        else:
            score = 300 + rng.randrange(601) if rng.random() < 0.3 else 650 + rng.randrange(200)
            out["bureau_score"].append(str(score))
            tag["bureau_score"].append(None)
            num_of["bureau_score"].append(score * 100)
        out["asset_classification"].append(asset)
        out["collection_status"].append(collection)
        out["settlement_flag"].append(yes if settled else no)
        out["converted_flag"].append(yes if rng.random() < 0.12 else no)

        if rng.randrange(100) < remark_percent:
            v = fx.randrange(20)
            if style.latin_only and v < 3:
                text = pick(fx, words.ACCENT_REMARKS)
            elif not style.latin_only and v < 3:
                text = pick(fx, words.SCRIPT_REMARKS)
            else:
                text = pick(fx, words.PLAIN_REMARKS)
            out["collector_remarks"].append(text)
            tag["collector_remarks"].append(None)
        else:
            out["collector_remarks"].append("")
            tag["collector_remarks"].append(blank)

    # ---- assemble in the style's column order
    columns = []
    for role in roles:
        kind, truth, protected, leakage, decimals = MODEL[role]
        column = Column(
            role=role,
            header=style.headers[role],
            type=kind,
            truth=dict(truth),
            header_kind=style.header_kinds.get(role, "plain"),
            protected=protected,
            leakage_suspect=leakage,
            date_fmt=dfmt.get(role),
            decimals=decimals,
        )
        if style.native_xlsx:
            if role in NUMBER_ROLES:
                column.stored = "number"
            elif role in NATIVE_DATE_ROLES:
                column.stored = "date"
        columns.append(column)
    tape = Tape(name=name, columns=columns, as_of=as_of, gap_months=gap_months)
    for role in roles:
        if not tag[role]:
            tag[role] = [None] * n
    tape.cells = [list(row) for row in zip(*(out[r] for r in roles), strict=True)]
    tape.tags = [list(row) for row in zip(*(tag[r] for r in roles), strict=True)]
    for c, role in enumerate(roles):
        if role in day_of:
            tape.dates[c] = day_of[role]
            tape.fmts[c] = [dfmt[role] if d is not None else None for d in day_of[role]]
        if role in num_of:
            tape.nums[c] = num_of[role]
    tape.keys = keys
    tape.outcome_role = "converted_flag"
    tape.outcome_meaning = "converted"
    disbursal_col = tape.col("disbursal_date")
    for i in range(min(n, len(live_months))):
        tape.protected_cells.add((i, disbursal_col))
    return tape, pools


def words_digit(rng: Random, allowed: str) -> str:
    return allowed[rng.randrange(len(allowed))]
