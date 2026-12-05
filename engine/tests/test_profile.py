# SPDX-License-Identifier: Apache-2.0
"""Type inference and the value-free profile. Spec section 5 and AC 4.

No column is cleared in this slice, so the profile shows counts, null rate, distinct
count, inferred type, length range and guarded value shapes. The cleared tier is
tested by setting the flag in a test step. No production path sets it.
"""

import json
from collections import Counter
from pathlib import Path

import polars as pl
import pytest

from helpers import AS_OF, REPO_CONFIG, ingest_context
from prepgate_engine.config import load_config
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.step import IngestStep
from prepgate_engine.pipeline import Pipeline, column_fingerprints
from prepgate_engine.profile.shapes import shape_expr
from prepgate_engine.profile.step import PROFILE_NAME, ProfileStep
from prepgate_engine.profile.tiers import CLEARED_KEYS, VALUE_FREE_KEYS, check_column
from prepgate_engine.run_inputs import RunInputs
from prepgate_engine.settings import load_parsing_settings, load_profile_settings
from test_parsing import per_cell_problems

PARSING = load_parsing_settings(load_config(REPO_CONFIG))
TYPE_AGREEMENT_MIN = 0.90
TYPE_EXACT_MATCH_MIN = 0.54  # 314 of 578 when fix round 1 pinned it
# (manifest type, inferred type) for every ci column that is not an exact match, as
# measured in fix round 1. Any drift in inference moves a count and fails the test.
# Re-measured on generator 0.1.2, which reseeds every tape: category read as code was 52.
NOT_EXACT_PAIRS: dict[tuple[str, str], int] = {
    ("text", "free_text"): 109,
    ("category", "code"): 55,
    ("amount", "integer"): 32,
    ("code", "id"): 30,
    ("code", "integer"): 16,
    ("amount", "decimal"): 6,
    ("text", "category"): 6,
}
# The pairs above that the compatibility table does not accept: real misses. None now.
# History: a flag column with 1% stray cells was typed code (fixed in 2a-i, fix round 1).
# On generator 0.1.1 the bank account column of corpus_08 was typed decimal, because the
# leading-zero rule was asked after the number rules. It is now asked first, which also
# turned five id columns that were read as integers into ids.
TYPE_MISSES: set[tuple[str, str]] = set()
VALUE_KEYS = {
    "values",
    "numeric",
    "dates",
    "min",
    "max",
    "mean",
    "median",
    "quantiles",
    "top_values",
    "sample",
    "samples",
    "value",
}


class Clear:
    """Test-only stand-in for PII detection: marks the named columns as cleared."""

    name = "detect_pii"
    phase = Phase.INSPECT

    def __init__(self, *names: str) -> None:
        self.names = names

    def run(self, ctx: RunContext) -> RunContext:
        for name in self.names:
            ctx.columns[name].pii_cleared = True
            # Slice 3a-1: the runner refuses a cleared flag that no lineage event names.
            ctx.lineage.emit(step=self.name, operation="pii_cleared", column=name)
        return ctx


def inspect(tmp_path: Path, source: Path | bytes, *extra: object, **kwargs: object) -> dict:
    ctx = ingest_context(tmp_path, source, **kwargs)  # type: ignore[arg-type]
    Pipeline([IngestStep(), *extra, ProfileStep()]).run(ctx)  # type: ignore[list-item]
    return json.loads(ctx.storage.read_bytes(PROFILE_NAME))


def column(profile: dict, name: str) -> dict:
    return next(c for c in profile["columns"] if c["name"] == name)


def tape(rows: int = 300) -> bytes:
    """A made-up tape wide enough to exercise every guard. No value here is a real id."""
    lines = ["loan_id,pan,gender,state,amount,rate,disb_dt,flag,remarks,mobile,customer_name,rare"]
    for n in range(rows):
        pan = f"ABCP{'KLMNT'[n % 5]}{1000 + n}{'XYZQW'[n % 5]}"
        mobile = f"9{800000000 + n}" if n % 3 else f"+91 98{n:03d} {10000 + n}"
        remark = f"Customer asked for a call back after {n} days at the branch"
        rare = "Zq-77" if n < 5 else f"R{n:05d}"
        lines.append(
            f"LN{n:08d},{pan},{'MF'[n % 2]},{('Tamil Nadu', 'Kerala', 'Goa')[n % 3]},"
            f'"{1 + n % 9},{10 + n % 80:02d},{100 + n:03d}",{9 + (n % 13) * 0.25},'
            f"{1 + n % 28:02d}-{1 + n % 12:02d}-2026,{'YN'[n % 2]},{remark},{mobile},"
            f"Person {n} Name,{rare}"
        )
    return ("\n".join(lines) + "\n").encode()


# --- type inference ---


def test_types_of_a_made_up_tape_are_inferred_from_text(tmp_path: Path) -> None:
    profile = inspect(tmp_path, tape())
    types = {c["name"]: c["inferred_type"] for c in profile["columns"]}
    assert types == {
        "loan_id": "id",
        "pan": "id",
        "gender": "code",
        "state": "category",
        "amount": "amount",
        "rate": "decimal",
        "disb_dt": "date",
        "flag": "boolean",
        "remarks": "free_text",
        "mobile": "id",
        "customer_name": "free_text",
        "rare": "id",
    }
    pan = column(profile, "pan")
    assert pan["parse_share"] == 1.0 and pan["type_shares"]["id"] == 1.0
    assert column(profile, "disb_dt")["date_formats"] == {"dmy_dash": 300}


def test_digit_column_with_a_share_of_leading_zeros_is_an_id_before_it_is_a_number(
    tmp_path: Path,
) -> None:
    """The leading-zero rule is asked before the number rules.

    The account column has mixed lengths, 5% of cells with a leading zero and three cells
    written with a ".0". Whole numbers are under the bar and decimals reach it, so asked
    after the number rules the column came out decimal, and a later standardise step could
    strip its zeros. One stray leading zero in 400 amounts does not make an id.

    Short digit runs are quantities: an income column where a few cells were typed with a
    leading zero stays a number, however many such cells it has above the share.
    """
    lines = ["loan_id,account,amount,monthly_income"]
    for n in range(400):
        account = str(10 ** (8 + n % 5) + n * 7919)
        if n % 20 == 0:
            account = "0" + account
        elif n in (1, 2, 3):
            account += ".0"
        amount = "0123456" if n == 7 else str(10 ** (4 + n % 4) + n * 31)
        income = f"0{20000 + n * 37}" if n % 50 == 0 else str(20000 + n * 37)
        lines.append(f"LN{n:06d},{account},{amount},{income}")
    profile = inspect(tmp_path, ("\n".join(lines) + "\n").encode())
    types = {c["name"]: c["inferred_type"] for c in profile["columns"]}
    assert types["account"] == "id", "5% leading zeros: an id, never a decimal"
    assert types["amount"] == "integer", "one stray leading zero in 400 is not an id"
    assert types["monthly_income"] == "integer", "2% zero-led cells in a 5-digit quantity"


def test_long_digit_runs_are_ids_and_leading_zeros_are_never_numbers(tmp_path: Path) -> None:
    lines = ["aadhaar,account,pin,tenure,score,serial,empty,mixed"]
    for n in range(200):
        aadhaar = f"{412345670000 + n * 7}" if n % 4 else f"4123 4567 {n:04d}"
        mixed = f"{n}" if n % 2 else f"note {n}"
        pin, tenure, score = 600001 + n % 40, 12 * (1 + n % 5), 300 + n % 600
        lines.append(f"{aadhaar},{n:012d},{pin},{tenure},{score},{n + 1},,{mixed}")
    profile = inspect(tmp_path, ("\n".join(lines) + "\n").encode())
    types = {c["name"]: c["inferred_type"] for c in profile["columns"]}
    assert types["aadhaar"] == "id", "twelve digits, some with spaces: an id, not a quantity"
    assert types["account"] == "id", "leading zeros: never a number"
    assert types["tenure"] == "integer" and types["score"] == "integer"
    assert types["serial"] == "integer"
    assert types["empty"] == "empty"
    assert types["mixed"] == "mixed"
    assert column(profile, "empty")["parse_share"] is None


def test_a_flag_column_with_a_few_stray_values_is_still_a_flag(tmp_path: Path) -> None:
    """Fix round 1, S4. 98.8% yes or no, and 24 stray cells: the bar is 95%, so it is a
    flag. Before, the strays made five distinct values and the column was typed code."""
    strays = ["x"] * 9 + ["p"] * 8 + ["2"] * 7
    flags = ["no"] * 1967 + ["yes"] * 9 + strays
    counts = ["0"] * 1200 + ["1"] * 740 + ["2"] * 40 + ["3"] * 20  # 97% are 0 or 1
    spelled = ["yes", "no", "y", "n"] * 500
    lines = ["settlement_flag,dependents_count,closure_flag"]
    lines += [f"{a},{b},{c}" for a, b, c in zip(flags, counts, spelled, strict=True)]
    profile = inspect(tmp_path, ("\n".join(lines) + "\n").encode())
    flag = column(profile, "settlement_flag")
    assert flag["inferred_type"] == "boolean" and flag["parse_share"] == 0.988
    assert column(profile, "dependents_count")["inferred_type"] == "integer", (
        "a count is not a flag"
    )
    assert column(profile, "closure_flag")["inferred_type"] == "code", "four spellings, as before"


def test_type_inference_agrees_with_the_manifest_on_the_ci_set(
    ci_profiles: dict[str, tuple[dict, dict]],
) -> None:
    """Criterion G, and what it measures (fix round 1, S4).

    Three numbers, each asserted:
    - Agreement, at least 90%. The inferred type is one the compatibility table in
      parsing.yaml lists for the manifest's type. The table is loose on purpose: shape
      alone cannot tell a code from a category or a name from other text.
    - Exact match, at least 54%. The inferred type is the manifest's type, word for word.
      It is low because the generator and the engine name types at different grain.
    - Every pair that is not an exact match, counted and pinned as a dict. A change in
      inference moves a count and fails here, so the loose table cannot hide a drift.
    """
    table = {**PARSING.type_compatibility, "decimal": PARSING.type_compatibility["number"]}
    total = agree = exact = 0
    misses: Counter[tuple[str, str]] = Counter()
    pairs: Counter[tuple[str, str]] = Counter()
    by_file: dict[str, list[int]] = {}
    for name, (manifest, profile) in sorted(ci_profiles.items()):
        empty = set(manifest["structure"]["empty_columns"])
        for truth in manifest["columns"]:
            got = profile["columns"][truth["position"] - 1]
            assert truth["position"] == got["position"]
            inferred = got["inferred_type"]
            if truth["position"] in empty:
                assert inferred == "empty", (name, truth["position"])
                continue
            total += 1
            ok = inferred in table[truth["type"]]
            agree += ok
            exact += inferred == truth["type"]
            by_file.setdefault(name, [0, 0])
            by_file[name][0] += ok
            by_file[name][1] += 1
            if inferred != truth["type"]:
                pairs[(truth["type"], inferred)] += 1
            if not ok:
                misses[(truth["type"], inferred)] += 1
    print(
        f"MEASURED types, ci set: {total} columns, agree {agree} ({agree / total:.4f}), "
        f"exact match {exact} ({exact / total:.4f}). Misses (manifest, inferred): "
        f"{sorted(misses.items())}"
    )
    print(f"MEASURED pairs that are not an exact match: {sorted(pairs.items())}")
    assert total > 500
    assert agree / total >= TYPE_AGREEMENT_MIN
    assert exact / total >= TYPE_EXACT_MATCH_MIN
    assert dict(pairs) == NOT_EXACT_PAIRS
    assert dict(misses) == {pair: n for pair, n in NOT_EXACT_PAIRS.items() if pair in TYPE_MISSES}
    defect = by_file["defects_2k.csv"]
    assert defect[0] / defect[1] >= TYPE_AGREEMENT_MIN, "the defect tape on its own"


# --- the value-free tier ---


def test_profile_value_free_tier_has_no_value_keys(
    ci_profiles: dict[str, tuple[dict, dict]],
) -> None:
    """Every column of every ci fixture: exactly the value-free key set, nothing else."""
    for name, (_, profile) in ci_profiles.items():
        for entry in profile["columns"]:
            assert set(entry) == VALUE_FREE_KEYS, (name, entry["position"])
            assert entry["tier"] == "value_free"
            check_column(entry)

    def keys(node: object, under: str = "") -> set[str]:
        """Every key in the document. `length.min` and `length.max` are the length range."""
        if isinstance(node, dict):
            own = {key for key in node if under != "length"}
            return own | {k for key, value in node.items() for k in keys(value, key)}
        if isinstance(node, list):
            return {k for value in node for k in keys(value, under)}
        return set()

    everything = keys([profile for _, profile in ci_profiles.values()])
    assert "rows" in everything and "shapes" in everything
    assert not everything & VALUE_KEYS


def test_an_unknown_key_in_a_column_is_refused_before_anything_is_written() -> None:
    good = dict.fromkeys(VALUE_FREE_KEYS)
    good["tier"] = "value_free"
    check_column(good)
    for extra in ("values", "sample", "top_values"):
        with pytest.raises(EngineError) as caught:
            check_column({**good, extra: ["x"]})
        assert caught.value.code is ErrorCode.PROFILE_SHAPE_INVALID
    with pytest.raises(EngineError):
        check_column({**dict.fromkeys(CLEARED_KEYS), "tier": "value_free"})


def test_counts_null_rate_distinct_and_length_range_are_reported(tmp_path: Path) -> None:
    # Fifteen distinct notes: three letters, each written one to five times over.
    lines = ["code,note"] + [
        f"C{n % 7},{'NA' if n % 10 == 0 else 'xyz'[n % 3] * (1 + n % 5)}" for n in range(200)
    ]
    lines[5] = "C9,   "
    lines[6] = "C9,"
    profile = inspect(tmp_path, ("\n".join(lines) + "\n").encode())
    note = column(profile, "note")
    assert (note["rows"], note["missing"], note["null_marker_count"]) == (200, 22, 20)
    assert note["non_missing"] == 178 and note["missing_rate"] == 0.11
    assert note["distinct_count"] == 15
    assert note["length"] == {"status": "listed", "min": 1, "max": 5}
    assert column(profile, "code")["distinct_count"] == 8
    assert profile["file"]["data_rows"] == 200 and profile["file"]["columns"] == 2
    assert profile["privacy"]["counts_withheld"] is False


def test_length_range_is_withheld_when_a_column_has_few_distinct_values(tmp_path: Path) -> None:
    """Fix round 1, S3. A column of Y and N has lengths 1 to 1. A column of five codes of
    five lengths has a range that all but names them. Under ten distinct values, no range."""
    withheld = {"status": "withheld_few_distinct_values", "min": None, "max": None}

    def notes(distinct: int) -> bytes:
        lines = ["loan_id,note,flag,blank"]
        lines += [f"L-{n:04d},{'q' * (1 + n % distinct)},{'YN'[n % 2]}," for n in range(200)]
        return ("\n".join(lines) + "\n").encode()

    nine = inspect(tmp_path / "nine", notes(9))
    assert column(nine, "note")["distinct_count"] == 9
    assert column(nine, "note")["length"] == withheld
    assert column(nine, "flag")["length"] == withheld
    assert column(nine, "loan_id")["length"] == {"status": "listed", "min": 6, "max": 6}
    assert column(nine, "blank")["length"] is None, "a column with no value has no length"

    ten = inspect(tmp_path / "ten", notes(10))
    assert column(ten, "note")["distinct_count"] == 10
    assert column(ten, "note")["length"] == {"status": "listed", "min": 1, "max": 10}

    # A small file hides its distinct counts. The length rule still reads the real count.
    small = notes(9).split(b"\n")
    few = inspect(tmp_path / "small", b"\n".join(small[:41]) + b"\n")
    assert column(few, "note")["distinct_count"] is None
    assert column(few, "note")["length"] == withheld
    assert column(few, "loan_id")["length"] == {"status": "listed", "min": 6, "max": 6}


def test_shapes_withheld_for_low_cardinality_free_text_and_small_groups(tmp_path: Path) -> None:
    profile = inspect(tmp_path, tape())
    assert column(profile, "pan")["shapes"] == {
        "status": "listed",
        "top": [{"shape": "AAAAA9999A", "count": 300}],
        "withheld_shapes": 0,
        "withheld_rows": 0,
    }
    gender = column(profile, "gender")["shapes"]
    assert gender["top"] == [], "one shape that stands for two values is a value in disguise"
    assert (gender["withheld_shapes"], gender["withheld_rows"]) == (1, 300)
    for name in ("remarks", "customer_name"):
        assert column(profile, name)["shapes"] == {
            "status": "withheld_free_text",
            "top": [],
            "withheld_shapes": 0,
            "withheld_rows": 0,
        }
    rare = column(profile, "rare")["shapes"]
    assert rare["top"] == [{"shape": "A99999", "count": 295}]
    assert (rare["withheld_shapes"], rare["withheld_rows"]) == (1, 5), "five rows are too few"
    mobile = column(profile, "mobile")["shapes"]
    assert [s["shape"] for s in mobile["top"]] == ["9999999999", "+99 99999 99999"]


def test_small_file_reports_no_shapes_and_no_distinct_counts(tmp_path: Path) -> None:
    profile = inspect(tmp_path, tape(rows=40))
    assert profile["privacy"]["counts_withheld"] is True
    for entry in profile["columns"]:
        assert entry["distinct_count"] is None
        assert entry["shapes"]["status"] == "withheld_small_file" and entry["shapes"]["top"] == []
        assert entry["rows"] == 40 and entry["inferred_type"]


def test_shape_alphabet_is_fixed_for_any_script_and_long_values_get_no_shape() -> None:
    settings = load_profile_settings(load_config(REPO_CONFIG))
    cells = ["Ab-12 x", "தமிழ் 12", "रमेश#1", "x\ty|z", "a" * 33, None]
    out = pl.DataFrame({"v": cells}).select(shape_expr(pl.col("v"), settings))["v"].to_list()
    assert out == ["Aa-99 a", "aaaaa 99", "aaaa#9", "a?a?a", None, None]


# --- the cleared tier, behind the flag ---


def test_cleared_flag_adds_values_block_and_uncleared_never_has_it(tmp_path: Path) -> None:
    profile = inspect(tmp_path, tape(), Clear("rate", "state", "disb_dt", "remarks", "amount"))
    for entry in profile["columns"]:
        cleared = entry["name"] in ("rate", "state", "disb_dt", "remarks", "amount")
        assert entry["tier"] == ("cleared" if cleared else "value_free")
        assert set(entry) == (CLEARED_KEYS if cleared else VALUE_FREE_KEYS)
        check_column(entry)
    # Fix round 1, B4: no minimum and no maximum, five percentiles of two significant
    # figures. This test pinned the minimum and the maximum before. Fix round 2, R2: no
    # mean either.
    rate = column(profile, "rate")["values"]
    assert rate["numeric"] == {
        "quantiles": {"p05": 9.0, "p25": 9.8, "p50": 10.0, "p75": 11.0, "p95": 12.0},
    }
    assert rate["dates"] is None and rate["top_values"] is None and rate["status"] == "listed"
    amount = column(profile, "amount")["values"]["numeric"]
    assert set(amount) == {"quantiles"}
    assert amount["quantiles"]["p05"] == 140000.0, "lakh commas are read, not stripped blindly"
    state = column(profile, "state")["values"]
    assert state["top_values"] == [
        {"value": "Goa", "count": 100},
        {"value": "Kerala", "count": 100},
        {"value": "Tamil Nadu", "count": 100},
    ]
    dates = column(profile, "disb_dt")["values"]["dates"]
    assert dates == {
        "quantiles": {
            "p05": "2026-01",
            "p25": "2026-03",
            "p50": "2026-06",
            "p75": "2026-09",
            "p95": "2026-12",
        }
    }, "months only, never a day"
    remarks = column(profile, "remarks")["values"]
    assert remarks == {
        "status": "listed",
        "numeric": None,
        "dates": None,
        "top_values": None,
        "top_values_withheld": 0,
    }


def test_no_production_step_sets_the_cleared_flag() -> None:
    """Nothing in this slice clears a column. Only a later PII detection step may."""
    src = Path(__file__).parents[1] / "src" / "prepgate_engine"
    setters = [
        path.name
        for path in src.rglob("*.py")
        if "pii_cleared = True" in path.read_text(encoding="utf-8")
        or "pii_cleared=True" in path.read_text(encoding="utf-8")
    ]
    assert setters == []


# --- file facts, the step itself ---


def test_profile_carries_the_ingest_report_run_inputs_and_config_hashes(
    ci_profiles: dict[str, tuple[dict, dict]],
) -> None:
    manifest, profile = ci_profiles["defects_2k.csv"]
    assert profile["schema_version"] == "1.0"
    assert "run_id" not in profile, "a run id would make two runs differ"
    assert profile["file"]["raw_sha256"] == manifest["file"]["sha256"]
    assert profile["file"]["raw_bytes"] == manifest["file"]["bytes"]
    assert profile["structure"]["blank_headers"] == [1]
    assert profile["structure"]["total_rows"] == [{"source_row": 2002, "basis": "keyword"}]
    assert profile["run_inputs"] == {
        "as_of_date": "2026-10-31",
        "outcome_column": "Converted Flag",
        "outcome_meaning": "converted",
        "use_cases": [],
    }
    config = load_config(REPO_CONFIG)
    assert profile["config"] == {
        name: {"version": config.files[path].version, "sha256": config.files[path].sha256}
        for name, path in (
            ("ingest", "ingest/ingest.yaml"),
            ("parsing", "parsing/parsing.yaml"),
            ("profile", "profile/profile.yaml"),
            ("dictionary", "dictionary/loan_tape.yaml"),
            # Slice 3a-1: the cleared tier depends on the recognisers, so their hash is here.
            ("recognisers", "pii/recognisers.yaml"),
        )
    }
    outcome = [c["name"] for c in profile["columns"] if c["outcome"]]
    assert outcome == ["Converted Flag"]
    # 47 header columns, plus one for the fields that long records carry past the header.
    assert profile["structure"]["overflow_columns"] == [48]
    assert [c["position"] for c in profile["columns"]] == list(range(1, 49))
    assert profile["columns"][47]["header_shown"] is False
    shown = {c["position"]: c["header_shown"] for c in profile["columns"]}
    assert (shown[1], shown[36], shown[10], shown[2]) == (False, False, True, True)


def test_xlsx_columns_report_how_their_cells_were_stored(
    ci_profiles: dict[str, tuple[dict, dict]],
) -> None:
    manifest, profile = ci_profiles["messy_layout.xlsx"]
    for truth, got in zip(manifest["columns"], profile["columns"], strict=True):
        stored = got["xlsx_stored"]
        assert stored["number"] == truth["stored"]["number"], truth["position"]
        assert stored["date"] == truth["stored"]["date"], truth["position"]
        assert stored["text"] == truth["stored"]["text"], truth["position"]
    _, csv_profile = ci_profiles["defects_2k.csv"]
    assert all(c["xlsx_stored"] is None for c in csv_profile["columns"])


def test_date_columns_report_formats_two_digit_years_and_doubt(tmp_path: Path) -> None:
    # The first column proves the day-first order. The second leaves it in doubt. Each
    # header is made of dictionary words, as the header row rule asks since fix round 2.
    lines = ["disb_dt,mat_dt"]
    for n in range(120):
        sure = (
            f"{13 + n % 15:02d}/{1 + n % 12:02d}/26"
            if n % 2
            else f"{1 + n % 12:02d}-{1 + n % 12:02d}-2025"
        )
        lines.append(f"{sure},{1 + n % 11:02d}/{2 + n % 11:02d}/2026")
    profile = inspect(tmp_path, ("\n".join(lines) + "\n").encode())
    sure, doubt = column(profile, "disb_dt"), column(profile, "mat_dt")
    assert sure["inferred_type"] == doubt["inferred_type"] == "date"
    assert sure["date_formats"] == {"dmy_dash": 60, "dmy_slash_yy": 60}
    assert sure["date_evidence"] == {
        "two_digit_year": 60,
        "ambiguous": 0,
        "month_first": 0,
        "day_first_proven": True,
    }
    assert doubt["date_evidence"]["ambiguous"] == 120, "no cell proves the order, none is read"
    assert doubt["date_evidence"]["day_first_proven"] is False


def test_profile_changes_no_data_and_needs_no_lineage_event(tmp_path: Path) -> None:
    ctx = ingest_context(tmp_path, tape())
    IngestStep().run(ctx)
    before = column_fingerprints(ctx.frame)
    events = ctx.lineage.next_seq
    ProfileStep().run(ctx)
    assert column_fingerprints(ctx.frame) == before
    assert ctx.lineage.next_seq == events
    assert set(ctx.frame.dtypes) == {pl.String}, "nothing is cast in the frame"  # type: ignore[union-attr]
    assert ctx.columns["pan"].type == "id" and ctx.columns["pan"].role is None
    assert ctx.columns["pan"].role_suggestion["role"] == "pan"  # type: ignore[index]


def test_profile_needs_an_as_of_date(tmp_path: Path) -> None:
    ctx = ingest_context(tmp_path, tape(), inputs=RunInputs())
    IngestStep().run(ctx)
    with pytest.raises(EngineError) as caught:
        ProfileStep().run(ctx)
    assert caught.value.code is ErrorCode.AS_OF_DATE_INVALID
    assert not ctx.storage.exists(PROFILE_NAME)


def test_no_python_per_cell_calls_in_profile() -> None:
    assert per_cell_problems("profile") == []


@pytest.mark.slow
def test_scenario_1_100k_tape_profiles_42_columns_value_free(
    demo_dir: Path, tmp_path: Path
) -> None:
    """Spec scenario 1, engine side: 42 columns profiled, 100,000 rows, the outcome recorded."""
    inputs = RunInputs(
        as_of_date=AS_OF, outcome_column="converted_flag", outcome_meaning="converted"
    )
    profile = inspect(tmp_path, demo_dir / "nbfc_retail_100k.csv", inputs=inputs)
    assert profile["file"]["data_rows"] == 100000
    assert profile["file"]["columns"] == len(profile["columns"]) == 42
    assert all(c["tier"] == "value_free" and set(c) == VALUE_FREE_KEYS for c in profile["columns"])
    assert all(c["rows"] == 100000 for c in profile["columns"])
    assert [c["name"] for c in profile["columns"] if c["outcome"]] == ["converted_flag"]
    assert profile["run_inputs"]["outcome_meaning"] == "converted"
