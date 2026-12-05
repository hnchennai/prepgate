# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-1: the `detect_pii` step. Design section 11, tests 4 to 15 and 23.

Every value in a test file is made up. Aadhaar-like numbers are random digits with a
check digit worked out here.
"""

import json
import random
from pathlib import Path

import pytest

from helpers import ingest_context, lineage_events, read_manifest
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import ErrorCode, LineageViolation
from prepgate_engine.ingest.step import IngestStep
from prepgate_engine.pii.step import STEP_NAME, DetectPiiStep, text_spans
from prepgate_engine.pii.validators import verhoeff_valid
from prepgate_engine.pipeline import Pipeline, column_fingerprints
from prepgate_engine.profile.step import PROFILE_NAME, ProfileStep

ROWS = 240
FIRST = [
    "Asha",
    "Ravi",
    "Meena",
    "Karthik",
    "Lakshmi",
    "Imran",
    "Divya",
    "Suresh",
    "Anita",
    "Vijay",
]
LAST = ["Rao", "Iyer", "Khan", "Nair", "Patel", "Singh", "Das", "Menon", "Reddy", "Bose", "Pillai"]
STREETS = ["MG Road", "Anna Nagar", "Park Street", "Lake Colony", "Temple Lane", "Sector 9"]
CITIES = ["Chennai", "Pune", "Kochi", "Indore", "Mysuru"]


def aadhaar(rng: random.Random, *, valid: bool = True) -> str:
    body = str(rng.randint(2, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(10))
    return next(body + str(d) for d in range(10) if verhoeff_valid(body + str(d)) is valid)


def digits(rng: random.Random, count: int, first: str = "123456789") -> str:
    return rng.choice(first) + "".join(str(rng.randint(0, 9)) for _ in range(count - 1))


def column_values(kind: str, rng: random.Random) -> list[str]:
    def name() -> str:
        return f"{rng.choice(FIRST)} {rng.choice('ABCDEKMNPRSTV')} {rng.choice(LAST)}"

    def address() -> str:
        return (
            f"{rng.randint(1, 400)}, {rng.choice(STREETS)}, {rng.choice(CITIES)} "
            f"{rng.randint(110001, 699999)}"
        )

    makers = {
        "loan": lambda n: f"LN{n:07d}",
        "amount": lambda n: str(rng.randint(50, 900) * 1000),
        "pan": lambda n: (
            "".join(rng.choice("ABCDEFGH") for _ in range(3))
            + "P"
            + rng.choice("KLMN")
            + digits(rng, 4)
            + rng.choice("ABCD")
        ),
        "aadhaar": lambda n: aadhaar(rng),
        "random12": lambda n: digits(rng, 12, "23456789"),
        "mobile": lambda n: digits(rng, 10, "6789"),
        "mobile91": lambda n: "91" + digits(rng, 10, "6789"),
        "serial10": lambda n: f"{7000000000 + n}",
        "email": lambda n: f"user{n}.{rng.choice(LAST).lower()}@example.com",
        "ifsc": lambda n: (
            rng.choice(["HDFC", "SBIN", "ICIC"]) + "0" + f"A{rng.randint(10000, 99999)}"
        ),
        "account": lambda n: digits(rng, rng.choice([11, 12, 14])),
        "name": lambda n: name(),
        "address": lambda n: address(),
        "remark": lambda n: rng.choice(
            [
                "customer asked for a call back next week",
                f"spoke to borrower, alternate number {digits(rng, 10, '6789')} noted",
                "promise to pay on the fifth of next month",
                "not reachable, left a message with family",
            ]
        ),
        "dob": lambda n: (
            f"{rng.randint(1, 28):02d}/{rng.randint(1, 12):02d}/{rng.randint(1960, 1999)}"
        ),
        "date": lambda n: f"{rng.randint(13, 28):02d}/{rng.randint(1, 12):02d}/2025",
        "pin": lambda n: str(rng.randint(110001, 699999)),
        "gender": lambda n: rng.choice(["M", "F", "Male", "Female"]),
        "flag": lambda n: rng.choice(["Y", "N"]),
        "product": lambda n: rng.choice(["HOMELOAN", "GOLDLOAN", "TWOWHEELER"]),
        "staff": lambda n: rng.choice(["Asha Rao", "Ravi Iyer", "Imran Khan"]),
        "city": lambda n: rng.choice(CITIES),
    }
    return [makers[kind](n) for n in range(1, ROWS + 1)]


def tape(columns: list[tuple[str, str]], *, edit: dict[str, dict[int, str]] | None = None) -> bytes:
    """A CSV of 240 rows. `columns` is (header, kind). `edit` overwrites single cells."""
    rng = random.Random(20261127)
    data = {header: column_values(kind, rng) for header, kind in columns}
    for header, cells in (edit or {}).items():
        for row, text in cells.items():
            data[header][row] = text
    lines = [",".join(header for header, _ in columns)]
    for row in range(ROWS):
        lines.append(",".join(f'"{data[header][row]}"' for header, _ in columns))
    return ("\n".join(lines) + "\n").encode("utf-8")


def detected(tmp_path: Path, data: bytes) -> RunContext:
    ctx = ingest_context(tmp_path, data)
    IngestStep().run(ctx)
    return DetectPiiStep().run(ctx)


BASE = [("loan_id", "loan"), ("sanctioned_amount", "amount")]


def test_detect_changes_no_cell(tmp_path: Path) -> None:
    data = tape([*BASE, ("aadhaar_no", "aadhaar"), ("remarks", "remark"), ("pan_no", "pan")])
    ctx = ingest_context(tmp_path, data)
    IngestStep().run(ctx)
    before = column_fingerprints(ctx.frame)
    DetectPiiStep().run(ctx)
    assert column_fingerprints(ctx.frame) == before


def test_aadhaar_column_with_scientific_cells_is_tagged_aadhaar(tmp_path: Path) -> None:
    """Scenario 3 on a CSV: damaged cells count toward the tag and nothing is repaired."""
    damaged = {row: "4.12346E+11" for row in range(0, 60)}
    ctx = detected(tmp_path, tape([*BASE, ("aadhaar_no", "aadhaar")], edit={"aadhaar_no": damaged}))
    meta = ctx.columns["aadhaar_no"]
    assert (meta.pii_class, meta.suggested_action, meta.pii_cleared) == ("aadhaar", "token", False)
    assert meta.pii_basis == ["header_hint", "value_share"]
    assert meta.pii_stats["cells_damaged"] == 60 and meta.pii_stats["cells_valid"] == ROWS - 60
    assert ctx.frame is not None and ctx.frame["aadhaar_no"][0] == "4.12346E+11"


def test_a_header_named_aadhaar_with_failing_checksums_is_still_masked(tmp_path: Path) -> None:
    """Decision 6 and D17: the header says Aadhaar, so the whole column is that class."""
    rng = random.Random(4)
    bad = {row: aadhaar(rng, valid=False) for row in range(ROWS)}
    ctx = detected(tmp_path, tape([*BASE, ("aadhaar_no", "aadhaar")], edit={"aadhaar_no": bad}))
    meta = ctx.columns["aadhaar_no"]
    assert meta.pii_class == "aadhaar" and meta.needs_review is True
    assert meta.pii_stats["cells_valid"] == 0 and meta.pii_cleared is False


def test_twelve_digit_loan_numbers_are_a_lookalike_not_aadhaar(tmp_path: Path) -> None:
    ctx = detected(tmp_path, tape([*BASE, ("loan_account_no", "random12")]))
    meta = ctx.columns["loan_account_no"]
    assert meta.pii_class is None and meta.pii_cleared is False
    assert meta.pii_basis[:2] == ["lookalike_aadhaar", "checksum_share_at_chance"]
    assert 0.03 < meta.pii_stats["checksum_share"] < 0.2
    assert text_spans(ctx) == {}, "a look-alike column is not scanned cell by cell"


def test_headerless_valid_aadhaar_column_is_tagged_for_review(tmp_path: Path) -> None:
    ctx = detected(tmp_path, tape([*BASE, ("col_7", "aadhaar")]))
    meta = ctx.columns["col_7"]
    assert (meta.pii_class, meta.pii_basis, meta.needs_review) == ("aadhaar", ["value_share"], True)


def test_mobile_column_with_country_code_is_not_aadhaar(tmp_path: Path) -> None:
    ctx = detected(tmp_path, tape([*BASE, ("col_5", "mobile91")]))
    meta = ctx.columns["col_5"]
    assert (meta.pii_class, meta.needs_review) == ("mobile", True)


def test_ten_digit_customer_ids_are_not_mobile(tmp_path: Path) -> None:
    ctx = detected(tmp_path, tape([*BASE, ("customer_id", "mobile"), ("col_4", "serial10")]))
    blocked, serial = ctx.columns["customer_id"], ctx.columns["col_4"]
    assert blocked.pii_class is None and blocked.pii_basis[:2] == [
        "lookalike_mobile",
        "header_block",
    ]
    assert serial.pii_class is None
    assert serial.pii_basis[:2] == ["lookalike_mobile", "leading_digits_not_spread"]
    assert not blocked.pii_cleared and not serial.pii_cleared


def test_flag_column_named_after_a_class_is_not_tagged(tmp_path: Path) -> None:
    ctx = detected(tmp_path, tape([*BASE, ("pan_verified_flag", "flag"), ("pan_no", "pan")]))
    assert ctx.columns["pan_verified_flag"].pii_class is None
    assert ctx.columns["pan_no"].pii_class == "pan"


def test_bank_account_needs_header_or_ifsc_neighbour(tmp_path: Path) -> None:
    columns = [
        *BASE,
        ("bank_account_no", "account"),
        ("ifsc_code", "ifsc"),
        ("col_5", "account"),
        ("city", "city"),
        ("state", "city"),
        ("col_8", "account"),
        ("receipt_no", "account"),
    ]
    ctx = detected(tmp_path, tape(columns))
    named, near, far = (ctx.columns[name] for name in ("bank_account_no", "col_5", "col_8"))
    assert (named.pii_class, named.pii_basis) == ("bank_account", ["header_hint", "value_share"])
    assert (near.pii_class, near.pii_basis) == ("bank_account", ["neighbour_ifsc", "value_share"])
    assert near.needs_review is True
    assert far.pii_class is None and far.pii_cleared is False
    assert ctx.columns["receipt_no"].pii_class is None
    assert ctx.columns["ifsc_code"].suggested_action == "partial"


def test_name_and_address_columns_tagged_by_header_and_shape(tmp_path: Path) -> None:
    columns = [*BASE, ("customer_name", "name"), ("residence_address", "address")]
    columns += [("branch_name", "city"), ("father_name", "flag")]
    ctx = detected(tmp_path, tape(columns))
    name, address = ctx.columns["customer_name"], ctx.columns["residence_address"]
    assert (name.pii_class, name.suggested_action) == ("name", "token")
    assert (address.pii_class, address.suggested_action) == ("address", "redact")
    assert ctx.columns["branch_name"].pii_class is None
    # The header names a person and the cells are flags: not tagged, never cleared.
    odd = ctx.columns["father_name"]
    assert odd.pii_class is None and odd.pii_cleared is False and odd.needs_review is True
    assert odd.pii_basis[:2] == ["header_hint", "shape_not_met"]


def test_headerless_name_column_is_tagged_for_review(tmp_path: Path) -> None:
    ctx = detected(tmp_path, tape([*BASE, ("col_3", "name"), ("col_4", "address")]))
    name, address = ctx.columns["col_3"], ctx.columns["col_4"]
    assert (name.pii_class, name.pii_basis, name.needs_review) == ("name", ["shape_only"], True)
    assert (address.pii_class, address.pii_basis) == ("address", ["shape_only"])


def test_free_text_column_is_flagged_may_hold_names(tmp_path: Path) -> None:
    """Scenario 4, detection half, on a small file."""
    data = tape([*BASE, ("collector_remarks", "remark")])
    ctx = detected(tmp_path, data)
    meta = ctx.columns["collector_remarks"]
    assert (meta.pii_class, meta.suggested_action) == ("free_text", "replace_found")
    assert meta.pii_flags == ["may_hold_names"] and meta.pii_cleared is False
    rng = random.Random(20261127)
    for _, kind in BASE:
        column_values(kind, rng)
    with_number = sum("alternate number" in cell for cell in column_values("remark", rng))
    assert 20 < with_number < ROWS
    assert meta.pii_stats["cells_with_mobile"] == meta.pii_stats["spans_mobile"] == with_number
    spans = text_spans(ctx)["collector_remarks"]
    assert len(spans) == with_number
    assert all(span.pii_class == "mobile" for found in spans.values() for span in found)


def test_python_scanner_sees_only_candidate_cells(tmp_path: Path) -> None:
    seen: list[int] = []

    class Counting:
        name = "native/v1"

        def scan(self, text: str) -> list:
            seen.append(1)
            return []

    columns = [*BASE, ("collector_remarks", "remark"), ("customer_name", "name"), ("pan_no", "pan")]
    ctx = ingest_context(tmp_path, tape(columns))
    IngestStep().run(ctx)
    DetectPiiStep(Counting()).run(ctx)
    rng = random.Random(20261127)
    for _, kind in BASE:
        column_values(kind, rng)
    assert len(seen) == sum("alternate number" in cell for cell in column_values("remark", rng))


def test_quasi_identifiers_are_flagged_and_not_masked(tmp_path: Path) -> None:
    columns = [*BASE, ("dob", "dob"), ("pin_code", "pin"), ("gender", "gender")]
    columns += [("col_6", "pin"), ("col_7", "gender"), ("col_8", "dob"), ("disbursal_date", "date")]
    ctx = detected(tmp_path, tape(columns))
    for name, class_id in [
        ("dob", "quasi_dob"),
        ("pin_code", "quasi_pin_code"),
        ("gender", "quasi_gender"),
    ]:
        meta = ctx.columns[name]
        assert (meta.pii_class, meta.suggested_action, meta.pii_cleared) == (
            class_id,
            "keep",
            False,
        )
        assert meta.pii_basis == ["header_hint", "value_shape"]
    # No header says so: the values alone are enough to keep the column value-free.
    for name, class_id in [
        ("col_6", "quasi_pin_code"),
        ("col_7", "quasi_gender"),
        ("col_8", "quasi_dob"),
    ]:
        meta = ctx.columns[name]
        assert (meta.pii_class, meta.needs_review, meta.pii_cleared) == (class_id, True, False)
    assert ctx.columns["disbursal_date"].pii_cleared is True


def test_only_clear_columns_are_marked_clear(tmp_path: Path) -> None:
    """Decision 11. Every column has a basis, and anything in doubt stays uncleared."""
    columns = [
        *BASE,
        ("disbursal_date", "date"),
        ("settlement_flag", "flag"),
        ("product", "product"),
        ("verified_by", "staff"),
        ("col_7", "product"),
        ("emi_amount", "amount"),
        ("marital_status", "flag"),
        ("customer_name", "name"),
    ]
    stray = {"emi_amount": {17: "9876543210"}}
    ctx = detected(tmp_path, tape(columns, edit=stray))
    cleared = {name for name, meta in ctx.columns.items() if meta.pii_cleared}
    # Fix round 1: every cleared column has a role of the allow-list, so the basis always
    # ends in `known_role`. The amount column of this small tape is no longer cleared:
    # 240 amounts that are nearly all different and nearly all six digits long read like
    # ids (B2), and the rule does not take the header's word for it.
    assert cleared == {"disbursal_date", "settlement_flag", "product"}
    assert all(meta.pii_basis for meta in ctx.columns.values())
    basis = {name: meta.pii_basis for name, meta in ctx.columns.items()}
    for name in cleared:
        assert basis[name] == ["clearable_type", "no_pattern_hits", "known_role"]
    assert basis["sanctioned_amount"] == ["id_like_numbers"]
    # A short list of staff names under a header the dictionary does not know. It reads
    # like names, so a person is asked to look (S6).
    assert basis["verified_by"] == ["role_unknown", "name_like_shape"]
    assert ctx.columns["verified_by"].needs_review and basis["col_7"] == ["role_unknown"]
    # One mobile number typed into an amount column says whose it is.
    assert basis["emi_amount"] == ["pattern_hits"] and ctx.columns["emi_amount"].needs_review
    assert basis["loan_id"] == ["type_not_clearable", "role_expects_id", "role_not_clearable"]
    assert basis["marital_status"] == ["role_not_clearable", "protected_attribute"]


def test_a_long_unclassified_text_column_stays_uncleared(tmp_path: Path) -> None:
    rng = random.Random(8)
    words = {
        row: f"{rng.choice(LAST)}{rng.randint(1, 9999)} {rng.choice(CITIES)}x"
        for row in range(ROWS)
    }
    ctx = detected(tmp_path, tape([*BASE, ("dealer", "city")], edit={"dealer": words}))
    meta = ctx.columns["dealer"]
    assert meta.pii_class is None and meta.pii_cleared is False
    assert meta.pii_basis == ["unclassified_text", "role_unknown"]


def test_detection_writes_one_event_per_column_with_counts_only(tmp_path: Path) -> None:
    """Criterion I. Design section 7."""
    columns = [
        *BASE,
        ("aadhaar_no", "aadhaar"),
        ("collector_remarks", "remark"),
        ("pin_code", "pin"),
    ]
    columns += [("loan_account_no", "random12"), ("disbursal_date", "date")]
    ctx = ingest_context(tmp_path, tape(columns))
    Pipeline([IngestStep(), DetectPiiStep()]).run(ctx)
    events = [event for event in lineage_events(ctx) if event["step"] == STEP_NAME]
    per_column = {event["column"]: event for event in events if event["column"] is not None}
    assert list(per_column) == [header for header, _ in columns]
    # Fix round 1, B2: the amounts of this small tape read like ids and stay hidden.
    assert [event["operation"] for event in per_column.values()] == [
        "pii_not_cleared",
        "pii_not_cleared",
        "pii_tag",
        "pii_tag",
        "pii_quasi",
        "pii_lookalike",
        "pii_cleared",
    ]
    assert all(event["rows_affected"] == 0 for event in events)
    tagged = per_column["aadhaar_no"]["parameters"]
    assert tagged["pii_class"] == "aadhaar" and tagged["suggested_action"] == "token"
    assert tagged["cells_valid"] == ROWS and tagged["cleared"] is False
    assert per_column["loan_account_no"]["parameters"]["resembles"] == "aadhaar"
    for event in events:
        for key, value in event["parameters"].items():
            words = value if isinstance(value, list) else [value]
            for word in words:
                # A count, a share, a flag, or a word written in code or config.
                assert (
                    not isinstance(word, str)
                    or word.replace("_", "").replace("/", "").replace(".", "").isalnum()
                ), key
    summary = events[-1]
    assert summary["operation"] == "pii_summary" and summary["column"] is None
    assert summary["parameters"]["columns_scanned"] == len(columns)
    assert summary["parameters"]["columns_tagged"] == 2
    assert summary["parameters"]["columns_cleared"] == 1
    assert summary["parameters"]["scanner"] == "native/v1"
    sidecar = ctx.columns_json()["aadhaar_no"]
    assert {
        "pii_class",
        "pii_basis",
        "pii_cleared",
        "needs_review",
        "pii_stats",
        "suggested_action",
    } <= set(sidecar)


class ClearsWithoutSaying:
    name = "detect_pii"
    phase = Phase.INSPECT

    def __init__(self, field: str, value: object) -> None:
        self.field, self.value = field, value

    def run(self, ctx: RunContext) -> RunContext:
        setattr(ctx.columns["sanctioned_amount"], self.field, self.value)
        return ctx


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("pii_cleared", True),
        ("pii_class", "name"),
        ("suggested_action", "keep"),
        ("pii_basis", ["x"]),
        ("needs_review", True),
        ("pii_stats", {"non_null": 1}),
        ("masking_action", "keep"),
    ],
)
def test_a_metadata_change_without_an_event_stops_the_run(
    tmp_path: Path, field: str, value: object
) -> None:
    """Criterion I: no change to what is shown or masked without a lineage event."""
    ctx = ingest_context(tmp_path, tape(BASE))
    with pytest.raises(LineageViolation) as caught:
        Pipeline([IngestStep(), ClearsWithoutSaying(field, value)]).run(ctx)
    assert caught.value.code is ErrorCode.LINEAGE_VIOLATION
    assert '"operation":"step_failed"' in ctx.lineage.path.read_text()


def test_only_the_detect_step_sets_the_cleared_flag() -> None:
    src = Path(__file__).parents[1] / "src" / "prepgate_engine"
    setters = sorted(
        str(path.relative_to(src))
        for path in src.rglob("*.py")
        if ".pii_cleared = " in path.read_text(encoding="utf-8")
        or "pii_cleared=True" in path.read_text(encoding="utf-8")
    )
    # Slice 3a-2, decision 6: a person can un-clear a column in the reviewed file, and
    # the review step of Apply takes that in. It may only ever write False.
    assert setters == ["apply/review.py", "pii/step.py"]
    review = (src / "apply" / "review.py").read_text(encoding="utf-8")
    assert review.count(".pii_cleared = ") == review.count(".pii_cleared = False") == 1
    assert "pii_cleared=True" not in review


def test_the_cleared_tier_follows_detection_in_the_profile(tmp_path: Path) -> None:
    """Decision 12: the profile shows values for the columns detection cleared, and no others."""
    columns = [*BASE, ("product", "product"), ("customer_name", "name"), ("pin_code", "pin")]
    ctx = ingest_context(tmp_path, tape(columns))
    Pipeline([IngestStep(), DetectPiiStep(), ProfileStep()]).run(ctx)
    profile = json.loads(ctx.storage.read_bytes(PROFILE_NAME))
    tiers = {column["name"]: column["tier"] for column in profile["columns"]}
    assert tiers == {
        "loan_id": "value_free",
        "sanctioned_amount": "value_free",  # fix round 1, B2: reads like ids on this tape
        "product": "cleared",
        "customer_name": "value_free",
        "pin_code": "value_free",
    }
    product = next(column for column in profile["columns"] if column["name"] == "product")
    assert {item["value"] for item in product["values"]["top_values"]} == {
        "HOMELOAN",
        "GOLDLOAN",
        "TWOWHEELER",
    }
    assert all("values" not in c for c in profile["columns"] if c["tier"] == "value_free")


NOT_SHOWN = ("pii", "quasi", "free_text")


def test_fail_closed_no_pii_quasi_or_free_text_column_is_cleared_on_the_ci_set(
    ci_dir: Path, ci_bundles: dict[str, Path]
) -> None:
    """Criterion E, on every `ci` fixture."""
    cleared_clean = uncleared_clean = checked = 0
    basis: dict[str, int] = {}
    for name, bundle in ci_bundles.items():
        truth = {c["position"]: c["truth"]["kind"] for c in read_manifest(ci_dir / name)["columns"]}
        columns = json.loads((bundle / "columns.json").read_text())
        profile = json.loads((bundle / "profile.json").read_text())
        tiers = {column["position"]: column["tier"] for column in profile["columns"]}
        for meta in columns.values():
            kind = truth.get(meta["position"])
            if kind is None:
                assert meta["pii_cleared"] is False, "a column beyond the header is never shown"
                continue
            assert meta["pii_basis"], "every column has a basis"
            assert (tiers[meta["position"]] == "cleared") == meta["pii_cleared"]
            if kind in NOT_SHOWN:
                checked += 1
                assert meta["pii_cleared"] is False, (name, meta["position"])
            elif meta["pii_cleared"]:
                cleared_clean += 1
            else:
                uncleared_clean += 1
                for code in meta["pii_basis"]:
                    basis[code] = basis.get(code, 0) + 1
    assert checked > 300 and cleared_clean > 100
    print(
        f"MEASURED ci set: {cleared_clean} clean or look-alike columns cleared, "
        f"{uncleared_clean} left uncleared, basis counts {dict(sorted(basis.items()))}"
    )


@pytest.mark.slow
def test_happy_path_tags_nine_columns_and_keeps_every_pii_column_value_free(
    demo_dir: Path, demo_bundles: dict[str, Path]
) -> None:
    """Scenario 1, and criterion E on the demo set."""
    masking = {"pan", "aadhaar", "mobile", "email", "ifsc", "bank_account", "name", "address"}
    for name, bundle in demo_bundles.items():
        manifest = read_manifest(demo_dir / name)
        truth = {c["position"]: c["truth"] for c in manifest["columns"]}
        columns = json.loads((bundle / "columns.json").read_text())
        tagged = 0
        for meta in columns.values():
            fact = truth[meta["position"]]
            if fact["kind"] in NOT_SHOWN:
                assert meta["pii_cleared"] is False
            if fact["kind"] == "pii":
                assert meta["pii_class"] == fact["class"]
            tagged += meta["pii_class"] in masking
        assert tagged == manifest["totals"]["pii_columns"]
    retail = json.loads((demo_bundles["nbfc_retail_100k.csv"] / "columns.json").read_text())
    assert sum(meta["pii_class"] in masking for meta in retail.values()) == 9
    assert len(retail) == 42


@pytest.mark.slow
def test_scenario_3_damaged_aadhaar_column_is_still_aadhaar_and_nothing_is_repaired(
    demo_dir: Path, demo_bundles: dict[str, Path], tmp_path: Path
) -> None:
    """Criterion C. 1,800 cells of the workbook's Aadhaar column are stored as numbers."""
    name = "psb_mis_extract.xlsx"
    manifest = read_manifest(demo_dir / name)
    truth = next(c for c in manifest["columns"] if c["truth"].get("class") == "aadhaar")
    assert truth["stored"]["number"] == 1800
    columns = json.loads((demo_bundles[name] / "columns.json").read_text())
    meta = next(m for m in columns.values() if m["position"] == truth["position"])
    assert (meta["pii_class"], meta["suggested_action"]) == ("aadhaar", "token")
    assert meta["pii_stats"]["cells_stored_as_number"] == 1800
    assert meta["pii_stats"]["cells_damaged"] >= 1800 and meta["pii_cleared"] is False
    # Nothing is changed in the frame: the step leaves every fingerprint as ingest made it.
    from checks_helpers import manifest_inputs

    ctx = ingest_context(tmp_path, demo_dir / name, inputs=manifest_inputs(manifest))
    IngestStep().run(ctx)
    before = column_fingerprints(ctx.frame)
    DetectPiiStep().run(ctx)
    assert column_fingerprints(ctx.frame) == before


@pytest.mark.slow
def test_scenario_4_the_demo_remarks_hold_312_cells_with_a_mobile(
    demo_dir: Path, demo_bundles: dict[str, Path]
) -> None:
    """Criterion D."""
    name = "nbfc_retail_100k.csv"
    scenario = next(
        s for s in read_manifest(demo_dir / name)["scenarios"] if s["id"] == "spec-10-scenario-4"
    )
    assert scenario["cells_with_mobile"] == 312
    columns = json.loads((demo_bundles[name] / "columns.json").read_text())
    meta = columns["collector_remarks"]
    assert meta["position"] == scenario["position"]
    assert meta["pii_stats"]["cells_with_mobile"] == 312
    assert meta["pii_class"] == "free_text" and meta["pii_flags"] == ["may_hold_names"]
    assert meta["suggested_action"] == "replace_found" and meta["pii_cleared"] is False
