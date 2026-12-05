# SPDX-License-Identifier: Apache-2.0
"""CSV ingest. Spec AC 1 (engine side) and scenario 3. Every cell is read as text.

Small inline tapes are made up here. The larger ones come from the synthetic generator.
"""

import hashlib
from dataclasses import asdict
from pathlib import Path

import polars as pl
import pytest

from helpers import config_with, ingest_context
from prepgate_engine.context import RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest import csv_reader
from prepgate_engine.ingest.step import IngestStep, ingest_report
from prepgate_engine.settings import INGEST_FILE

MARKER = "MARKER-CELL-IN-A-POLARS-MESSAGE"


def load(tmp_path: Path, source: Path | bytes, **kwargs: object) -> RunContext:
    return IngestStep().run(ingest_context(tmp_path, source, **kwargs))  # type: ignore[arg-type]


def report(ctx: RunContext) -> dict:
    return asdict(ingest_report(ctx))


def cell_hashes(frame: pl.DataFrame) -> list[list[str | None]]:
    """Cells as hashes, so a failed comparison prints no cell text."""
    return [
        [None if cell is None else hashlib.sha256(cell.encode()).hexdigest()[:12] for cell in row]
        for row in frame.rows()
    ]


def refused(tmp_path: Path, source: bytes, **kwargs: object) -> ErrorCode:
    with pytest.raises(EngineError) as caught:
        load(tmp_path, source, **kwargs)
    return caught.value.code


def test_csv_utf8_reads_all_columns_as_text(tmp_path: Path) -> None:
    ctx = load(tmp_path, b"loan_id,amount,flag\nL-1,100,Y\nL-2,250.50,N\n")
    assert ctx.frame is not None
    assert ctx.frame.columns == ["loan_id", "amount", "flag"]
    assert set(ctx.frame.dtypes) == {pl.String}
    assert ctx.frame.rows() == [("L-1", "100", "Y"), ("L-2", "250.50", "N")]
    facts = report(ctx)
    assert (facts["format"], facts["encoding"], facts["delimiter"]) == ("csv", "utf-8", "comma")
    assert (facts["header_row"], facts["data_start_row"], facts["data_rows"]) == (1, 2, 2)


def test_csv_utf8_bom_is_stripped_from_first_header(tmp_path: Path) -> None:
    ctx = load(tmp_path, b"\xef\xbb\xbfloan_id,amount\nL-1,100\n")
    assert ctx.frame is not None
    assert ctx.frame.columns == ["loan_id", "amount"]
    assert (report(ctx)["bom"], report(ctx)["encoding_basis"]) == (True, "bom")


def test_same_tape_in_four_encodings_and_delimiters_loads_to_the_same_frame(
    ci_dir: Path, tmp_path: Path
) -> None:
    """AC 1: UTF-8, UTF-8 with BOM, Windows-1252 and semicolon-delimited."""
    frames = {}
    for variant in ("utf8", "utf8_bom", "cp1252", "semicolon"):
        ctx = load(tmp_path / variant, ci_dir / f"clean_small_{variant}.csv")
        assert ctx.frame is not None
        frames[variant] = ctx.frame
        facts = report(ctx)
        assert facts["encoding"] == ("windows-1252" if variant == "cp1252" else "utf-8")
        assert facts["bom"] is (variant == "utf8_bom")
        assert facts["delimiter"] == ("semicolon" if variant == "semicolon" else "comma")
    base = frames["utf8"]
    assert base.height == 400 and base.width > 30
    for variant, frame in frames.items():
        assert frame.columns == base.columns, variant
        assert cell_hashes(frame) == cell_hashes(base), variant


def test_csv_windows_1252_round_trips_non_ascii_cells(tmp_path: Path) -> None:
    curly = chr(0x2019)  # a curly quote, which Windows-1252 holds and Latin-1 does not
    # Both headers are dictionary words: a file this small needs a word share of 0.60.
    text = f"name,branch\ncaf{chr(0xE9)} {curly}q{curly},Pune\n"
    as_utf8 = load(tmp_path / "a", text.encode("utf-8"))
    as_1252 = load(tmp_path / "b", text.encode("cp1252"))
    assert as_utf8.frame is not None and as_1252.frame is not None
    assert cell_hashes(as_1252.frame) == cell_hashes(as_utf8.frame)
    assert report(as_1252)["encoding_basis"] == "fallback"


def test_csv_semicolon_tab_and_pipe_delimiters_are_detected(tmp_path: Path) -> None:
    for name, char in (("semicolon", ";"), ("tab", "\t"), ("pipe", "|"), ("comma", ",")):
        text = f'loan_id{char}amount{char}note\nL-1{char}"1,00,000"{char}a b\nL-2{char}5{char}c\n'
        ctx = load(tmp_path / name, text.encode())
        assert ctx.frame is not None
        assert report(ctx)["delimiter"] == name
        assert ctx.frame.width == 3, name


def test_one_column_file_is_read_as_comma_and_an_override_is_honoured(tmp_path: Path) -> None:
    ctx = load(tmp_path / "a", b"loan_id\nL-1\nL-2\n")
    assert ctx.frame is not None and ctx.frame.columns == ["loan_id"]
    from helpers import AS_OF
    from prepgate_engine.run_inputs import RunInputs

    forced = load(
        tmp_path / "b",
        b"loan_id;note\nL-1;a,b\n",
        inputs=RunInputs(as_of_date=AS_OF, delimiter="semicolon"),
    )
    assert forced.frame is not None and forced.frame.columns == ["loan_id", "note"]


def test_csv_ragged_rows_are_kept_and_counted_not_truncated(tmp_path: Path) -> None:
    ctx = load(tmp_path, b"loan_id,amount,c\n1,2,3\n4,5\n6,7,8,9\n10,11,12\n")
    assert ctx.frame is not None
    assert ctx.frame.height == 4
    assert ctx.frame.columns == ["loan_id", "amount", "c", "column_004"]
    assert ctx.frame.rows()[1] == ("4", "5", None, None)
    assert ctx.frame.rows()[2] == ("6", "7", "8", "9")
    ragged = report(ctx)["ragged_rows"]
    assert (ragged["count"], ragged["short"], ragged["long"]) == (2, 1, 1)
    assert ragged["source_rows"] == [3, 4]
    assert report(ctx)["overflow_columns"] == [4]
    assert report(ctx)["blank_headers"] == []


def test_csv_blank_lines_and_quoted_newlines_keep_row_count_equal_to_prescan(
    tmp_path: Path,
) -> None:
    data = b'loan_id,amount\r\n1,"two\r\nlines"\r\n\r\n3,"x, ""y"""\r\n'
    ctx = load(tmp_path, data)
    assert ctx.frame is not None
    assert ctx.frame.rows() == [("1", "two\r\nlines"), (None, None), ("3", 'x, "y"')]
    assert report(ctx)["blank_rows"] == 1
    assert report(ctx)["line_ending"] == "\r\n"
    assert report(ctx)["ragged_rows"]["count"] == 0


def test_leading_zeros_and_scientific_text_survive_ingest_unchanged(tmp_path: Path) -> None:
    data = b"account,uid,pad\n000123456789,4.12346E+11, x \n0012,1E5,\n"
    ctx = load(tmp_path, data)
    assert ctx.frame is not None
    assert ctx.frame.rows() == [("000123456789", "4.12346E+11", " x "), ("0012", "1E5", None)]


def test_csv_row_cap_is_refused_in_prescan_before_polars_parses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parser spy: Polars must not be called once the pre-scan has seen too many records."""
    config = config_with(
        tmp_path,
        {
            INGEST_FILE: [
                ("max_rows: 500000", "max_rows: 10"),
                ("header_scan_rows: 30", "header_scan_rows: 3"),
            ]
        },
    )

    def spy(*args: object, **kwargs: object) -> None:
        raise AssertionError("Polars parsed a file that is over the row cap")

    monkeypatch.setattr(csv_reader.pl, "read_csv", spy)
    data = b"loan_id,amount\n" + b"".join(b"L-%d,%d\n" % (n, n) for n in range(50))
    with pytest.raises(EngineError) as caught:
        load(tmp_path / "run", data, config_dir=config)
    assert caught.value.code is ErrorCode.ROW_CAP_EXCEEDED
    assert caught.value.params == {"limit": 10}


def test_row_cap_counts_data_rows_exactly(tmp_path: Path) -> None:
    config = config_with(tmp_path, {INGEST_FILE: [("max_rows: 500000", "max_rows: 10")]})
    ten = b"loan_id,amount\n" + b"".join(b"L-%d,%d\n" % (n, n) for n in range(10))
    assert load(tmp_path / "ok", ten, config_dir=config).frame is not None
    assert (
        refused(tmp_path / "over", ten + b"L-x,1\n", config_dir=config)
        is ErrorCode.ROW_CAP_EXCEEDED
    )


def test_too_many_columns_is_refused(tmp_path: Path) -> None:
    config = config_with(tmp_path, {INGEST_FILE: [("max_columns: 1000", "max_columns: 3")]})
    assert refused(tmp_path / "run", b"a,b,c,d\n1,2,3,4\n", config_dir=config) is (
        ErrorCode.TOO_MANY_COLUMNS
    )


def test_polars_exception_is_mapped_to_engine_error_without_its_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*args: object, **kwargs: object) -> None:
        raise pl.exceptions.ComputeError(f"could not parse `{MARKER}`")

    monkeypatch.setattr(csv_reader.pl, "read_csv", explode)
    with pytest.raises(EngineError) as caught:
        load(tmp_path, b"loan_id,amount\nL-1,100\n")
    error = caught.value
    assert error.code is ErrorCode.CSV_UNREADABLE
    assert MARKER not in str(error) and MARKER not in repr(error.args)
    assert error.__cause__ is None and error.__context__ is None


def test_parsers_that_disagree_on_the_row_count_refuse_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = pl.read_csv

    def one_row_short(*args: object, **kwargs: object) -> pl.DataFrame:
        return real(*args, **kwargs).head(1)  # type: ignore[arg-type]

    monkeypatch.setattr(csv_reader.pl, "read_csv", one_row_short)
    assert refused(tmp_path, b"loan_id,amount\nL-1,100\nL-2,5\n") is ErrorCode.CSV_UNREADABLE
