# SPDX-License-Identifier: Apache-2.0
"""The ingest step as a whole: caps, refusals, lineage, the outcome column, memory.

Spec AC 1, 2, 3 and 11, scenario 9.
"""

import hashlib
from pathlib import Path
from typing import BinaryIO

import pytest

from helpers import AS_OF, config_with, ingest_context, lineage_events
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import FILE_REFUSALS, MESSAGES, EngineError, ErrorCode
from prepgate_engine.ingest.step import (
    CELL_KIND,
    COLUMN_LOADED,
    FILE_LOADED,
    INGEST_REPORT,
    PREAMBLE_LEFT_OUT,
    CellKinds,
    IngestStep,
    ingest_report,
)
from prepgate_engine.lineage import verify_chain
from prepgate_engine.pipeline import Pipeline
from prepgate_engine.run_inputs import RunInputs
from prepgate_engine.settings import INGEST_FILE
from prepgate_engine.storage import LocalFolderStorage

TAPE = b"loan_id,amount,converted_flag\nL-1,100,Y\nL-2,250,N\nL-3,75,Y\n"
REFUSALS = [
    ErrorCode.FILE_TOO_LARGE,
    ErrorCode.FILE_EMPTY,
    ErrorCode.ROW_CAP_EXCEEDED,
    ErrorCode.TOO_MANY_COLUMNS,
    ErrorCode.TOO_MANY_CELLS,
    ErrorCode.UNSUPPORTED_FILE_TYPE,
    ErrorCode.WORKBOOK_ENCRYPTED,
    ErrorCode.WORKBOOK_UNPACKED_TOO_LARGE,
    ErrorCode.WORKBOOK_PART_TOO_LARGE,
    ErrorCode.WORKBOOK_TEXT_TOO_LARGE,
    ErrorCode.WORKBOOK_TOO_MANY_PARTS,
    ErrorCode.WORKBOOK_UNREADABLE,
    ErrorCode.ENCODING_UNSUPPORTED,
    ErrorCode.CSV_UNREADABLE,
    ErrorCode.SHEET_CHOICE_REQUIRED,
    ErrorCode.SHEET_NOT_FOUND,
    ErrorCode.HEADER_NOT_FOUND,
    ErrorCode.PREAMBLE_REFUSED,
    ErrorCode.NO_DATA_ROWS,
    ErrorCode.OUTCOME_COLUMN_NOT_FOUND,
    ErrorCode.REVIEWED_COLUMN_NOT_FOUND,
]


class SpyStorage(LocalFolderStorage):
    """Counts every byte handed out, so a test can prove nothing was read."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.bytes_read = 0

    def read_bytes(self, key: str) -> bytes:
        data = super().read_bytes(key)
        self.bytes_read += len(data)
        return data

    def open_read(self, key: str) -> BinaryIO:
        spy = self
        handle = super().open_read(key)

        class Counted:
            def read(self, size: int = -1) -> bytes:
                data = handle.read(size)
                spy.bytes_read += len(data)
                return data

            def __enter__(self) -> "Counted":
                return self

            def __exit__(self, *args: object) -> None:
                handle.close()

            def close(self) -> None:
                handle.close()

        return Counted()  # type: ignore[return-value]

    def sha256(self, key: str) -> str:
        raise AssertionError("the digest is computed during the bounded read, not by the adapter")


def small_cap(tmp_path: Path) -> Path:
    return config_with(tmp_path, {INGEST_FILE: [("max_bytes: 52428800", "max_bytes: 1048576")]})


def with_spy(ctx: RunContext) -> SpyStorage:
    assert ctx.raw is not None
    spy = SpyStorage(ctx.raw.storage.root)  # type: ignore[attr-defined]
    ctx.raw = type(ctx.raw)(spy, ctx.raw.key)
    return spy


def test_file_over_size_cap_is_refused_before_any_read(tmp_path: Path) -> None:
    """Spec AC 1 and scenario 9. 3 MB against a 1 MB cap: not one byte is read."""
    ctx = ingest_context(tmp_path / "run", b"x" * (3 * 1024 * 1024), config_dir=small_cap(tmp_path))
    spy = with_spy(ctx)
    with pytest.raises(EngineError) as caught:
        IngestStep().run(ctx)
    assert caught.value.code is ErrorCode.FILE_TOO_LARGE
    assert caught.value.params == {"size_mb": 3, "limit_mb": 1}
    assert caught.value.message == "This file is 3 MB. The limit is 1 MB. Nothing was stored."
    assert spy.bytes_read == 0
    assert ctx.frame is None


def test_size_cap_holds_even_when_the_adapter_reports_a_smaller_size(tmp_path: Path) -> None:
    ctx = ingest_context(tmp_path / "run", b"x" * (2 * 1024 * 1024), config_dir=small_cap(tmp_path))
    spy = with_spy(ctx)
    spy.size = lambda key: 10  # type: ignore[method-assign]
    with pytest.raises(EngineError) as caught:
        IngestStep().run(ctx)
    assert caught.value.code is ErrorCode.FILE_TOO_LARGE
    assert spy.bytes_read == 1024 * 1024 + 1, "the read is bounded at the cap plus one byte"


def test_file_at_the_cap_is_read_and_its_digest_is_recorded(tmp_path: Path) -> None:
    ctx = ingest_context(tmp_path, TAPE)
    spy = with_spy(ctx)
    IngestStep().run(ctx)
    assert spy.bytes_read >= len(TAPE)
    facts = ingest_report(ctx)
    assert facts.raw_sha256 == hashlib.sha256(TAPE).hexdigest()
    assert facts.raw_bytes == len(TAPE)


def test_refusal_message_is_fixed_template_and_says_nothing_was_stored() -> None:
    for code in REFUSALS:
        assert MESSAGES[code].endswith("Nothing was stored."), code
        assert "\n" not in MESSAGES[code]
    # Fix round 1, S1: these are the codes after which the CLI leaves the folder empty.
    assert set(REFUSALS) == FILE_REFUSALS


def test_ingest_emits_lineage_naming_every_column_and_runner_fingerprint_passes(
    tmp_path: Path,
) -> None:
    ctx = ingest_context(tmp_path, TAPE)
    Pipeline([IngestStep()]).run(ctx)
    events = lineage_events(ctx)
    assert [(e["step"], e["operation"]) for e in events] == [
        ("runner", "phase_started"),
        ("ingest", FILE_LOADED),
        ("ingest", PREAMBLE_LEFT_OUT),
        ("ingest", COLUMN_LOADED),
        ("ingest", COLUMN_LOADED),
        ("ingest", COLUMN_LOADED),
        ("runner", "phase_completed"),
    ]
    loaded = events[1]
    assert loaded["column"] is None
    assert loaded["parameters"] == {
        "column_count": 3,
        "data_rows": 3,
        "data_start_row": 2,
        "delimiter": "comma",
        "encoding": "utf-8",
        "format": "csv",
        "header_row": 1,
        "sha256": hashlib.sha256(TAPE).hexdigest(),
        "sheet_index": None,
        "size_bytes": len(TAPE),
    }
    assert events[2]["parameters"] == {"policy": "leave_out", "rows": 0}
    columns = events[3:6]
    assert [e["column"] for e in columns] == ["loan_id", "amount", "converted_flag"]
    assert [e["parameters"] for e in columns] == [{"position": n} for n in (1, 2, 3)]
    assert all(e["rows_affected"] == 3 for e in columns)
    assert verify_chain(ctx.lineage.path).ok


def test_a_frame_loaded_without_its_column_events_fails_the_runner(tmp_path: Path) -> None:
    """Control for the test above: the guard really is watching the ingest step."""

    class Silent(IngestStep):
        def _emit_columns(self, *args: object, **kwargs: object) -> None:
            return None

    ctx = ingest_context(tmp_path, TAPE)
    with pytest.raises(EngineError) as caught:
        Pipeline([Silent()]).run(ctx)
    assert caught.value.code is ErrorCode.LINEAGE_VIOLATION


def test_columns_start_with_position_and_nothing_cleared(tmp_path: Path) -> None:
    ctx = IngestStep().run(ingest_context(tmp_path, TAPE))
    assert list(ctx.columns) == ["loan_id", "amount", "converted_flag"]
    assert [meta.position for meta in ctx.columns.values()] == [1, 2, 3]
    assert not any(meta.pii_cleared for meta in ctx.columns.values())
    assert all(meta.role is None for meta in ctx.columns.values())


def test_outcome_column_and_meaning_are_recorded_and_unknown_column_is_refused(
    tmp_path: Path,
) -> None:
    named = RunInputs(
        as_of_date=AS_OF, outcome_column="converted_flag", outcome_meaning="converted"
    )
    ctx = IngestStep().run(ingest_context(tmp_path / "a", TAPE, inputs=named))
    assert [name for name, meta in ctx.columns.items() if meta.outcome] == ["converted_flag"]
    assert ctx.run_inputs.outcome_meaning == "converted"

    missing = RunInputs(as_of_date=AS_OF, outcome_column="no_such_column", outcome_meaning="other")
    with pytest.raises(EngineError) as caught:
        IngestStep().run(ingest_context(tmp_path / "b", TAPE, inputs=missing))
    assert caught.value.code is ErrorCode.OUTCOME_COLUMN_NOT_FOUND

    unnamed = IngestStep().run(ingest_context(tmp_path / "c", TAPE))
    assert not any(meta.outcome for meta in unnamed.columns.values()), "never picked by the engine"


def test_scratch_is_never_printed_and_is_emptied_when_the_phase_ends(tmp_path: Path) -> None:
    ctx = IngestStep().run(ingest_context(tmp_path / "a", TAPE))
    assert INGEST_REPORT in ctx.scratch
    assert "L-1" not in repr(ctx) and "scratch" not in repr(ctx)
    piped = ingest_context(tmp_path / "b", TAPE)
    Pipeline([IngestStep()]).run(piped)
    assert piped.scratch == {}

    class Explodes:
        name = "profile"
        phase = Phase.INSPECT

        def run(self, ctx: RunContext) -> RunContext:
            raise ValueError("boom")

    failed = ingest_context(tmp_path / "c", TAPE)
    with pytest.raises(EngineError):
        Pipeline([IngestStep(), Explodes()]).run(failed)
    assert failed.scratch == {}


def test_apply_reads_the_raw_file_again_and_gets_the_same_frame(tmp_path: Path) -> None:
    """No working copy of raw values is kept between phases. Apply ingests again."""
    inspect = IngestStep().run(ingest_context(tmp_path / "a", TAPE))
    apply_ctx = ingest_context(tmp_path / "b", TAPE, phase=Phase.APPLY)
    spy = with_spy(apply_ctx)
    Pipeline([IngestStep(), IngestStep(Phase.APPLY)]).run(apply_ctx)
    assert spy.bytes_read >= len(TAPE)
    assert inspect.frame is not None and apply_ctx.frame is not None
    assert apply_ctx.frame.equals(inspect.frame)
    operations = [e["operation"] for e in lineage_events(apply_ctx)]
    assert operations.count(COLUMN_LOADED) == 3 and operations.count(FILE_LOADED) == 1


def test_xlsx_cell_kinds_live_in_scratch_only(tmp_path: Path) -> None:
    import io

    import xlsxwriter

    buffer = io.BytesIO()
    book = xlsxwriter.Workbook(buffer, {"in_memory": True})
    sheet = book.add_worksheet("loans")
    sheet.write_string(0, 0, "loan_id")
    sheet.write_string(0, 1, "amount")
    sheet.write_string(1, 0, "L-1")
    sheet.write_number(1, 1, 100)
    book.close()
    ctx = IngestStep().run(ingest_context(tmp_path, buffer.getvalue(), name="book.xlsx"))
    kinds = ctx.scratch[CELL_KIND]
    assert isinstance(kinds, CellKinds) and kinds.frame.row(0) == (1, 2)
    csv_ctx = IngestStep().run(ingest_context(tmp_path / "csv", TAPE))
    assert CELL_KIND not in csv_ctx.scratch


def test_ingest_report_and_cell_kinds_are_typed_and_read_through_one_accessor_each(
    tmp_path: Path,
) -> None:
    """Fix round 1, S5. The check engine and the PII steps read these next."""
    import dataclasses
    import io

    import xlsxwriter

    from prepgate_engine.ingest.report import (
        CellKinds,
        IngestReport,
        RaggedRows,
        cell_kinds,
        ingest_report,
    )

    ctx = IngestStep().run(ingest_context(tmp_path / "csv", TAPE))
    report = ingest_report(ctx)
    assert isinstance(report, IngestReport) and isinstance(report.ragged_rows, RaggedRows)
    assert (report.format, report.header_row, report.data_rows, report.columns) == ("csv", 1, 3, 3)
    assert report.raw_bytes == len(TAPE) and report.unsafe_headers == []
    with pytest.raises(dataclasses.FrozenInstanceError):
        report.data_rows = 0  # type: ignore[misc]
    assert cell_kinds(ctx) is None, "a CSV cell has no stored kind"

    buffer = io.BytesIO()
    book = xlsxwriter.Workbook(buffer, {"in_memory": True})
    sheet = book.add_worksheet("loans")
    sheet.write_string(0, 0, "loan_id")
    sheet.write_string(0, 1, "amount")
    sheet.write_string(1, 0, "MARKER-L-1")
    sheet.write_number(1, 1, 100)
    book.close()
    xlsx = IngestStep().run(ingest_context(tmp_path / "xlsx", buffer.getvalue(), name="b.xlsx"))
    kinds = cell_kinds(xlsx)
    assert isinstance(kinds, CellKinds)
    assert kinds.frame.columns == ["loan_id", "amount"] and kinds.frame.row(0) == (1, 2)
    assert "MARKER" not in repr(ingest_report(xlsx)) + repr(kinds), "no cell in either repr"

    # Memory only: both are gone when the phase ends, and asking then is an engine error.
    piped = ingest_context(tmp_path / "piped", buffer.getvalue(), name="b.xlsx")
    Pipeline([IngestStep()]).run(piped)
    assert cell_kinds(piped) is None
    with pytest.raises(EngineError) as caught:
        ingest_report(piped)
    assert caught.value.code is ErrorCode.RAW_FILE_MISSING
