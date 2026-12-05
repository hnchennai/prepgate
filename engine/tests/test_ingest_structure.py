# SPDX-License-Identifier: Apache-2.0
"""Structure analysis: header row, title rows, total rows, header safety. Value-free.

Acceptance criterion F of slice 2a-i. Expected numbers come from the generator's manifest.
"""

import json
from dataclasses import asdict
from pathlib import Path

import pytest

from helpers import AS_OF, config_with, ingest_context, lineage_events, read_manifest
from prepgate_engine.context import RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.step import IngestStep, ingest_report
from prepgate_engine.run_inputs import RunInputs
from prepgate_engine.settings import INGEST_FILE


def load(tmp_path: Path, source: Path | bytes, **kwargs: object) -> RunContext:
    return IngestStep().run(ingest_context(tmp_path, source, **kwargs))  # type: ignore[arg-type]


def report(ctx: RunContext) -> dict:
    return asdict(ingest_report(ctx))


def refused(tmp_path: Path, source: Path | bytes, **kwargs: object) -> ErrorCode:
    with pytest.raises(EngineError) as caught:
        load(tmp_path, source, **kwargs)
    return caught.value.code


def test_header_row_found_under_title_and_merged_band(ci_dir: Path, tmp_path: Path) -> None:
    source = ci_dir / "messy_layout.xlsx"
    manifest = read_manifest(source)
    ctx = load(tmp_path, source, inputs=RunInputs(as_of_date=AS_OF, sheet_name="loan_tape"))
    facts = report(ctx)
    truth, layout = manifest["file"], manifest["structure"]
    assert facts["header_row"] == truth["header_row"] == 4
    assert facts["data_start_row"] == truth["data_start_row"] == 5
    assert facts["data_rows"] == truth["data_rows"] == 301
    assert facts["columns"] == truth["columns"] == 43
    assert facts["preamble_rows"] == layout["preamble_rows"] == 3
    assert facts["merged_ranges_header"] == layout["merged_ranges_header"] == 4
    assert facts["merged_ranges_data"] == layout["merged_ranges_data"] == 0
    assert facts["other_sheets"] == layout["other_sheets"] == 1
    assert facts["empty_columns"] == layout["empty_columns"]
    assert [row["source_row"] for row in facts["total_rows"]] == [
        row["source_row"] for row in layout["total_rows"]
    ]
    assert [row["basis"] for row in facts["total_rows"]] == ["sum_row"]
    assert ctx.frame is not None
    assert ctx.frame.columns == [column["header"] for column in manifest["columns"]]
    assert ctx.frame.height == 301, "the total row stays in the dataset"


def test_blank_duplicate_and_unsafe_headers_in_the_defect_tape_are_reported(
    ci_dir: Path, tmp_path: Path
) -> None:
    source = ci_dir / "defects_2k.csv"
    manifest = read_manifest(source)
    layout = manifest["structure"]
    ctx = load(tmp_path, source)
    facts = report(ctx)
    assert facts["blank_headers"] == layout["blank_headers"] == [1]
    assert facts["duplicate_headers"] == layout["duplicate_headers"] == [10]
    assert facts["unsafe_headers"] == layout["unsafe_headers"] == [36]
    assert facts["empty_columns"] == layout["empty_columns"] == [47]
    assert facts["data_rows"] == manifest["file"]["data_rows"] == 2001
    assert facts["preamble_rows"] == 0
    ragged = facts["ragged_rows"]
    assert ragged["source_rows"] == [row["source_row"] for row in layout["ragged_rows"]]
    assert ragged["long"] == sum(r["variant"] == "long_record" for r in layout["ragged_rows"])
    assert ragged["short"] == sum(r["variant"] == "short_record" for r in layout["ragged_rows"])
    assert facts["total_rows"] == [{"source_row": 2002, "basis": "keyword"}]
    assert ctx.frame is not None
    names = ctx.frame.columns
    assert names[0] == "column_001" and names[35] == "column_036"
    assert names[9] == names[8].strip().upper() + "__2" or names[9].endswith("__2")
    assert len(set(names)) == len(names)


def test_unsafe_or_missing_header_gets_position_name_and_text_is_not_kept(
    ci_dir: Path, tmp_path: Path
) -> None:
    """A header that looks like data is never echoed: not in names, the report or lineage."""
    source = ci_dir / "defects_2k.csv"
    unsafe_text = read_manifest(source)["columns"][35]["header"]
    assert len(unsafe_text) >= 8, "the fixture's unsafe header is a date-like text"
    ctx = load(tmp_path, source)
    assert ctx.frame is not None
    written = (
        json.dumps(report(ctx)) + ctx.lineage.path.read_text() + json.dumps(ctx.columns_json())
    )
    assert unsafe_text not in written
    assert unsafe_text not in ctx.frame.columns
    loaded = [e for e in lineage_events(ctx) if e["operation"] == "column_loaded"]
    reasons = {e["parameters"]["position"]: e["parameters"].get("renamed_because") for e in loaded}
    assert (reasons[1], reasons[10], reasons[36]) == ("blank", "duplicate", "unsafe")


def test_each_kind_of_unsafe_header_is_replaced(tmp_path: Path) -> None:
    headers = [
        "loan_id",
        "9000000001",  # a long run of digits
        "someone@example.invalid",
        "ZZZPZ9999Z",  # the PAN shape
        "250000",
        "27-11-2026",
        "x" * 65,
        "Loan Amount (Rs)",
    ]
    data = (",".join(headers) + "\n" + ",".join(["v"] * len(headers)) + "\n").encode()
    # Six of the eight cells are data-like on purpose, so the header row rules are
    # loosened here: the label share, and the share of cells made of dictionary words,
    # for any file and for a file with few rows.
    config = config_with(
        tmp_path,
        {
            INGEST_FILE: [
                ("label_share_min: 0.8", "label_share_min: 0.2"),
                ("header_word_share_min: 0.35", "header_word_share_min: 0.20"),
                (
                    "small_file_header_word_share_min: 0.60",
                    "small_file_header_word_share_min: 0.20",
                ),
            ]
        },
    )
    ctx = load(tmp_path / "run", data, config_dir=config)
    assert ctx.frame is not None
    assert ctx.frame.columns == [
        "loan_id",
        "column_002",
        "column_003",
        "column_004",
        "column_005",
        "column_006",
        "column_007",
        "Loan Amount (Rs)",
    ]
    assert report(ctx)["unsafe_headers"] == [2, 3, 4, 5, 6, 7]


def test_a_header_typed_on_two_lines_is_read_as_one_name_and_control_characters_are_unsafe(
    tmp_path: Path,
) -> None:
    data = 'loan_id,"Sanction\nAmount",  Disb   Date ,bad\x9cname,note\nL-1,100,x,y,z\n'.encode()
    ctx = load(tmp_path, data)
    assert ctx.frame is not None
    assert ctx.frame.columns == ["loan_id", "Sanction Amount", "Disb Date", "column_004", "note"]
    assert report(ctx)["unsafe_headers"] == [4]
    assert [e["column"] for e in lineage_events(ctx) if e["operation"] == "column_loaded"] == (
        ctx.frame.columns
    )


def test_headerless_file_is_refused(tmp_path: Path) -> None:
    """The first full row holds an id, a number, a date and an email. That is data."""
    data = (
        b"L-0001,250000,27-11-2026,a.b@example.invalid,9000000001\n"
        b"L-0002,125000,28-11-2026,c.d@example.invalid,9000000002\n"
    )
    assert refused(tmp_path, data) is ErrorCode.HEADER_NOT_FOUND


def test_file_with_no_data_rows_or_no_content_is_refused(tmp_path: Path) -> None:
    assert refused(tmp_path / "a", b"loan_id,amount\n") is ErrorCode.NO_DATA_ROWS
    assert refused(tmp_path / "b", b"\n\n\n") is ErrorCode.HEADER_NOT_FOUND
    assert refused(tmp_path / "c", b"") is ErrorCode.FILE_EMPTY


def test_a_label_like_first_data_row_is_not_taken_as_the_header(tmp_path: Path) -> None:
    """All-text rows look like labels. The first full label row is the header, not the second."""
    data = b"name,city,state\nAsha Rao,Pune,MH\nRavi Iyer,Chennai,TN\nMeena Das,Kochi,KL\n"
    ctx = load(tmp_path, data)
    assert ctx.frame is not None
    assert ctx.frame.columns == ["name", "city", "state"]
    assert (report(ctx)["header_row"], report(ctx)["band_rows"], ctx.frame.height) == (1, 0, 3)


def test_a_full_band_row_above_the_real_header_is_left_out_as_layout(tmp_path: Path) -> None:
    data = (
        b"Loan,Loan,Customer,Customer\n"
        b"loan_id,amount,dob,mobile\n"
        b"L-1,250000,27-11-1990,9000000001\n"
        b"L-2,125000,28-11-1991,9000000002\n"
        b"L-3,90000,29-11-1992,9000000003\n"
    )
    ctx = load(tmp_path, data)
    assert ctx.frame is not None
    assert ctx.frame.columns == ["loan_id", "amount", "dob", "mobile"]
    facts = report(ctx)
    assert (facts["header_row"], facts["band_rows"], facts["preamble_rows"]) == (2, 1, 1)
    assert ctx.frame.height == 3


def test_title_rows_are_left_out_with_a_lineage_count_or_refused_by_policy(tmp_path: Path) -> None:
    data = b"Loan book of the month\n\nloan_id,amount,note\nL-1,100,a\nL-2,200,b\n"
    ctx = load(tmp_path / "leave", data)
    assert ctx.frame is not None
    assert ctx.frame.rows() == [("L-1", "100", "a"), ("L-2", "200", "b")]
    assert (report(ctx)["header_row"], report(ctx)["preamble_rows"]) == (3, 2)
    left_out = [e for e in lineage_events(ctx) if e["operation"] == "preamble_rows_left_out"]
    assert len(left_out) == 1
    assert left_out[0]["column"] is None and left_out[0]["rows_affected"] == 2
    assert left_out[0]["parameters"] == {"policy": "leave_out", "rows": 2}

    refuse = config_with(
        tmp_path, {INGEST_FILE: [("preamble_policy: leave_out", "preamble_policy: refuse")]}
    )
    with pytest.raises(EngineError) as caught:
        load(tmp_path / "refuse", data, config_dir=refuse)
    assert caught.value.code is ErrorCode.PREAMBLE_REFUSED and caught.value.params == {"rows": 2}


def test_header_row_can_be_named_by_the_caller(tmp_path: Path) -> None:
    data = b"x,y,z\nloan_id,amount,note\nL-1,100,a\n"
    ctx = load(tmp_path, data, inputs=RunInputs(as_of_date=AS_OF, header_row=2))
    assert ctx.frame is not None
    assert ctx.frame.columns == ["loan_id", "amount", "note"]
    assert report(ctx)["preamble_rows"] == 1
    with pytest.raises(EngineError) as caught:
        load(tmp_path / "b", data, inputs=RunInputs(as_of_date=AS_OF, header_row=9))
    assert caught.value.code is ErrorCode.HEADER_NOT_FOUND


def test_total_row_by_keyword_and_by_sum_stay_in_the_data_and_are_flagged(tmp_path: Path) -> None:
    rows = "".join(
        f"L-{n},{n * 1000},1,00,000\n".replace("1,00,000", '"1,00,000"') for n in range(1, 21)
    )
    keyword = ("loan_id,amount,limit\n" + rows + "Grand Total,210000,\n").encode()
    by_sum = ("loan_id,amount,limit\n" + rows + ",210000,\n").encode()
    plain = ("loan_id,amount,limit\n" + rows).encode()
    assert report(load(tmp_path / "a", keyword))["total_rows"] == [
        {"source_row": 22, "basis": "keyword"}
    ]
    flagged = load(tmp_path / "b", by_sum)
    assert report(flagged)["total_rows"] == [{"source_row": 22, "basis": "sum_row"}]
    assert flagged.frame is not None and flagged.frame.height == 21
    assert report(load(tmp_path / "c", plain))["total_rows"] == []
