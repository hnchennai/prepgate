# SPDX-License-Identifier: Apache-2.0
"""Criteria D and E. The demo files hold the facts the spec scenarios state."""

import hashlib
from pathlib import Path

import pytest

import oracle
from conftest import SEED, TIMES
from prepgate_synth.fixtures import build_fixture
from test_pii_truth import check_columns, check_spans
from test_truth import compare, read, realism

pytestmark = pytest.mark.slow
SPEC_PAN = "ABCPK1234L"  # stated by spec section 10, scenario 2


def test_nbfc_tape_shape_size_and_build_time(demo_dir: Path, ci_dir: Path) -> None:
    path = demo_dir / "nbfc_retail_100k.csv"
    sheet, m, _ = read(path)
    f = m["file"]
    assert len(sheet.rows) == 100_001 and f["data_rows"] == 100_000
    assert len(sheet.rows[0]) == 42 and f["columns"] == 42 and all(len(r) == 42 for r in sheet.rows)
    assert (
        sum(1 for c in m["columns"] if c["truth"]["kind"] == "pii")
        == 9
        == m["totals"]["pii_columns"]
    )
    assert {c["truth"]["class"] for c in m["columns"] if c["truth"]["kind"] == "pii"} == {
        "pan", "aadhaar", "mobile", "email", "bank_account", "ifsc", "name", "address",
    }  # fmt: skip
    assert f["outcome"] == {"column": "converted_flag", "position": 42, "meaning": "converted"}
    assert sheet.rows[0][41] == "converted_flag"
    assert {x for x in oracle.Table(sheet, m).column(42) if x} == {"Y", "N"}
    assert path.stat().st_size < 45 * 1024 * 1024
    assert TIMES["nbfc_retail_100k"] < 60, TIMES
    assert TIMES["ci"] < 10, TIMES


def test_scenario_2_one_pan_three_rows_one_customer(demo_dir: Path) -> None:
    sheet, m, _ = read(demo_dir / "nbfc_retail_100k.csv")
    t = oracle.Table(sheet, m)
    pan, customer = t.by_role("pan"), t.by_role("customer_id")
    cells = t.column(pan)
    assert cells[17 - 1] == SPEC_PAN and cells[9204 - 1] == SPEC_PAN
    assert cells[30551 - 1] == SPEC_PAN.lower() + " "
    holders = [i + 1 for i, x in enumerate(cells) if x.strip().upper() == SPEC_PAN]
    assert holders == [17, 9204, 30551]
    ids = t.column(customer)
    same = {ids[n - 1] for n in holders}
    assert len(same) == 1 and "" not in same
    assert [i + 1 for i, x in enumerate(ids) if x in same] == holders
    (scenario,) = [s for s in m["scenarios"] if s["id"] == "spec-10-scenario-2"]
    assert scenario["position"] == pan and scenario["customer_id_position"] == customer
    assert [(c["data_row"], c["source_row"]) for c in scenario["cells"]] == [
        (17, 18), (9204, 9205), (30551, 30552),
    ]  # fmt: skip
    assert SPEC_PAN not in (demo_dir / "nbfc_retail_100k.manifest.json").read_text("utf-8")


def test_scenario_4_exactly_312_remark_cells_hold_a_mobile(demo_dir: Path) -> None:
    sheet, m, _ = read(demo_dir / "nbfc_retail_100k.csv")
    t = oracle.Table(sheet, m)
    assert sheet.rows[0][t.by_role("collector_remarks") - 1] == "collector_remarks"
    cells = t.column(t.by_role("collector_remarks"))
    assert sum(1 for x in cells if oracle.TEXT_MOBILE_RE.search(x)) == 312
    (column,) = [c for c in m["columns"] if c["role"] == "collector_remarks"]
    assert column["truth"] == {"kind": "free_text"}
    assert column["embedded"]["by_class"]["mobile"]["cells"] == 312
    (scenario,) = [s for s in m["scenarios"] if s["id"] == "spec-10-scenario-4"]
    assert scenario["cells_with_mobile"] == 312


def test_scenario_6_staff_name_column(demo_dir: Path) -> None:
    m = oracle.load_manifest(demo_dir / "nbfc_retail_100k.csv")
    (column,) = [c for c in m["columns"] if c["header"] == "branch_manager_name"]
    assert column["truth"] == {"kind": "pii", "class": "name"}


def test_scenario_3_exactly_1800_aadhaar_cells_stored_as_numbers(demo_dir: Path) -> None:
    path = demo_dir / "psb_mis_extract.xlsx"
    sheets = oracle.read_xlsx(path)
    m = oracle.load_manifest(path)
    assert list(sheets) == m["file"]["sheets"] and len(sheets) == 1
    t = oracle.Table(sheets[m["file"]["sheet"]], m)
    assert len(t.rows) == 20_000 == m["file"]["data_rows"]
    (column,) = [c for c in m["columns"] if c["truth"].get("class") == "aadhaar"]
    p = column["position"]
    kinds = [row[p - 1] for row in t.kinds]
    numbers = [x for x, k in zip(t.column(p), kinds, strict=True) if k == "n"]
    assert len(numbers) == 1800 and set(kinds) <= {"n", "t", ""}
    assert all(len(x) == 12 and oracle.verhoeff_valid(x) for x in numbers)
    assert oracle.re.fullmatch(r"\d\.\d{5}E\+11", f"{int(numbers[0]):.5E}")
    assert column["damaged"] == {"numeric_stored": 1800}
    assert column["stored"]["number"] == 1800
    (finding,) = [
        e for e in m["expected_findings"] if e["check_id"] == "EXD-001" and e["position"] == p
    ]
    assert finding["count"] == 1800


def test_text_form_of_scientific_damage_is_in_the_csv_tape(demo_dir: Path) -> None:
    sheet, m, _ = read(demo_dir / "nbfc_retail_100k.csv")
    t = oracle.Table(sheet, m)
    (column,) = [c for c in m["columns"] if c["truth"].get("class") == "aadhaar"]
    cells = t.column(column["position"])
    assert (
        sum(1 for x in cells if oracle.SCI_RE.fullmatch(x)) == column["damaged"]["sci_notation"] > 0
    )


@pytest.mark.parametrize("name", ["nbfc_retail_100k.csv", "psb_mis_extract.xlsx"])
def test_demo_truth_and_cleanliness(demo_dir: Path, name: str) -> None:
    compare(demo_dir / name)
    assert realism(demo_dir / name) > 30_000
    check_columns(demo_dir / name)
    check_spans(demo_dir / name)


def test_demo_csv_rebuilds_to_the_same_bytes(demo_dir: Path, tmp_path: Path) -> None:
    build_fixture("nbfc_retail_100k", tmp_path, SEED)
    for path in sorted(tmp_path.iterdir()):
        first = hashlib.sha256((demo_dir / path.name).read_bytes()).hexdigest()
        assert first == hashlib.sha256(path.read_bytes()).hexdigest(), path.name
    assert len(list(tmp_path.iterdir())) == 4
