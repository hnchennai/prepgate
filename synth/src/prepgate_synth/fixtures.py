# SPDX-License-Identifier: Apache-2.0
"""The fixture sets: which files exist, how each lender names its columns, what is planted."""

from datetime import date
from pathlib import Path

from prepgate_synth import ids, words
from prepgate_synth.corpus import CORPUS_NAMES, build_corpus_tape
from prepgate_synth.loans import MODEL, SPEC_PAN, Pools, Style, build_loan_tape
from prepgate_synth.manifest import build as build_manifest
from prepgate_synth.plant import Planter, add_total_row
from prepgate_synth.tape import Column, Tape, pick, stream
from prepgate_synth.writers import write_csv, write_xlsx

DEFAULT_SEED = 20261127
AS_OF = date(2026, 10, 31)
ALL_ROLES = tuple(MODEL)

# ---------------------------------------------------------------- four lenders, four habits
SNAKE_HEADERS = {
    "loan_id": "loan_account_no",
    "customer_id": "customer_id",
    "application_no": "application_no",
    "product": "product_code",
    "scheme": "scheme_code",
    "branch_code": "branch_code",
    "branch_manager_name": "branch_manager_name",
    "state": "state",
    "city": "city",
    "pin_code": "pin_code",
    "customer_name": "customer_name",
    "date_of_birth": "dob",
    "gender": "gender",
    "marital_status": "marital_status",
    "occupation": "occupation",
    "monthly_income": "monthly_income",
    "pan": "pan_no",
    "aadhaar": "aadhaar_no",
    "mobile": "mobile_no",
    "email": "email_id",
    "address": "residence_address",
    "bank_account": "bank_account_no",
    "ifsc": "ifsc_code",
    "sanction_date": "sanction_date",
    "disbursal_date": "disbursal_date",
    "first_emi_date": "first_emi_date",
    "maturity_date": "maturity_date",
    "sanctioned_amount": "sanctioned_amount",
    "disbursed_amount": "disbursed_amount",
    "interest_rate": "roi",
    "tenure_months": "tenure_months",
    "emi_amount": "emi_amount",
    "outstanding_principal": "principal_outstanding",
    "dpd": "dpd",
    "asset_classification": "asset_classification",
    "bureau_score": "bureau_score",
    "last_payment_date": "last_payment_date",
    "collection_status": "collection_status",
    "write_off_date": "write_off_date",
    "closure_date": "closure_date",
    "settlement_flag": "settlement_flag",
    "collector_remarks": "collector_remarks",
    "converted_flag": "converted_flag",
}
CORE_BANKING_HEADERS = dict(
    zip(
        ALL_ROLES,
        [
            "FORACID",
            "CIF_ID",
            "APPL_REF_NO",
            "PROD_TYPE",
            "SCHM_CODE",
            "SOL_ID",
            "BM_NAME",
            "STATE_NM",
            "CITY_NM",
            "PINCODE",
            "ACCT_NAME",
            "DT_OF_BIRTH",
            "SEX",
            "MARITAL_STS",
            "OCCUPATION_DESC",
            "GROSS_MTHLY_INC",
            "PAN_GIR_NO",
            "UID_NO",
            "MOB_NO",
            "EMAIL_ADDR",
            "COMM_ADDR",
            "SB_AC_NO",
            "IFSC_CD",
            "SANCT_DT",
            "DISB_DT",
            "FIRST_INST_DT",
            "LIMIT_EXPIRY_DT",
            "SANCT_LIM",
            "DISB_AMT",
            "INT_RATE",
            "LOAN_PERIOD_MTHS",
            "EMI_AMT",
            "PRIN_OS",
            "DPD_CNT",
            "ASSET_CLASS",
            "CIBIL_SCORE",
            "LAST_REPAY_DT",
            "RECOVERY_STS",
            "WRITE_OFF_DT",
            "ACCT_CLS_DT",
            "OTS_FLG",
            "FIELD_OFFICER_REMARKS",
            "CONVERTED_FLG",
        ],
        strict=True,
    )
)
TITLE_HEADERS = dict(
    zip(
        ALL_ROLES,
        [
            "Loan A/c No",
            "Customer ID",
            "Application No",
            "Product",
            "Scheme",
            "Branch Code",
            "Branch Manager",
            "State",
            "City",
            "PIN Code",
            "Customer Name",
            "Date of Birth",
            "Gender",
            "Marital Status",
            "Occupation",
            "Monthly Income",
            "PAN",
            "Aadhaar No",
            "Mobile No",
            "E-mail",
            "Address",
            "Bank A/c No",
            "IFSC",
            "Sanction Date",
            "Disbursal Date",
            "First EMI Date",
            "Maturity Date",
            "Sanctioned Amt",
            "Disbursed Amt",
            "ROI %",
            "Tenure (Months)",
            "EMI",
            "Principal O/s",
            "DPD",
            "Asset Class",
            "Bureau Score",
            "Last Payment Date",
            "Collection Status",
            "Write Off Date",
            "Closure Date",
            "Settlement Flag",
            "Collector Remarks",
            "Converted Flag",
        ],
        strict=True,
    )
)
CAMEL_HEADERS = dict(
    zip(
        ALL_ROLES,
        [
            "loanAccountNumber",
            "customerId",
            "applicationNumber",
            "productCode",
            "schemeCode",
            "branchCode",
            "branchManagerName",
            "stateName",
            "cityName",
            "pinCode",
            "customerName",
            "dateOfBirth",
            "gender",
            "maritalStatus",
            "occupation",
            "monthlyIncome",
            "panNumber",
            "aadhaarNumber",
            "mobileNumber",
            "emailAddress",
            "residenceAddress",
            "bankAccountNumber",
            "ifscCode",
            "sanctionDate",
            "disbursalDate",
            "firstEmiDate",
            "maturityDate",
            "sanctionedAmount",
            "disbursedAmount",
            "rateOfInterest",
            "tenureMonths",
            "emiAmount",
            "principalOutstanding",
            "daysPastDue",
            "assetClassification",
            "bureauScore",
            "lastPaymentDate",
            "collectionStatus",
            "writeOffDate",
            "closureDate",
            "settlementFlag",
            "collectorRemarks",
            "convertedFlag",
        ],
        strict=True,
    )
)
ABBREVIATED = [
    "FORACID",
    "SOL_ID",
    "BM_NAME",
    "UID_NO",
    "MOB_NO",
    "SB_AC_NO",
    "IFSC_CD",
    "SANCT_DT",
    "DISB_DT",
    "SANCT_LIM",
    "PRIN_OS",
    "OTS_FLG",
    "ACCT_CLS_DT",
    "GROSS_MTHLY_INC",
]

NBFC = Style(
    order=tuple(r for r in ALL_ROLES if r != "scheme"),
    headers=SNAKE_HEADERS,
    date_fmt={
        "sanction_date": "dmy_dash",
        "disbursal_date": "dmy_dash",
        "first_emi_date": "dmy_slash",
        "maturity_date": "dmy_mon",
        "last_payment_date": "dmy_slash",
        "date_of_birth": "dmy_dash",
        "write_off_date": "iso",
        "closure_date": "dmy_dot",
    },
)
PSB = Style(
    order=ALL_ROLES,
    headers=CORE_BANKING_HEADERS,
    date_fmt={
        "sanction_date": "iso",
        "disbursal_date": "iso",
        "first_emi_date": "dmy_mon",
        "maturity_date": "dmy_mon",
        "last_payment_date": "dmy_dash",
        "date_of_birth": "dmy_slash",
        "write_off_date": "dmy_dash",
        "closure_date": "dmy_dash",
    },
    gender=("MALE", "FEMALE", "TRANSGENDER"),
    native_xlsx=True,
    header_kinds={r: "abbreviated" for r, h in CORE_BANKING_HEADERS.items() if h in ABBREVIATED},
)
TITLE = Style(
    order=ALL_ROLES,
    headers=TITLE_HEADERS,
    date_fmt=NBFC.date_fmt,
    yes_no=("Yes", "No"),
    gender=("Male", "Female", "Others"),
)
CAMEL_DATES = {
    "sanction_date": "dmy_dot",
    "disbursal_date": "dmy_dot",
    "first_emi_date": "iso",
    "maturity_date": "iso",
    "last_payment_date": "dmy_mon",
    "date_of_birth": "dmy_slash",
    "write_off_date": "dmy_dash",
    "closure_date": "dmy_dash",
}
CAMEL_LATIN = Style(
    order=ALL_ROLES, headers=CAMEL_HEADERS, date_fmt=CAMEL_DATES, yes_no=("1", "0"), latin_only=True
)
CAMEL_XLSX = Style(
    order=ALL_ROLES,
    headers=CAMEL_HEADERS,
    date_fmt=CAMEL_DATES | {"sanction_date": "iso", "disbursal_date": "iso"},
    yes_no=("TRUE", "FALSE"),
    native_xlsx=True,
)


# ---------------------------------------------------------------- helpers
def insert_column(
    tape: Tape,
    index: int,
    column: Column,
    cells: list[str],
    tags: list[str | None],
    nums: list[int | None] | None = None,
) -> None:
    """Add one column at `index` and move the typed truth of later columns along."""
    tape.columns.insert(index, column)
    for row, text in zip(tape.cells, cells, strict=True):
        row.insert(index, text)
    for row, tag in zip(tape.tags, tags, strict=True):
        row.insert(index, tag)
    for name in ("dates", "fmts", "nums"):
        store = getattr(tape, name)
        setattr(tape, name, {(c + 1 if c >= index else c): v for c, v in store.items()})
    if nums is not None:
        tape.nums[index] = nums
    tape.protected_cells = {(r, c + 1 if c >= index else c) for r, c in tape.protected_cells}


def write(tape: Tape, out: Path, seed: int, set_name: str, stem: str | None = None) -> Path:
    path = out / f"{stem or tape.name}.{tape.fmt}"
    if tape.fmt == "csv":
        write_csv(tape, path)
    else:
        write_xlsx(tape, path)
    build_manifest(tape, path, seed, set_name)
    return path


def link_own_mobile_spans(tape: Tape) -> None:
    """Record where a remark repeats the mobile number of its own row, in another format."""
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


def plant_all(p: Planter, plan: dict) -> None:
    """Run a planting plan. Row-pair checks go first, while most cells are still free."""
    for check, variant, count in plan.get("date_order", ()):
        p.date_order(check, variant, count)
    if plan.get("disbursed_above_sanctioned"):
        p.disbursed_above_sanctioned(plan["disbursed_above_sanctioned"])
    if plan.get("share_mobile"):
        p.share_mobile(plan["share_mobile"])
    for variant, count in plan.get("repeat_loan_id", ()):
        p.repeat_loan_id(variant, count)
    for role, variant, count in plan.get("outlier", ()):
        p.outlier(role, variant, count)
    for role, variant, count in plan.get("grouping", ()):
        p.grouping(role, variant, count)
    for role, variant, count in plan.get("bad_date", ()):
        p.bad_date(role, variant, count)
    for role, label, count in plan.get("mixed_format", ()):
        p.mixed_format(role, label, count)
    for role, label, count in plan.get("two_digit_year", ()):
        p.two_digit_year(role, label, count)
    for role, count in plan.get("future_date", ()):
        p.future_date(role, count)
    for role, variant, count in plan.get("bad_number", ()):
        p.bad_number(role, variant, count)
    for check, role, variant, count in plan.get("domain", ()):
        p.domain(check, role, variant, count)
    for role, count in plan.get("not_boolean", ()):
        p.not_boolean(role, count)
    for role, count in plan.get("lost_leading_zeros", ()):
        p.lost_leading_zeros(role, count)
    for length, count in plan.get("truncated_account", ()):
        p.truncated_account(length, count)
    for role, variant, count in plan.get("pii_invalid", ()):
        p.pii_invalid(role, variant, count)
    for role, shape, count in plan.get("pii_damaged", ()):
        p.pii_damaged(role, shape, count)
    for role, count in plan.get("numeric_stored", ()):
        p.numeric_stored(role, count)
    for role, variant, count in plan.get("missing", ()):
        p.missing(role, variant, count)
    for kind, count, own in plan.get("spans", ()):
        p.spans(kind, count, own_percent=own)
    for variant, count in plan.get("ragged", ()):
        p.ragged(variant, count)
    if plan.get("truncate_account_column"):
        p.truncate_account_column()


# ---------------------------------------------------------------- ci set
DEFECT_PLAN = {
    "date_order": (
        ("CON-001", "sanction_after_disbursal", 24),
        ("CON-002", "maturity_before_disbursal", 16),
        ("CON-002", "maturity_equal_disbursal", 8),
    ),
    "disbursed_above_sanctioned": 24,
    "share_mobile": 24,
    "repeat_loan_id": (("repeat_exact", 16), ("repeat_trailing_space", 8)),
    "outlier": (
        ("emi_amount", "extreme_high", 14),
        ("emi_amount", "extreme_low", 10),
        ("sanctioned_amount", "extreme_high", 4),
        ("disbursed_amount", "extreme_low", 4),
        ("monthly_income", "extreme_high", 3),
    ),
    "grouping": (
        ("sanctioned_amount", "indian_grouping", 12),
        ("sanctioned_amount", "western_grouping", 8),
        ("sanctioned_amount", "grouping_below_lakh", 6),
        ("outstanding_principal", "indian_grouping", 8),
        ("monthly_income", "grouping_below_lakh", 10),
    ),
    "bad_date": (
        ("maturity_date", "no_such_day", 8),
        ("maturity_date", "ymd_slash", 6),
        ("maturity_date", "compact_digits", 5),
        ("maturity_date", "excel_serial", 5),
        ("first_emi_date", "month_first", 6),
        ("last_payment_date", "text_word", 5),
    ),
    "mixed_format": (
        ("disbursal_date", "dmy_slash", 10),
        ("disbursal_date", "iso", 8),
        ("disbursal_date", "dmy_mon", 6),
        ("date_of_birth", "dmy_dot", 6),
    ),
    "two_digit_year": (
        ("sanction_date", "dmy_slash_yy", 12),
        ("sanction_date", "dmy_dash_yy", 6),
        ("sanction_date", "dmy_mon_yy", 6),
    ),
    "future_date": (("last_payment_date", 24), ("date_of_birth", 6)),
    "bad_number": (
        ("sanctioned_amount", "rupee_slash_dash", 8),
        ("sanctioned_amount", "bad_grouping", 8),
        ("sanctioned_amount", "text_word", 4),
        ("sanctioned_amount", "double_decimal", 4),
        ("tenure_months", "trailing_unit", 10),
        ("tenure_months", "text_word", 6),
        ("interest_rate", "percent_sign", 8),
        ("interest_rate", "double_decimal", 4),
    ),
    "domain": (
        ("VAL-010", "interest_rate", "negative", 10),
        ("VAL-010", "interest_rate", "above_max", 14),
        ("VAL-011", "tenure_months", "zero", 14),
        ("VAL-011", "tenure_months", "negative", 10),
        ("VAL-012", "dpd", "negative", 24),
        ("VAL-013", "outstanding_principal", "negative", 24),
    ),
    "not_boolean": (("settlement_flag", 24),),
    "lost_leading_zeros": (("branch_code", 24),),
    "truncated_account": ((17, 10), (18, 8), (16, 8)),
    "truncate_account_column": True,
    "pii_invalid": (
        ("pan", "too_short", 10),
        ("pan", "bad_fourth_letter", 8),
        ("pan", "inner_space", 6),
        ("aadhaar", "bad_checksum", 10),
        ("aadhaar", "starts_0_or_1", 6),
        ("aadhaar", "too_short", 6),
        ("mobile", "too_short", 8),
        ("mobile", "starts_1_to_5", 8),
        ("mobile", "too_long", 6),
        ("email", "no_at", 8),
        ("email", "no_domain_dot", 6),
        ("email", "space_inside", 6),
        ("email", "double_at", 4),
        ("ifsc", "letter_o_for_zero", 10),
        ("ifsc", "too_short", 8),
        ("ifsc", "digit_in_bank_code", 6),
        ("bank_account", "too_short", 8),
        ("bank_account", "has_letters", 8),
        ("bank_account", "too_long", 4),
        ("pin_code", "five_digits", 12),
        ("pin_code", "starts_zero", 6),
        ("pin_code", "seven_digits", 6),
    ),
    "pii_damaged": (
        ("aadhaar", "sci_notation", 24),
        ("aadhaar", "float_suffix", 6),
        ("mobile", "sci_notation", 6),
        ("mobile", "float_suffix", 6),
        ("bank_account", "sci_notation", 8),
        ("bank_account", "float_suffix", 4),
    ),
    "missing": (
        ("occupation", "blank", 12),
        ("occupation", "whitespace", 6),
        ("occupation", "na_upper", 6),
        ("occupation", "dash", 6),
        ("occupation", "null_upper", 6),
        ("occupation", "na_lower", 6),
        ("occupation", "null_lower", 6),
        ("occupation", "na_padded", 6),
        ("bureau_score", "na_upper", 8),
        ("pan", "dash", 6),
        ("pan", "blank", 6),
        ("mobile", "null_upper", 5),
        ("email", "na_lower", 5),
        ("sanction_date", "blank", 5),
        ("sanction_date", "na_upper", 5),
        ("disbursed_amount", "dash", 5),
        ("loan_id", "blank", 3),
        ("loan_id", "null_upper", 2),
        ("customer_id", "blank", 4),
        ("converted_flag", "blank", 14),
        ("converted_flag", "na_upper", 10),
    ),
    "spans": (
        ("mobile", 40, 30),
        ("upi_mobile_handle", 6, 0),
        ("pan", 24, 0),
        ("aadhaar", 24, 0),
        ("email", 24, 0),
        ("ifsc", 24, 0),
        ("name_in_text", 8, 0),
        ("address_in_text", 8, 0),
        ("bank_account_bare_in_text", 8, 0),
        ("pan_with_inner_spaces", 8, 0),
        ("landline", 8, 0),
        ("upi_id", 8, 0),
        ("ticket_12_digits", 24, 0),
        ("reference_10_digits_starting_1_to_5", 16, 0),
        ("reference_10_digits_starting_6_to_9", 16, 0),
        ("amount_lakh_commas", 16, 0),
        ("date_followed_by_number", 12, 0),
        ("number_13_to_16_digits", 12, 0),
        ("loan_id_in_text", 12, 0),
        ("gstin", 12, 0),
    ),
    "ragged": (("short", 14), ("long", 12)),
}


def defects_2k(seed: int) -> Tape:
    name = "defects_2k"
    gaps = ((2024, 8), (2025, 2))
    tape, pools = build_loan_tape(name, 2000, seed, TITLE, as_of=AS_OF, months=36, gap_months=gaps)
    n = len(tape.cells)
    rng = stream(seed, name, "extras")
    # Four columns that carry the structure defects of a hand-kept spreadsheet.
    serial = Column("serial_no", "", "integer", {"kind": "clean"}, header_kind="blank")
    insert_column(
        tape,
        0,
        serial,
        [str(i + 1) for i in range(n)],
        [None] * n,
        [(i + 1) * 100 for i in range(n)],
    )
    zone = Column("zone", "STATE ", "category", {"kind": "clean"}, header_kind="duplicate")
    zones = [pick(rng, tuple(words.ZONES.values())) for _ in range(n)]
    insert_column(tape, tape.col("state") + 1, zone, zones, [None] * n)
    earlier = Column("previous_outstanding", "31-03-2026", "amount", {"kind": "clean"}, "unsafe")
    source = tape.nums[tape.col("disbursed_amount")]
    at = tape.col("outstanding_principal") + 1
    insert_column(tape, at, earlier, [str(v // 100) for v in source], [None] * n, list(source))
    filler = Column("filler", "UDF 5", "text", {"kind": "clean"})
    insert_column(tape, len(tape.columns), filler, [""] * n, ["m:blank_structural"] * n)

    p = Planter(tape, pools, seed)
    copies = p.reserve_rows(24, start=40)
    plant_all(p, DEFECT_PLAN)
    p.copy_rows(copies)
    add_total_row(tape, "keyword", "Total")
    link_own_mobile_spans(tape)
    tape.notes.append(
        "The last record is a total row. It stays in the file as a data row. "
        "No row or cell count holds it, and STR-004 reports it."
    )
    return tape


def clean_small(seed: int) -> Tape:
    tape, _ = build_loan_tape("clean_small", 400, seed, CAMEL_LATIN, as_of=AS_OF, months=24)
    return tape


def messy_layout(seed: int) -> Tape:
    name = "messy_layout"
    tape, pools = build_loan_tape(name, 300, seed, CAMEL_XLSX, as_of=AS_OF, months=18)
    tape.fmt = "xlsx"
    width = len(tape.columns)
    tape.preamble = [
        ["Retail loans MIS extract (synthetic data)"] + [""] * (width - 1),
        ["Report month: Oct 2026", "", "", "", "Prepared by: MIS cell"] + [""] * (width - 5),
        ["Account details"]
        + [""] * 9
        + ["Customer details"]
        + [""] * 12
        + ["Loan details"]
        + [""] * (width - 24),
    ]
    tape.merges = [
        (0, 0, 0, 7, tape.preamble[0][0]),
        (2, 0, 2, 9, "Account details"),
        (2, 10, 2, 22, "Customer details"),
        (2, 23, 2, width - 1, "Loan details"),
    ]
    tape.other_sheets = [
        (
            "Notes",
            [
                ["Notes"],
                ["This workbook is a synthetic MIS extract."],
                ["The first sheet holds the loan tape. The last row is a total."],
            ],
        )
    ]
    p = Planter(tape, pools, seed)
    plant_all(p, {"missing": (("occupation", "na_upper", 6), ("city", "dash", 4))})
    add_total_row(tape, "sum_row", None)
    return tape


# ---------------------------------------------------------------- demo set
NBFC_PLAN = {
    "date_order": (
        ("CON-001", "sanction_after_disbursal", 180),
        ("CON-002", "maturity_before_disbursal", 90),
        ("CON-002", "maturity_equal_disbursal", 30),
    ),
    "disbursed_above_sanctioned": 140,
    "share_mobile": 150,
    "repeat_loan_id": (("repeat_exact", 60), ("repeat_trailing_space", 25)),
    "outlier": (
        ("sanctioned_amount", "extreme_high", 25),
        ("disbursed_amount", "extreme_low", 20),
        ("emi_amount", "extreme_high", 20),
        ("emi_amount", "extreme_low", 15),
        ("monthly_income", "extreme_high", 18),
        ("outstanding_principal", "extreme_high", 12),
    ),
    "grouping": (
        ("monthly_income", "indian_grouping", 14000),
        ("monthly_income", "grouping_below_lakh", 16000),
        ("sanctioned_amount", "indian_grouping", 9000),
        ("sanctioned_amount", "western_grouping", 1500),
        ("outstanding_principal", "indian_grouping", 6000),
    ),
    "bad_date": (
        ("maturity_date", "no_such_day", 120),
        ("maturity_date", "ymd_slash", 80),
        ("sanction_date", "excel_serial", 60),
        ("last_payment_date", "text_word", 70),
        ("date_of_birth", "compact_digits", 50),
    ),
    "mixed_format": (
        ("disbursal_date", "dmy_slash", 900),
        ("disbursal_date", "iso", 500),
        ("date_of_birth", "dmy_dot", 400),
        ("maturity_date", "iso", 300),
    ),
    "two_digit_year": (("sanction_date", "dmy_dash_yy", 350),),
    "future_date": (("date_of_birth", 45), ("closure_date", 60), ("write_off_date", 12)),
    "bad_number": (
        ("tenure_months", "trailing_unit", 120),
        ("sanctioned_amount", "rupee_slash_dash", 150),
        ("sanctioned_amount", "text_word", 40),
        ("interest_rate", "percent_sign", 220),
        ("emi_amount", "bad_grouping", 60),
    ),
    "domain": (
        ("VAL-010", "interest_rate", "negative", 30),
        ("VAL-010", "interest_rate", "above_max", 70),
        ("VAL-011", "tenure_months", "zero", 60),
        ("VAL-011", "tenure_months", "negative", 20),
        ("VAL-012", "dpd", "negative", 90),
        ("VAL-013", "outstanding_principal", "negative", 110),
    ),
    "not_boolean": (("settlement_flag", 80),),
    "lost_leading_zeros": (("branch_code", 300),),
    "truncated_account": ((17, 40), (18, 30), (16, 50)),
    "truncate_account_column": True,
    "pii_invalid": (
        ("pan", "too_short", 90),
        ("pan", "bad_fourth_letter", 60),
        ("pan", "inner_space", 40),
        ("aadhaar", "bad_checksum", 150),
        ("aadhaar", "starts_0_or_1", 50),
        ("aadhaar", "too_short", 60),
        ("mobile", "too_short", 180),
        ("mobile", "starts_1_to_5", 120),
        ("mobile", "too_long", 60),
        ("email", "no_at", 90),
        ("email", "no_domain_dot", 70),
        ("email", "space_inside", 50),
        ("email", "double_at", 30),
        ("ifsc", "letter_o_for_zero", 110),
        ("ifsc", "too_short", 60),
        ("ifsc", "digit_in_bank_code", 40),
        ("bank_account", "too_short", 70),
        ("bank_account", "has_letters", 50),
        ("bank_account", "too_long", 20),
        ("pin_code", "five_digits", 130),
        ("pin_code", "starts_zero", 40),
        ("pin_code", "seven_digits", 30),
    ),
    "pii_damaged": (
        ("aadhaar", "sci_notation", 420),
        ("aadhaar", "float_suffix", 130),
        ("mobile", "sci_notation", 90),
        ("mobile", "float_suffix", 110),
        ("bank_account", "sci_notation", 260),
        ("bank_account", "float_suffix", 80),
    ),
    "missing": (
        ("occupation", "blank", 600),
        ("occupation", "whitespace", 150),
        ("occupation", "na_upper", 400),
        ("occupation", "dash", 300),
        ("occupation", "null_upper", 300),
        ("occupation", "na_lower", 100),
        ("occupation", "null_lower", 100),
        ("occupation", "na_padded", 50),
        ("bureau_score", "na_upper", 800),
        ("pan", "dash", 150),
        ("pan", "blank", 250),
        ("email", "na_lower", 300),
        ("mobile", "null_upper", 120),
        ("mobile", "blank", 200),
        ("monthly_income", "blank", 900),
        ("monthly_income", "na_upper", 300),
        ("sanction_date", "blank", 60),
        ("dpd", "blank", 150),
        ("outstanding_principal", "blank", 180),
        ("converted_flag", "blank", 280),
        ("loan_id", "blank", 20),
        ("customer_id", "blank", 40),
        ("address", "blank", 400),
        ("aadhaar", "na_upper", 200),
        ("customer_name", "blank", 60),
        ("tenure_months", "blank", 80),
        ("interest_rate", "blank", 90),
        ("product", "na_upper", 50),
        ("date_of_birth", "blank", 150),
    ),
    "spans": (
        ("mobile", 312, 35),
        ("pan", 40, 0),
        ("aadhaar", 40, 0),
        ("email", 40, 0),
        ("ifsc", 30, 0),
        ("name_in_text", 1500, 0),
        ("address_in_text", 200, 0),
        ("landline", 60, 0),
        ("upi_id", 80, 0),
        ("bank_account_bare_in_text", 60, 0),
        ("pan_with_inner_spaces", 20, 0),
        ("ticket_12_digits", 400, 0),
        ("reference_10_digits_starting_1_to_5", 400, 0),
        ("amount_lakh_commas", 2000, 0),
        ("date_followed_by_number", 300, 0),
        ("number_13_to_16_digits", 100, 0),
        ("gstin", 60, 0),
        ("loan_id_in_text", 100, 0),
    ),
}
SCENARIO_2_ROWS = (17, 9204, 30551)  # data rows, counted from 1, as spec scenario 2 states them


def spec_scenario_2(tape: Tape, pools: Pools, seed: int) -> None:
    """One customer on three rows, with the PAN the spec names, in two spellings."""
    rng = stream(seed, tape.name, "scenario")
    first, *rest = (n - 1 for n in SCENARIO_2_ROWS)
    copied = [
        "customer_name",
        "date_of_birth",
        "gender",
        "marital_status",
        "occupation",
        "monthly_income",
        "address",
        "ifsc",
        "state",
        "city",
        "pin_code",
    ]
    for role in copied:
        c = tape.col(role)
        for r in rest:
            tape.cells[r][c] = tape.cells[first][c]
            tape.tags[r][c] = tape.tags[first][c]
            for store in (tape.dates, tape.fmts, tape.nums):
                if c in store:
                    store[c][r] = store[c][first]
    customer = pools.customer.draw(lambda: pick(rng, "12345") + ids.digits(rng, 9))
    mobile = pools.mobile.draw(lambda: ids.new_mobile(rng))
    aadhaar = pools.aadhaar.draw(lambda: ids.new_aadhaar(rng))
    account = pools.account.draw(lambda: ids.new_account(rng, 14))
    email = pools.email.draw(lambda: ids.new_email(rng, "demo", "customer", words.EMAIL_DOMAINS))
    spellings = {
        "pan": (("upper", SPEC_PAN), ("upper", SPEC_PAN), ("lower_trailing_space", "")),
        "mobile": (("plain", mobile), ("plus91", mobile), ("split_5_5", mobile)),
        "aadhaar": (("solid", aadhaar), ("spaced_4_4_4", aadhaar), ("hyphen_4_4_4", aadhaar)),
    }
    formatters = {"pan": ids.fmt_pan, "mobile": ids.fmt_mobile, "aadhaar": ids.fmt_aadhaar}
    rows = (first, *rest)
    for role, forms in spellings.items():
        c = tape.col(role)
        members = []
        for r, (variant, _) in zip(rows, forms, strict=True):
            value = SPEC_PAN if role == "pan" else forms[0][1]
            tape.cells[r][c] = formatters[role](value, variant)
            tape.tags[r][c] = "v:" + variant
            members.append({"col": c, "row": r, "variant": variant})
        tape.groups.append({"class": role, "members": members})
    for r in rows:
        for role, text, tag in (
            ("customer_id", customer, None),
            ("bank_account", account, "v:solid"),
            ("email", email, "v:lower"),
        ):
            c = tape.col(role)
            tape.cells[r][c] = text
            tape.tags[r][c] = tag
        tape.keys["customer_id"][r] = customer
        tape.keys["mobile"][r] = mobile
        tape.protected_rows.add(r)
    pan_col = tape.col("pan")
    tape.scenarios.append(
        {
            "id": "spec-10-scenario-2",
            "what": "One customer id on three rows. The same PAN in two spellings.",
            "class": "pan",
            "position": pan_col + 1,
            "customer_id_position": tape.col("customer_id") + 1,
            "cells": [
                {"data_row": r + 1, "source_row": tape.source_row(r), "variant": v}
                for r, (v, _) in zip(rows, spellings["pan"], strict=True)
            ],
        }
    )


def nbfc_retail_100k(seed: int) -> Tape:
    name = "nbfc_retail_100k"
    tape, pools = build_loan_tape(name, 100_000, seed, NBFC, as_of=AS_OF, months=60)
    spec_scenario_2(tape, pools, seed)
    p = Planter(tape, pools, seed)
    copies = p.reserve_rows(40, start=100)
    plant_all(p, NBFC_PLAN)
    p.copy_rows(copies)
    link_own_mobile_spans(tape)
    remarks = tape.col("collector_remarks")
    tape.scenarios.append(
        {
            "id": "spec-10-scenario-4",
            "what": "Remark cells that hold a mobile number.",
            "class": "mobile",
            "position": remarks + 1,
            "cells_with_mobile": len({s["row"] for s in tape.spans if s.get("class") == "mobile"}),
        }
    )
    tape.scenarios.append(
        {
            "id": "spec-10-scenario-6",
            "what": "A staff name column. Keep needs a typed reason.",
            "position": tape.col("branch_manager_name") + 1,
        }
    )
    return tape


PSB_PLAN = {
    "date_order": (("CON-001", "sanction_after_disbursal", 20),),
    "numeric_stored": (("aadhaar", 1800),),
    "pii_damaged": (("mobile", "float_suffix", 60),),
    "missing": (
        ("occupation", "na_upper", 200),
        ("occupation", "dash", 100),
        ("pan", "blank", 80),
        ("monthly_income", "null_upper", 120),
        ("converted_flag", "blank", 40),
    ),
    "spans": (("mobile", 60, 30), ("name_in_text", 200, 0), ("amount_lakh_commas", 300, 0)),
}


def psb_mis_extract(seed: int) -> Tape:
    name = "psb_mis_extract"
    tape, pools = build_loan_tape(name, 20_000, seed, PSB, as_of=AS_OF, months=48)
    tape.fmt = "xlsx"
    p = Planter(tape, pools, seed)
    plant_all(p, PSB_PLAN)
    link_own_mobile_spans(tape)
    aadhaar = tape.col("aadhaar")
    tape.scenarios.append(
        {
            "id": "spec-10-scenario-3",
            "what": "Aadhaar cells stored as numbers. A reader sees them as 4.12346E+11.",
            "class": "aadhaar",
            "position": aadhaar + 1,
            "cells_stored_as_number": sum(
                1 for row in tape.tags if row[aadhaar] == "d:numeric_stored"
            ),
        }
    )
    return tape


# ---------------------------------------------------------------- sets
ENCODINGS = {
    "clean_small_utf8": ("utf-8", False, ","),
    "clean_small_utf8_bom": ("utf-8", True, ","),
    "clean_small_cp1252": ("windows-1252", False, ","),
    "clean_small_semicolon": ("utf-8", False, ";"),
}
BUILDERS = {
    "defects_2k": defects_2k,
    "messy_layout": messy_layout,
    "nbfc_retail_100k": nbfc_retail_100k,
    "psb_mis_extract": psb_mis_extract,
}
SETS = {
    "ci": ("defects_2k", *ENCODINGS, "messy_layout", *CORPUS_NAMES),
    "demo": ("nbfc_retail_100k", "psb_mis_extract"),
}


def build_fixture(name: str, out: Path, seed: int = DEFAULT_SEED) -> Path:
    set_name = "demo" if name in SETS["demo"] else "ci"
    if name in ENCODINGS:
        tape = clean_small(seed)
        tape.encoding, tape.bom, tape.delimiter = ENCODINGS[name]
        return write(tape, out, seed, set_name, stem=name)
    if name in CORPUS_NAMES:
        return write(build_corpus_tape(name, seed), out, seed, set_name)
    return write(BUILDERS[name](seed), out, seed, set_name)


def build_set(set_name: str, out: Path, seed: int = DEFAULT_SEED) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    return [build_fixture(name, out, seed) for name in SETS[set_name]]
