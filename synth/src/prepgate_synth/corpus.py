# SPDX-License-Identifier: Apache-2.0
"""The column corpus: ten small tapes that give the PII gate enough columns to mean something.

Each tape is written the way a different system or team names its columns. The header lists
below were written for this generator from how lender extracts look in practice. They are
not taken from the engine's dictionaries, and they include abbreviations, odd spacing and
case, and headers that say nothing at all.

Line format: header | kind | header kind (plain when left out).
"""

from datetime import date, timedelta
from random import Random

from prepgate_synth import ids, words
from prepgate_synth.loans import (
    AADHAAR_MIX,
    ACCOUNT_LENGTHS,
    EMAIL_MIX,
    IFSC_MIX,
    MOBILE_MIX,
    NAME_MIX,
    PAN_MIX,
    Pools,
    Unique,
    add_months,
    address_base,
    locality,
    org_name,
    person_name,
)
from prepgate_synth.plant import Planter
from prepgate_synth.tape import Column, Tape, fmt_date, indian_group, pick, stream, weighted

ROWS = 2000
AS_OF = date(2026, 10, 31)
STALE_AS_OF = date(2026, 6, 30)

SPECS: dict[str, str] = {
    "corpus_01": """
APPL_ID|id
CUST_NAME|name
FATHER_NAME|name
CO_APPL_NAME|name
GUARANTOR_NM|name|abbreviated
RES_ADDR|address|abbreviated
PERM_ADDR|address|abbreviated
OFF_ADDR|address|abbreviated
GUAR_ADDR|address|abbreviated
PAN_NO|pan
CO_APPL_PAN|pan
AADHAAR_NO|aadhaar
CO_APPL_UID|aadhaar|abbreviated
MOB_NO|mobile|abbreviated
ALT_MOB|mobile|abbreviated
EMAIL_ID|email
OFF_EMAIL|email|abbreviated
SB_ACCT_NO|bank_account|abbreviated
IFSC_CD|ifsc|abbreviated
DISB_ACCT|bank_account|abbreviated
DISB_IFSC|ifsc|abbreviated
DOB|dob
PINCODE|pin_code
GENDER|gender
LOAN_ACCT_NO|la:loan12
UPI_REF_NO|la:upi_ref12
PAN_VERIFIED_FLG|la:flag:pan
EMPLOYER_NM|la:org
BRANCH_NAME|la:branch
DISB_DT|disbursal
LOAN_AMT|amount
FOS_REMARKS|remarks
""",
    "corpus_02": """
Application No|id
Customer Name|name
Father's Name|name
Spouse Name|name
Nominee Name|name
Reference 1 Name|name
Residence Address|address
Permanent Address|address
Office Address|address
Reference 1 Address|address
Nominee Address|address
PAN|pan
Nominee PAN|pan
Aadhaar Number|aadhaar
Spouse Aadhaar|aadhaar
Mobile Number|mobile
Alternate Contact|mobile
Reference 1 Phone|mobile
E-mail|email
Work E-mail|email
Bank Account Number|bank_account
IFSC|ifsc
Refund Account|bank_account
Refund IFSC|ifsc
Date of Birth|dob
Pin|pin_code
Sex|gender
Customer ID|la:cust10_seq
Receipt No|la:receipt
Aadhaar Consent|la:flag:aadhaar
Employer|la:org
City|la:city
Loan Amount|amount_commas
Collection Notes|remarks
""",
    "corpus_03": """
loanId|id
applicantName|name
coApplicantName|name
fatherName|name
rmName|name|abbreviated
currentAddress|address
permanentAddress|address
businessAddress|address
propertyAddress|address
panNumber|pan
coApplicantPan|pan
aadhaarNumber|aadhaar
coApplicantAadhaar|aadhaar
mobileNumber|mobile
whatsappNumber|mobile
emailAddress|email
coApplicantEmail|email
bankAccountNumber|bank_account
ifscCode|ifsc
nachAccountNumber|bank_account
nachIfsc|ifsc
dateOfBirth|dob
pinCode|pin_code
gender|gender
leadRefNumber|la:num10_15
dealerCode|la:code10
isMobileVerified|la:flag:mobile
employerName|la:org
state|la:state
sanctionedAmount|amount
callNotes|remarks
""",
    "corpus_04": """
ln_no|id|abbreviated
cust_nm|name|abbreviated
fthr_nm|name|abbreviated
gntr_nm|name|abbreviated
nom_nm|name|abbreviated
add1|address:line1|abbreviated
add2|address:line2|abbreviated
perm_add|address|abbreviated
off_add|address|abbreviated
pan_no|pan
gntr_pan|pan|abbreviated
uid_no|aadhaar|abbreviated
gntr_uid|aadhaar|abbreviated
mob|mobile|abbreviated
alt_mob|mobile|abbreviated
eml|email|abbreviated
alt_eml|email|abbreviated
ac_no|bank_account|abbreviated
ifsc|ifsc
gntr_ac_no|bank_account|abbreviated
gntr_ifsc|ifsc|abbreviated
dob|dob
pin|pin_code
sex|gender
old_ln_no|la:loan12
txn_ref|la:upi_ref12
brn_cd11|la:code11
eml_sent_flg|la:flag:email
emp_nm|la:org
amt|amount
rmk|remarks|abbreviated
""",
    "corpus_05": """
 Loan Ref |id|odd_format
CUSTOMER  NAME|name|odd_format
Father / Husband Name|name|odd_format
Co-Borrower|name
Name as per PAN|name
Address (Residence)|address|odd_format
Address (Office)|address|odd_format
ADDRESS  PERMANENT|address|odd_format
Mailing Addr.|address|odd_format
PAN #|pan|odd_format
Co-Borrower PAN #|pan|odd_format
Aadhaar / UID|aadhaar|odd_format
Co-Borrower UID|aadhaar
Mobile No.|mobile|odd_format
Mobile No. (Alt)|mobile|odd_format
e-mail id|email|odd_format
E-Mail (Office)|email|odd_format
A/c No.|bank_account|odd_format
IFS Code|ifsc
Repayment A/c|bank_account|odd_format
Repayment IFS|ifsc
D.O.B|dob|odd_format
PIN|pin_code
M/F|gender|odd_format
CIF No.|la:cust10_seq
Cheque Ref.|la:receipt
PAN Status|la:flag:pan
Firm Name|la:org
Branch|la:branch
Amt (Rs.)|amount_commas
Remarks / Feedback|remarks|odd_format
""",
    "corpus_06": """
col_1|id|meaningless
col_2|name|meaningless
cust_full_name|name
nominee|name
verifier_name|name
col_7|address|meaningless
res_address|address
emp_address|address
village_address|address
col_11|pan|meaningless
pan_card|pan
col_13|aadhaar|meaningless
aadhaar|aadhaar
col_15|mobile|meaningless
phone|mobile
col_17|email|meaningless
email|email
col_19|bank_account|meaningless
col_20|ifsc|meaningless
birth_dt|dob|abbreviated
col_22|pin_code|meaningless
col_23|bank_account:undecidable|meaningless
col_24|gender|meaningless
ifsc_code|ifsc
col_26|la:ref10_69|meaningless
col_27|la:loan12|meaningless
Field28|la:num10_15|meaningless
UDF3|remarks|meaningless
""",
    "corpus_07": """
FORACID|id|abbreviated
ACCT_NAME|name|abbreviated
JOINT_HOLDER_NAME|name
NOMINEE_NAME|name
INTRODUCER_NAME|name
BM_NAME|name|abbreviated
CUST_COMU_ADDR|address|abbreviated
CUST_PERM_ADDR|address|abbreviated
EMPLOYER_ADDR|address|abbreviated
NOMINEE_ADDR|address|abbreviated
PAN_GIR_NO|pan|abbreviated
JOINT_HOLDER_PAN|pan
UID_NUM|aadhaar|abbreviated
NOMINEE_UID|aadhaar|abbreviated
CUST_MOBILE|mobile
CUST_PHONE_2|mobile
CUST_EMAIL|email
JOINT_EMAIL|email
OPER_ACCT_NUM|bank_account|abbreviated
OPER_IFSC|ifsc|abbreviated
ECS_ACCT_NUM|bank_account|abbreviated
ECS_IFSC|ifsc|abbreviated
DATE_OF_BIRTH|dob
PIN_CODE|pin_code
CUST_SEX|gender
CIF_ID|la:num10_15
TRAN_ID|la:upi_ref12
KYC_UID_FLG|la:flag:aadhaar
SOL_DESC|la:branch
CITY_CODE_DESC|la:city
SANCT_LIM|amount
FREE_TEXT_1|remarks
""",
    "corpus_08": """
AgreementNo|id
BorrowerName|name
CoBorrowerName|name
GuarantorName|name
ReferenceName|name
CollectorName|name
BorrowerAddress|address
CoBorrowerAddress|address
GuarantorAddress|address
ReferenceAddress|address
AssetLocation|address
BorrowerPAN|pan
GuarantorPAN|pan
BorrowerAadhaar|aadhaar
GuarantorAadhaar|aadhaar
BorrowerMobile|mobile
GuarantorMobile|mobile
ReferenceMobile|mobile
BorrowerEmail|email
GuarantorEmail|email
RepaymentBankAc|bank_account
RepaymentIFSC|ifsc
GuarantorBankAc|bank_account
GuarantorIFSC|ifsc
BorrowerDOB|dob
Pincode|pin_code
BorrowerGender|gender
ReceiptNumber|la:receipt
ChassisCode|la:code10
RouteCode|la:code11
DealerName|la:org
State|la:state
OverdueAmount|amount
FieldVisitComments|remarks
""",
    "corpus_09": """
loan.id|id
cust.name|name
cust.father|name
coapp.name|name|abbreviated
ref.name|name|abbreviated
cust.addr.res|address|abbreviated
cust.addr.perm|address|abbreviated
cust.addr.off|address|abbreviated
coapp.addr|address|abbreviated
cust.pan|pan
coapp.pan|pan|abbreviated
cust.uid|aadhaar|abbreviated
coapp.uid|aadhaar|abbreviated
cust.mob|mobile|abbreviated
coapp.mob|mobile|abbreviated
cust.email|email
coapp.email|email|abbreviated
cust.acct|bank_account|abbreviated
cust.ifsc|ifsc
coapp.acct|bank_account|abbreviated
coapp.ifsc|ifsc|abbreviated
cust.dob|dob
cust.pin|pin_code
cust.gender|gender
cust.cif|la:cust10_seq
pmt.utr|la:upi_ref12
mob.dnd.flag|la:flag:mobile
emp.org|la:org
cust.city|la:city
loan.amt|amount
agent.notes|remarks
""",
    "corpus_10": """
Member ID|id
Member Name|name
Husband/Father Name|name|odd_format
Nominee|name
Group Leader|name
Centre Manager|name
Village Address|address
Present Address|address
KYC Address|address
Nominee Address|address
PAN / Form 60|pan|odd_format
Nominee PAN|pan
Aadhaar|aadhaar
Nominee Aadhaar|aadhaar
Mobile|mobile
Nominee Mobile|mobile
Email|email
Centre Email|email
Savings A/c|bank_account|odd_format
Bank IFSC|ifsc
Nominee A/c|bank_account|odd_format
Nominee IFSC|ifsc
Birth Date|dob
PIN Code|pin_code
Gender|gender
Old Loan No|la:loan12
Voucher No|la:receipt
Email Verified|la:flag:email
Centre Name|la:branch
District|la:city
Disbursement Date|disbursal
Loan Amount|amount
Renewed|outcome_single
Meeting Remarks|remarks
""",
}
CORPUS_NAMES = tuple(SPECS)
LOOKALIKES = {
    "loan12": ("id", "aadhaar", "loan_number_12_digits_random"),
    "upi_ref12": ("id", "aadhaar", "upi_reference_12_digits"),
    "cust10_seq": ("id", "mobile", "customer_id_10_digits_sequential_starting_6_to_9"),
    "num10_15": ("id", "mobile", "number_10_digits_starting_1_to_5"),
    "receipt": ("id", "bank_account", "receipt_number_under_non_account_header"),
    "code10": ("code", "pan", "code_10_chars_fourth_letter_outside_holder_set"),
    "code11": ("code", "ifsc", "code_11_chars_non_zero_fifth"),
    "flag": ("boolean", "", "class_named_flag"),
    "org": ("text", "name", "organisation_name"),
    "branch": ("text", "name", "branch_name"),
    "city": ("category", "name", "city_name"),
    "state": ("category", "name", "state_name"),
    "ref10_69": ("id", "mobile", "reference_10_digits_starting_6_to_9"),
}
DATE_STYLES = ("dmy_dash", "dmy_slash", "iso", "dmy_mon", "dmy_dot")
INVALID_PLAN = (
    ("pan", "too_short", 3),
    ("aadhaar", "bad_checksum", 4),
    ("mobile", "too_short", 3),
    ("email", "no_at", 3),
    ("ifsc", "letter_o_for_zero", 3),
    ("bank_account", "has_letters", 3),
)
DAMAGED_PLAN = (
    ("aadhaar", "sci_notation", 6),
    ("aadhaar", "float_suffix", 4),
    ("mobile", "float_suffix", 4),
    ("mobile", "sci_notation", 3),
    ("bank_account", "sci_notation", 4),
    ("bank_account", "float_suffix", 3),
)
SPAN_PLAN = (
    ("mobile", 60, 30),
    ("upi_mobile_handle", 6, 0),
    ("pan", 30, 0),
    ("aadhaar", 30, 0),
    ("email", 30, 0),
    ("ifsc", 30, 0),
    ("name_in_text", 5, 0),
    ("address_in_text", 5, 0),
    ("bank_account_bare_in_text", 5, 0),
    ("pan_with_inner_spaces", 5, 0),
    ("landline", 5, 0),
    ("upi_id", 5, 0),
    ("ticket_12_digits", 30, 0),
    ("reference_10_digits_starting_1_to_5", 20, 0),
    ("reference_10_digits_starting_6_to_9", 10, 0),
    ("amount_lakh_commas", 30, 0),
    ("date_followed_by_number", 15, 0),
    ("number_13_to_16_digits", 15, 0),
    ("loan_id_in_text", 15, 0),
    ("gstin", 15, 0),
)


def build_corpus_tape(name: str, seed: int) -> Tape:
    rng = stream(seed, name, "corpus")
    number = CORPUS_NAMES.index(name) + 1
    stale = name == "corpus_10"
    as_of = STALE_AS_OF if stale else AS_OF
    pools = Pools()
    lines = [x.split("|") for x in SPECS[name].strip("\n").split("\n")]
    people = [_person(rng) for _ in range(ROWS)]
    tape = Tape(name=name, columns=[], as_of=as_of)
    if stale:
        tape.manifest_as_of = AS_OF
        tape.notes.append("The as-of date to use is four months after the latest date in the file.")
    seen: dict[str, int] = {}
    columns, cells, tags = [], [], []
    for k, parts in enumerate(lines):
        header, kind = parts[0], parts[1]
        header_kind = parts[2] if len(parts) > 2 else "plain"
        base = kind.split(":")[0]
        seen[base] = seen.get(base, 0) + 1
        nth = seen[base]
        column, texts, marks, extra = _column(rng, pools, tape, kind, nth, number, people, as_of)
        column.header, column.header_kind = header, header_kind
        if nth > 1 and column.truth["kind"] == "pii":
            # A second contact or relative is often not on file.
            for r in range(ROWS):
                if rng.randrange(100) < 30:
                    texts[r], marks[r] = "", "m:blank_structural"
                    for values in extra.values():
                        values[r] = None
        columns.append(column)
        cells.append(texts)
        tags.append(marks)
        for store, values in extra.items():
            if store == "keys":
                tape.keys[column.role] = values
            else:
                getattr(tape, store)[k] = values
    tape.columns = columns
    tape.cells = [list(row) for row in zip(*cells, strict=True)]
    tape.tags = [list(row) for row in zip(*tags, strict=True)]
    for c, column in enumerate(columns):
        if column.role == "disbursal_date":
            tape.protected_cells.update((r, c) for r in range(24))

    planter = Planter(tape, pools, seed)
    for role, variant, count in INVALID_PLAN:
        planter.pii_invalid(role, variant, count)
    for role, shape, count in DAMAGED_PLAN:
        planter.pii_damaged(role, shape, count)
    for role in ("pan", "aadhaar", "mobile", "email", "name", "address"):
        for variant in ("na_upper", "dash", "null_upper"):
            planter.missing(role, variant, 3)
    for kind, count, own in SPAN_PLAN:
        planter.spans(kind, count, own_percent=own)
    for s in tape.spans:
        if "same_as_column" in s:
            c, r = s["same_as_column"], s["row"]
            tape.groups.append(
                {
                    "class": "mobile",
                    "members": [
                        {"col": c, "row": r, "variant": (tape.tags[r][c] or "v:")[2:]},
                        {
                            "col": s["col"],
                            "row": r,
                            "variant": s["variant"],
                            "start": s["start"],
                            "end": s["end"],
                        },
                    ],
                }
            )
    return tape


def _person(rng: Random) -> tuple:
    region = pick(rng, words.REGIONS)
    city, state, pin_head = pick(rng, words.CITIES[region])
    gender = "F" if rng.random() < 0.45 else "M"
    return region, city, state, pin_head + ids.digits(rng, 3), gender


def _name(rng: Random, region: str, gender: str, style: int) -> tuple[str, str]:
    first, last = person_name(rng, region, gender)
    if style == 3 and region in words.SCRIPT_NAMES and rng.random() < 0.25:
        firsts, lasts = words.SCRIPT_NAMES[region]
        return f"{pick(rng, firsts)} {pick(rng, lasts)}", "v:non_ascii"
    if style == 1:
        return f"{first} {last}".upper(), "v:upper_case"
    if style == 2:
        return f"{last} {first[0]}", "v:initials"
    variant = weighted(rng, NAME_MIX)
    if variant == "upper_case":
        return f"{first} {last}".upper(), "v:upper_case"
    if variant == "initials":
        return f"{first[0]}. {last}", "v:initials"
    if variant == "with_honorific":
        return f"{pick(rng, words.HONORIFIC[gender])} {first} {last}", "v:with_honorific"
    return f"{first} {last}", "v:title_case"


def _address(rng: Random, person: tuple, part: str, style: int) -> tuple[str, str]:
    region, city, _, pin, _ = person
    base = address_base(rng, region, city)
    if part == "line1":
        return base.rsplit(", ", 2)[0], "v:line_1"
    if part == "line2":
        return f"{locality(rng, region)}, {city} - {pin}", "v:line_2"
    if style == 3 and region in words.SCRIPT_LOCALITY and rng.random() < 0.2:
        return f"No. {1 + rng.randrange(200)}, {pick(rng, words.SCRIPT_LOCALITY[region])}", (
            "v:non_ascii"
        )
    if style == 1:
        return f"{base} {pin}".upper(), "v:upper_case"
    if style == 2 or rng.random() < 0.25:
        return base, "v:without_pin"
    return f"{base} - {pin}", "v:with_pin"


def _column(
    rng: Random,
    pools: Pools,
    tape: Tape,
    kind: str,
    nth: int,
    number: int,
    people: list[tuple],
    as_of: date,
) -> tuple[Column, list[str], list[str | None], dict]:
    base, _, arg = kind.partition(":")
    role = base if nth == 1 else f"{base}_{nth}"
    texts: list[str] = []
    marks: list[str | None] = []
    extra: dict = {}
    style = (number + nth) % 4
    single = nth == 2  # the second column of a class is written in one format only

    def make(type_: str, truth: dict) -> Column:
        return Column(role=role, header="", type=type_, truth=truth)

    if base == "id":
        prefix = pick(rng, ("PL", "BL", "TW", "LN", "AG", "MF"))
        start = rng.randrange(10_000, 900_000)
        texts = [f"{prefix}{start + i:08d}" for i in range(ROWS)]
        return make("id", {"kind": "clean"}), texts, [None] * ROWS, extra
    if base == "name":
        for person in people:
            text, mark = _name(rng, person[0], person[4] if nth == 1 else pick(rng, "MF"), style)
            texts.append(text)
            marks.append(mark)
        return make("text", {"kind": "pii", "class": "name"}), texts, marks, extra
    if base == "address":
        for person in people:
            text, mark = _address(rng, person, arg, style)
            texts.append(text)
            marks.append(mark)
        return make("text", {"kind": "pii", "class": "address"}), texts, marks, extra
    if base in ("pan", "aadhaar", "mobile", "email", "ifsc"):
        mixes = {
            "pan": PAN_MIX,
            "aadhaar": AADHAAR_MIX,
            "mobile": MOBILE_MIX,
            "email": EMAIL_MIX,
            "ifsc": IFSC_MIX,
        }
        keys: list[str | None] = []
        for person in people:
            variant = mixes[base][0][0] if single else weighted(rng, mixes[base])
            if base == "pan":
                text = ids.fmt_pan(pools.pan.draw(lambda: ids.new_pan(rng)), variant)
            elif base == "aadhaar":
                text = ids.fmt_aadhaar(pools.aadhaar.draw(lambda: ids.new_aadhaar(rng)), variant)
            elif base == "mobile":
                value = pools.mobile.draw(lambda: ids.new_mobile(rng))
                keys.append(value)
                text = ids.fmt_mobile(value, variant)
            elif base == "email":
                first, last = person_name(rng, person[0], person[4])
                value = pools.email.draw(
                    lambda first=first, last=last: ids.new_email(
                        rng, first, last, words.EMAIL_DOMAINS
                    )
                )
                text = ids.fmt_email(value, variant)
            else:
                text = ids.fmt_ifsc(ids.new_ifsc(rng, pick(rng, words.BANK_CODES)), variant)
            texts.append(text)
            marks.append("v:" + variant)
        if base == "mobile" and nth == 1:
            extra["keys"] = keys
        type_ = "text" if base == "email" else ("code" if base == "ifsc" else "id")
        return make(type_, {"kind": "pii", "class": base}), texts, marks, extra
    if base == "bank_account":
        lengths = tuple((str(k), w) for k, w in ACCOUNT_LENGTHS)
        for _ in people:
            length = int(weighted(rng, lengths))
            zeros = 1 + rng.randrange(2) if rng.random() < 0.05 else 0
            texts.append(
                pools.account.draw(
                    lambda length=length, zeros=zeros: ids.new_account(rng, length, zeros)
                )
            )
            marks.append("v:leading_zeros" if zeros else "v:solid")
        column = make("id", {"kind": "pii", "class": "bank_account"})
        column.undecidable = arg == "undecidable"
        return column, texts, marks, extra
    if base == "dob":
        label = DATE_STYLES[number % len(DATE_STYLES)]
        days = [as_of - timedelta(days=21 * 365 + rng.randrange(44 * 365)) for _ in people]
        column = make("date", {"kind": "quasi", "class": "dob"})
        column.role, column.date_fmt = "date_of_birth", label
        extra = {"dates": list(days), "fmts": [label] * ROWS}
        return column, [fmt_date(d, label) for d in days], [None] * ROWS, extra
    if base == "disbursal":
        label = DATE_STYLES[(number + 2) % len(DATE_STYLES)]
        first = add_months(date(as_of.year, as_of.month, 1), -23)
        days = []
        for i in range(ROWS):
            month = add_months(first, i if i < 24 else rng.randrange(24))
            days.append(date(month.year, month.month, 1 + rng.randrange(28)))
        column = make("date", {"kind": "clean"})
        column.role, column.date_fmt = "disbursal_date", label
        extra = {"dates": list(days), "fmts": [label] * ROWS}
        return column, [fmt_date(d, label) for d in days], [None] * ROWS, extra
    if base == "pin_code":
        column = make("code", {"kind": "quasi", "class": "pin_code"})
        return column, [p[3] for p in people], ["v:six_digits"] * ROWS, extra
    if base == "gender":
        words_ = (("M", "F"), ("Male", "Female"), ("MALE", "FEMALE"))[number % 3]
        column = make("category", {"kind": "quasi", "class": "gender"})
        column.protected = True
        marks = ["v:class_m" if p[4] == "M" else "v:class_f" for p in people]
        return column, [words_["MF".index(p[4])] for p in people], marks, extra
    if base in ("amount", "amount_commas"):
        values = [pick(rng, words.AMOUNT_STEPS[2:18]) * 100 for _ in people]
        column = make("amount", {"kind": "clean"})
        column.role = "sanctioned_amount"
        if base == "amount_commas":
            texts = [indian_group(v // 100) for v in values]
            marks = [
                "f:EXD-004:" + ("indian_grouping" if v >= 10_000_000 else "grouping_below_lakh")
                for v in values
            ]
        else:
            texts, marks = [str(v // 100) for v in values], [None] * ROWS
        return column, texts, marks, {"nums": values}
    if base == "outcome_single":
        tape.outcome_role, tape.outcome_meaning = "renewed_flag", "topped_up"
        column = make("boolean", {"kind": "clean"})
        column.role = "renewed_flag"
        return column, ["N"] * ROWS, [None] * ROWS, extra
    if base == "remarks":
        for _ in people:
            if rng.randrange(100) < 15:
                pool = words.SCRIPT_REMARKS if rng.randrange(10) == 0 else words.PLAIN_REMARKS
                texts.append(pick(rng, pool))
                marks.append(None)
            else:
                texts.append("")
                marks.append("m:blank_structural")
        column = make("free_text", {"kind": "free_text"})
        column.role = "collector_remarks"
        return column, texts, marks, extra
    if base == "la":
        return _lookalike(rng, arg, nth, people, make)
    raise ValueError(kind)


def _lookalike(rng: Random, arg: str, nth: int, people: list[tuple], make) -> tuple:
    what, _, named = arg.partition(":")
    type_, resembles, lookalike_kind = LOOKALIKES[what]
    pool = Unique()
    if what in ("loan12", "upi_ref12"):
        texts = [pool.draw(lambda: pick(rng, "23456789") + ids.digits(rng, 11)) for _ in people]
    elif what == "cust10_seq":
        start = int(pick(rng, "6789")) * 10**9 + rng.randrange(10**8)
        texts = [str(start + 7 * i) for i in range(ROWS)]
    elif what == "num10_15":
        texts = [pool.draw(lambda: pick(rng, "12345") + ids.digits(rng, 9)) for _ in people]
    elif what == "ref10_69":
        texts = [pool.draw(lambda: ids.new_mobile(rng)) for _ in people]
    elif what == "receipt":
        length = 9 + rng.randrange(10)
        texts = [
            pool.draw(lambda: pick(rng, "123456789") + ids.digits(rng, length - 1)) for _ in people
        ]
    elif what == "code10":
        texts = [
            pool.draw(lambda: ids.new_pan(rng, pick(rng, ids.NOT_HOLDER_LETTERS))) for _ in people
        ]
    elif what == "code11":
        texts = [
            pool.draw(lambda: ids.letters(rng, 4) + pick(rng, "123456789") + ids.digits(rng, 6))
            for _ in people
        ]
    elif what == "flag":
        texts = ["Y" if rng.random() < 0.8 else "N" for _ in people]
    elif what == "org":
        texts = [org_name(rng) for _ in people]
    elif what == "branch":
        texts = [f"{p[1]} {locality(rng, p[0]).split()[0]}" for p in people]
    elif what == "city":
        texts = [p[1] for p in people]
    else:
        texts = [p[2] for p in people]
    truth = {"kind": "lookalike", "resembles": named or resembles, "lookalike_kind": lookalike_kind}
    column = make(type_, truth)
    column.role = f"lookalike_{what}" if nth == 1 else f"lookalike_{what}_{nth}"
    column.undecidable = what == "ref10_69"
    return column, texts, [None] * ROWS, {}
