# SPDX-License-Identifier: Apache-2.0
"""Column role suggestions from the header. The engine suggests, a person confirms.

Spec section 5 (column roles) and section 12 (leakage flag). Acceptance criterion G of
slice 2a-i. The generator names its roles in its own words, so this file maps them to
the dictionary's ids by meaning. The map was written before the first measurement.
"""

import pytest

from helpers import REPO_CONFIG
from prepgate_engine.config import load_config
from prepgate_engine.roles import HeaderInput, normalise_header, suggest_roles
from prepgate_engine.settings import load_dictionary, load_parsing_settings

CONFIG = load_config(REPO_CONFIG)
DICTIONARY = load_dictionary(CONFIG)
PARSING = load_parsing_settings(CONFIG)
ROLE_PRECISION_MIN = 0.90  # starting value from the design, section 10.2
# Fix round 1, S4. Of the columns that have a dictionary role, the share that get the
# right role in the high or the medium band. It was 228 of 283 (0.806) when pinned.
ROLE_COVERAGE_MIN = 0.78

# Generator role -> dictionary role ids that count as right. Empty: the dictionary has
# no role for it, so any high-band suggestion on that column counts as wrong.
TRUE_ROLE: dict[str, set[str]] = {
    "id": {"loan_id", "customer_id"},  # the corpus key column: an application, loan or member id
    "loan_id": {"loan_id"},
    "customer_id": {"customer_id"},
    "application_no": set(),
    "product": {"product"},
    "scheme": set(),
    "branch_code": {"branch"},
    "branch_manager_name": {"name"},
    "state": {"state"},
    "zone": set(),
    "city": set(),
    "pin_code": {"pin_code"},
    "customer_name": {"name"},
    "name": {"name"},
    "date_of_birth": {"date_of_birth"},
    "gender": {"gender"},
    "marital_status": {"marital_status"},
    "occupation": {"occupation"},
    "monthly_income": {"income"},
    "pan": {"pan"},
    "aadhaar": {"aadhaar"},
    "mobile": {"mobile"},
    "email": {"email"},
    "address": {"address"},
    "bank_account": {"bank_account_number"},
    "ifsc": {"ifsc"},
    "sanction_date": {"sanction_date"},
    "disbursal_date": {"disbursal_date"},
    "first_emi_date": set(),
    "maturity_date": {"maturity_date"},
    "sanctioned_amount": {"sanctioned_amount"},
    "disbursed_amount": {"disbursed_amount"},
    "interest_rate": {"interest_rate"},
    "tenure_months": {"tenure"},
    "emi_amount": {"emi_amount"},
    "outstanding_principal": {"outstanding_principal"},
    "previous_outstanding": set(),
    "dpd": {"dpd"},
    "asset_classification": {"asset_classification"},
    "bureau_score": {"bureau_score"},
    "last_payment_date": {"last_payment_date"},
    "collection_status": {"collection_status"},
    "write_off_date": {"write_off_date"},
    "closure_date": {"closure_date"},
    "settlement_flag": {"settlement_flag"},
    "collector_remarks": {"remarks"},
    "converted_flag": {"outcome"},
    "renewed_flag": {"outcome"},
    "filler": set(),
    "serial_no": set(),
    # Look-alike columns: named by what they are, not by the PII class they resemble.
    "lookalike_loan12": {"loan_id"},
    "lookalike_cust10_seq": {"customer_id"},
    "lookalike_branch": {"branch"},
    "lookalike_state": {"state"},
    "lookalike_city": set(),
    "lookalike_flag": set(),
    "lookalike_org": set(),
    "lookalike_receipt": set(),
    "lookalike_ref10_69": set(),
    "lookalike_num10_15": set(),
    "lookalike_upi_ref12": set(),
    "lookalike_code10": set(),
    "lookalike_code11": set(),
}


def true_roles(generator_role: str) -> set[str]:
    """Strip the generator's `_2`, `_3` numbering, then look the role up."""
    parts = generator_role.split("_")
    while parts and parts[-1].isdigit() and "_".join(parts) not in TRUE_ROLE:
        parts.pop()
    return TRUE_ROLE["_".join(parts)]


def one(header: str, inferred_type: str = "text", **kwargs: object) -> dict | None:
    return suggest_roles([HeaderInput(header, inferred_type)], DICTIONARY, PARSING, **kwargs)[  # type: ignore[arg-type]
        0
    ].suggestion


def test_headers_are_normalised_before_matching() -> None:
    assert normalise_header("Loan A/c No.") == "loan_ac_no"
    assert normalise_header("Father's Name") == "fathers_name"
    assert normalise_header("DisbDate") == "disb_date"
    assert normalise_header("PANNumber") == "pan_number"
    assert normalise_header("  Sanction Amt (Rs) ") == "sanction_amt_rs"
    assert normalise_header("ROI %") == "roi"
    assert normalise_header("Prin O/S") == "prin_os"


@pytest.mark.parametrize(
    ("header", "inferred_type", "role", "band"),
    [
        ("Loan A/c No.", "id", "loan_id", "high"),
        ("Prin OS", "amount", "outstanding_principal", "high"),
        ("ROI %", "decimal", "interest_rate", "high"),
        ("No of EMIs", "integer", "tenure", "high"),
        ("Father's Name", "free_text", "name", "high"),
        ("DisbDate", "date", "disbursal_date", "high"),
        ("Sanction Amt (Rs)", "amount", "sanctioned_amount", "high"),
        ("Adhaar Number", "id", "aadhaar", "high"),
        ("Date of Sanction", "date", "sanction_date", "high"),
        ("branch_manager_name", "free_text", "name", "medium"),
    ],
)
def test_header_variants_resolve_to_the_expected_role(
    header: str, inferred_type: str, role: str, band: str
) -> None:
    suggestion = one(header, inferred_type)
    assert suggestion is not None
    assert (suggestion["role"], suggestion["band"]) == (role, band)
    assert 0.0 <= suggestion["score"] <= 1.0
    assert suggestion["evidence"], "the rules that fired are listed"


@pytest.mark.parametrize("header", ["UDF 5", "col_7", "Field28", "xyz", "column_007", ""])
def test_headers_that_mean_nothing_get_no_suggestion(header: str) -> None:
    assert one(header) is None


def test_unit_words_are_reported_and_do_not_block_the_match() -> None:
    suggestion = one("Sanction Amt (Rs)", "amount")
    assert suggestion is not None and suggestion["unit_hint"] == "rupees"
    assert one("Tenure Mths", "integer")["unit_hint"] == "months"  # type: ignore[index]
    assert one("PAN", "id")["unit_hint"] is None  # type: ignore[index]


def test_type_disagreement_lowers_the_band_and_an_unknown_type_changes_nothing() -> None:
    agrees = one("Disb Date", "date")
    disagrees = one("Disb Date", "integer")
    unknown = one("Disb Date", "mixed")
    assert agrees is not None and disagrees is not None and unknown is not None
    assert agrees["band"] == "high" and "type_agrees" in agrees["evidence"]
    assert disagrees["band"] in ("medium", "low") and "type_disagrees" in disagrees["evidence"]
    assert disagrees["score"] < unknown["score"] < agrees["score"]


def test_a_role_that_one_column_may_hold_goes_to_the_better_header() -> None:
    results = suggest_roles(
        [HeaderInput("Loan Ref", "id"), HeaderInput("LAN", "id"), HeaderInput("Mobile", "id"),
         HeaderInput("Alt Mobile", "id")],
        DICTIONARY,
        PARSING,
    )  # fmt: skip
    roles = [r.suggestion["role"] if r.suggestion else None for r in results]
    assert roles.count("loan_id") == 1, "loan id is held by one column"
    assert roles[2:] == ["mobile", "mobile"], "mobile may be held by several"
    loser = results[0].suggestion if roles[1] == "loan_id" else results[1].suggestion
    assert loser is None or loser["role"] != "loan_id"


def test_leakage_suspect_flag_from_role_and_from_header_keyword() -> None:
    results = suggest_roles(
        [
            HeaderInput("Write Off Date", "date"),
            HeaderInput("Collection Status", "category"),
            HeaderInput("Recovery Agency Code", "code"),
            HeaderInput("DPD", "integer"),
            HeaderInput("Product", "category"),
        ],
        DICTIONARY,
        PARSING,
    )
    assert [(r.leakage_suspect, r.leakage_basis) for r in results] == [
        (True, "role"),
        (True, "role"),
        (True, "header_keyword"),
        (False, None),
        (False, None),
    ]


def test_days_past_due_is_a_suspect_only_when_the_outcome_is_defaulted() -> None:
    def dpd(meaning: str | None) -> tuple[bool, str | None]:
        result = suggest_roles(
            [HeaderInput("DPD", "integer")], DICTIONARY, PARSING, outcome_meaning=meaning
        )[0]
        return result.leakage_suspect, result.leakage_basis

    assert dpd("defaulted") == (True, "role_when_outcome")
    assert dpd("converted") == (False, None)
    assert dpd(None) == (False, None)


def test_protected_attributes_are_flagged_from_the_suggested_role() -> None:
    results = suggest_roles(
        [
            HeaderInput(h, "category")
            for h in ("Gender", "Religion", "Caste", "Marital Status", "State")
        ],
        DICTIONARY,
        PARSING,
    )
    assert [r.protected for r in results] == [True, True, True, True, False]


def test_a_header_that_was_not_shown_is_never_matched() -> None:
    """A replaced header (blank, unsafe) has no text to match. Its position name means nothing."""
    result = suggest_roles([HeaderInput("column_019", "id")], DICTIONARY, PARSING)[0]
    assert result.suggestion is None and not result.leakage_suspect


def test_role_suggestions_match_manifest_roles_above_threshold(
    ci_profiles: dict[str, tuple[dict, dict]],
) -> None:
    """Criterion G, and what it measures (fix round 1, S4). Two numbers, each asserted.

    - Precision: of the high-band suggestions on the corpus tapes, at least 90% name the
      true role. This is what a check that trusts the high band can rely on.
    - Coverage: of the columns that have a dictionary role, at least 78% get the right
      role in the high or the medium band. Precision alone would pass with three
      suggestions, all right. Coverage is what a person sees pre-filled on the review
      screen. The high band alone covers far less, and that share is printed.

    End to end: the suggestions come from a real Inspect of each tape, so they rest on
    the engine's own inferred types.
    """
    rows: list[tuple[set[str], dict | None]] = []
    for name, (manifest, profile) in sorted(ci_profiles.items()):
        if not name.startswith("corpus_"):
            continue
        for truth in manifest["columns"]:
            column = profile["columns"][truth["position"] - 1]
            assert truth["position"] == column["position"]
            rows.append((true_roles(truth["role"]), column["role_suggestion"]))
    high = [(truth, s) for truth, s in rows if s is not None and s["band"] == "high"]
    right = sum(s["role"] in truth for truth, s in high)
    precision = right / len(high)
    mappable = [(truth, s) for truth, s in rows if truth]
    found = sum(
        s is not None and s["band"] == "high" and s["role"] in truth for truth, s in mappable
    )
    covered = sum(
        s is not None and s["band"] in ("high", "medium") and s["role"] in truth
        for truth, s in mappable
    )
    coverage = covered / len(mappable)
    print(
        f"MEASURED roles, corpus tapes: {len(rows)} columns, {len(high)} high-band suggestions, "
        f"{right} right, precision {precision:.4f}. Columns that have a dictionary role: "
        f"{len(mappable)}, of which found in the high band: {found} ({found / len(mappable):.4f}), "
        f"in the high or medium band: {covered} ({coverage:.4f})."
    )
    assert len(high) >= 100, "the measure needs a real number of suggestions behind it"
    assert precision >= ROLE_PRECISION_MIN
    assert len(mappable) >= 250
    assert coverage >= ROLE_COVERAGE_MIN
