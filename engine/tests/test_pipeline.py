# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path

import polars as pl
import pytest

from helpers import make_context
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode, LineageViolation, StepFailed
from prepgate_engine.lineage import verify_chain
from prepgate_engine.logging_setup import setup_logging
from prepgate_engine.pipeline import Pipeline, Step, column_fingerprints


class RecordingStep:
    """A dummy step. It notes that it ran and touches nothing."""

    def __init__(self, name: str, phase: Phase, ran: list[str]) -> None:
        self.name = name
        self.phase = phase
        self._ran = ran

    def run(self, ctx: RunContext) -> RunContext:
        self._ran.append(self.name)
        return ctx


class LoadFrame:
    name = "ingest"
    phase = Phase.INSPECT

    def run(self, ctx: RunContext) -> RunContext:
        ctx.frame = pl.DataFrame({"name": [" a ", "b", None], "amount": [1, 2, 3]})
        for column in ctx.frame.columns:
            ctx.lineage.emit(step=self.name, column=column, operation="column_loaded")
        return ctx


def lineage_events(ctx: RunContext) -> list[dict[str, object]]:
    return [json.loads(line) for line in ctx.lineage.path.read_text().splitlines()]


# --- Criterion F: one step interface, order in one place, a step plugs in after mask ---


def test_steps_satisfy_the_protocol() -> None:
    assert isinstance(RecordingStep("mask", Phase.APPLY, []), Step)
    assert isinstance(LoadFrame(), Step)


def test_steps_run_in_order_for_their_phase_only(tmp_path: Path) -> None:
    ran: list[str] = []
    pipeline = Pipeline(
        [
            RecordingStep("ingest", Phase.INSPECT, ran),
            RecordingStep("profile", Phase.INSPECT, ran),
            RecordingStep("mask", Phase.APPLY, ran),
            RecordingStep("score", Phase.APPLY, ran),
        ]
    )
    pipeline.run(make_context(tmp_path / "inspect", Phase.INSPECT))
    assert ran == ["ingest", "profile"]
    ran.clear()
    pipeline.run(make_context(tmp_path / "apply", Phase.APPLY))
    assert ran == ["mask", "score"]


def test_model_step_plugs_in_after_mask_without_touching_other_steps(tmp_path: Path) -> None:
    ran: list[str] = []
    mask = RecordingStep("mask", Phase.APPLY, ran)
    score = RecordingStep("score", Phase.APPLY, ran)
    pipeline = Pipeline([RecordingStep("standardise", Phase.APPLY, ran), mask, score])

    pipeline.insert_after("mask", RecordingStep("model", Phase.APPLY, ran))

    assert pipeline.names == ("standardise", "mask", "model", "score")
    pipeline.run(make_context(tmp_path, Phase.APPLY))
    assert ran == ["standardise", "mask", "model", "score"]
    assert pipeline.steps[1] is mask and pipeline.steps[3] is score


def test_insert_after_an_unknown_step_or_a_duplicate_name_is_refused() -> None:
    pipeline = Pipeline([RecordingStep("mask", Phase.APPLY, [])])
    with pytest.raises(EngineError) as caught:
        pipeline.insert_after("nowhere", RecordingStep("model", Phase.APPLY, []))
    assert caught.value.code == "PIPELINE_STEP_UNKNOWN"
    with pytest.raises(EngineError) as caught:
        pipeline.insert_after("mask", RecordingStep("mask", Phase.APPLY, []))
    assert caught.value.code == "PIPELINE_STEP_DUPLICATE"
    with pytest.raises(EngineError):
        Pipeline([RecordingStep("a", Phase.APPLY, []), RecordingStep("a", Phase.APPLY, [])])


def test_one_name_may_sit_in_both_phases_and_runs_once_per_phase(tmp_path: Path) -> None:
    """Slice 2a-i: ingest runs in Inspect and again in Apply, which re-reads the raw file."""
    ran: list[str] = []
    pipeline = Pipeline(
        [
            RecordingStep("ingest", Phase.INSPECT, ran),
            RecordingStep("ingest", Phase.APPLY, ran),
            RecordingStep("mask", Phase.APPLY, ran),
        ]
    )
    pipeline.insert_after("ingest", RecordingStep("standardise", Phase.APPLY, ran))
    assert [(step.name, step.phase) for step in pipeline.steps] == [
        ("ingest", Phase.INSPECT),
        ("ingest", Phase.APPLY),
        ("standardise", Phase.APPLY),
        ("mask", Phase.APPLY),
    ]
    pipeline.run(make_context(tmp_path / "inspect", Phase.INSPECT))
    assert ran == ["ingest"]
    ran.clear()
    pipeline.run(make_context(tmp_path / "apply", Phase.APPLY))
    assert ran == ["ingest", "standardise", "mask"]


def test_runner_records_the_phase_in_lineage(tmp_path: Path) -> None:
    ctx = make_context(tmp_path)
    Pipeline([RecordingStep("ingest", Phase.INSPECT, [])]).run(ctx)
    events = lineage_events(ctx)
    assert [event["operation"] for event in events] == ["phase_started", "phase_completed"]
    assert events[0]["parameters"] == {"phase": "inspect"}
    assert events[1]["parameters"] == {"phase": "inspect", "steps": ["ingest"]}
    assert verify_chain(ctx.lineage.path).ok


# --- Criterion B: no transform without a lineage event ---


class SilentTrim:
    name = "standardise"
    phase = Phase.INSPECT

    def run(self, ctx: RunContext) -> RunContext:
        assert ctx.frame is not None
        ctx.frame = ctx.frame.with_columns(pl.col("name").str.strip_chars())
        return ctx


class LoggedTrim(SilentTrim):
    def run(self, ctx: RunContext) -> RunContext:
        ctx = super().run(ctx)
        ctx.lineage.emit(step=self.name, column="name", operation="trim", rows_affected=1)
        return ctx


class SilentAdd(SilentTrim):
    def run(self, ctx: RunContext) -> RunContext:
        assert ctx.frame is not None
        ctx.frame = ctx.frame.with_columns(pl.lit(1).alias("extra"))
        return ctx


class SilentDrop(SilentTrim):
    def run(self, ctx: RunContext) -> RunContext:
        assert ctx.frame is not None
        ctx.frame = ctx.frame.drop("amount")
        return ctx


class SilentCast(SilentTrim):
    def run(self, ctx: RunContext) -> RunContext:
        assert ctx.frame is not None
        ctx.frame = ctx.frame.with_columns(pl.col("amount").cast(pl.Float64))
        return ctx


class SilentReorder(SilentTrim):
    def run(self, ctx: RunContext) -> RunContext:
        assert ctx.frame is not None
        ctx.frame = ctx.frame.reverse()
        return ctx


class EventForTheWrongColumn(SilentTrim):
    def run(self, ctx: RunContext) -> RunContext:
        ctx = super().run(ctx)
        ctx.lineage.emit(step=self.name, column="amount", operation="trim")
        return ctx


class EventUnderAnotherStepsName(SilentTrim):
    def run(self, ctx: RunContext) -> RunContext:
        ctx = super().run(ctx)
        ctx.lineage.emit(step="mask", column="name", operation="trim")
        return ctx


@pytest.mark.parametrize(
    ("rogue", "columns"),
    [
        (SilentTrim, ("name",)),
        (SilentAdd, ("extra",)),
        (SilentDrop, ("amount",)),
        (SilentCast, ("amount",)),
        (SilentReorder, ("amount", "name")),
        (EventForTheWrongColumn, ("name",)),
        (EventUnderAnotherStepsName, ("name",)),
    ],
)
def test_step_that_changes_data_without_an_event_fails_the_run(
    tmp_path: Path, rogue: type, columns: tuple[str, ...]
) -> None:
    ctx = make_context(tmp_path)
    later: list[str] = []
    pipeline = Pipeline([LoadFrame(), rogue(), RecordingStep("check", Phase.INSPECT, later)])

    with pytest.raises(LineageViolation) as caught:
        pipeline.run(ctx)

    assert caught.value.code == "LINEAGE_VIOLATION"
    assert caught.value.step == "standardise"
    assert caught.value.columns == columns
    assert later == [], "no later step runs after a violation"
    failed = lineage_events(ctx)[-1]
    assert failed["operation"] == "step_failed"
    assert failed["step"] == "standardise"
    assert failed["parameters"] == {"code": "LINEAGE_VIOLATION", "exc_type": "LineageViolation"}
    assert verify_chain(ctx.lineage.path).ok


def test_step_that_emits_the_event_passes(tmp_path: Path) -> None:
    ctx = make_context(tmp_path)
    result = Pipeline([LoadFrame(), LoggedTrim()]).run(ctx)
    assert result.frame is not None
    assert result.frame.get_column("name").to_list() == ["a", "b", None]
    operations = [event["operation"] for event in lineage_events(ctx)]
    assert operations == [
        "phase_started",
        "column_loaded",
        "column_loaded",
        "trim",
        "phase_completed",
    ]


def test_loading_a_frame_counts_as_adding_every_column(tmp_path: Path) -> None:
    class SilentLoad(LoadFrame):
        def run(self, ctx: RunContext) -> RunContext:
            ctx.frame = pl.DataFrame({"a": [1]})
            return ctx

    with pytest.raises(LineageViolation) as caught:
        Pipeline([SilentLoad()]).run(make_context(tmp_path))
    assert caught.value.columns == ("a",)


def test_fingerprints_tell_null_from_empty_and_ignore_untouched_columns() -> None:
    frame = pl.DataFrame({"a": ["x", None], "b": [1, 2]})
    before = column_fingerprints(frame)
    after = column_fingerprints(frame.with_columns(pl.col("a").fill_null("")))
    assert before["a"] != after["a"]
    assert before["b"] == after["b"]
    assert column_fingerprints(None) == {}
    assert column_fingerprints(frame.clone()) == before


# --- Item 9: the runner never lets an exception message out ---

MARKER = "MARKER-CELL-VALUE-IN-AN-EXCEPTION"


class Exploding:
    name = "check"
    phase = Phase.INSPECT

    def run(self, ctx: RunContext) -> RunContext:
        raise ValueError(MARKER)


class ExpectedFailure(Exploding):
    def run(self, ctx: RunContext) -> RunContext:
        raise EngineError(ErrorCode.INPUT_NOT_FOUND)


class ReturnsNothing(Exploding):
    def run(self, ctx: RunContext) -> RunContext:
        return None  # type: ignore[return-value]


def test_unexpected_exception_becomes_a_safe_failure(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    setup_logging()
    ctx = make_context(tmp_path)
    later: list[str] = []

    with pytest.raises(StepFailed) as caught:
        Pipeline([Exploding(), RecordingStep("after", Phase.INSPECT, later)]).run(ctx)

    error = caught.value
    assert (error.code, error.step, error.exc_type) == ("UNEXPECTED_ERROR", "check", "ValueError")
    assert later == []
    # Nothing the caller could print or log carries the original message.
    assert error.__cause__ is None and error.__context__ is None
    assert MARKER not in str(error) and MARKER not in repr(error)

    captured = capfd.readouterr()
    written = "".join(p.read_text() for p in tmp_path.rglob("*") if p.is_file())
    assert MARKER not in captured.out + captured.err + written
    log = [json.loads(line) for line in captured.err.splitlines()]
    failed = next(entry for entry in log if entry["event"] == "step_failed")
    assert failed["step"] == "check"
    assert failed["exc_type"] == "ValueError"
    assert failed["code"] == "UNEXPECTED_ERROR"
    assert lineage_events(ctx)[-1]["parameters"] == {
        "code": "UNEXPECTED_ERROR",
        "exc_type": "ValueError",
    }


def test_engine_error_keeps_its_code_and_safe_message(tmp_path: Path) -> None:
    ctx = make_context(tmp_path)
    with pytest.raises(EngineError) as caught:
        Pipeline([ExpectedFailure()]).run(ctx)
    assert caught.value.code is ErrorCode.INPUT_NOT_FOUND
    assert caught.value.message == "The input file was not found."
    assert lineage_events(ctx)[-1]["parameters"]["code"] == "INPUT_NOT_FOUND"


def test_step_must_return_the_context(tmp_path: Path) -> None:
    with pytest.raises(EngineError) as caught:
        Pipeline([ReturnsNothing()]).run(make_context(tmp_path))
    assert caught.value.code == "STEP_CONTRACT"


def test_engine_error_raised_while_handling_another_error_drops_the_chain(tmp_path: Path) -> None:
    class Wrapping(Exploding):
        def run(self, ctx: RunContext) -> RunContext:
            try:
                raise ValueError(MARKER)
            except ValueError:
                raise EngineError(ErrorCode.CONFIG_INVALID)  # noqa: B904

    with pytest.raises(EngineError) as caught:
        Pipeline([Wrapping()]).run(make_context(tmp_path))
    assert caught.value.code is ErrorCode.CONFIG_INVALID
    assert caught.value.__context__ is None and caught.value.__cause__ is None


def test_failure_while_fingerprinting_is_guarded_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(frame: object) -> dict[str, object]:
        raise RuntimeError(MARKER)

    monkeypatch.setattr("prepgate_engine.pipeline.column_fingerprints", broken)
    with pytest.raises(StepFailed) as caught:
        Pipeline([RecordingStep("ingest", Phase.INSPECT, [])]).run(make_context(tmp_path))
    assert caught.value.exc_type == "RuntimeError"


# --- F5: column order is part of the compared state ---


class Reorder:
    name = "standardise"
    phase = Phase.INSPECT

    def __init__(self, event_step: str | None = None, column: str | None = None) -> None:
        self._event_step = event_step
        self._column = column

    def run(self, ctx: RunContext) -> RunContext:
        assert ctx.frame is not None
        ctx.frame = ctx.frame.select("amount", "name")
        if self._event_step:
            ctx.lineage.emit(
                step=self._event_step, column=self._column, operation="columns_reordered"
            )
        return ctx


@pytest.mark.parametrize(
    "rogue",
    [Reorder(), Reorder("standardise", column="amount"), Reorder("mask")],
    ids=["no_event", "column_event_only", "frame_event_from_another_step"],
)
def test_reordering_columns_without_a_frame_level_event_fails_the_run(
    tmp_path: Path, rogue: Reorder
) -> None:
    ctx = make_context(tmp_path)
    with pytest.raises(LineageViolation) as caught:
        Pipeline([LoadFrame(), rogue]).run(ctx)
    assert (caught.value.reordered, caught.value.columns) == (True, ())
    assert lineage_events(ctx)[-1]["operation"] == "step_failed"


def test_reordering_columns_with_a_frame_level_event_passes(tmp_path: Path) -> None:
    ctx = make_context(tmp_path)
    result = Pipeline([LoadFrame(), Reorder("standardise")]).run(ctx)
    assert result.frame is not None and result.frame.columns == ["amount", "name"]
    event = next(e for e in lineage_events(ctx) if e["operation"] == "columns_reordered")
    assert event["column"] is None


def test_adding_a_column_in_the_middle_is_not_a_reorder(tmp_path: Path) -> None:
    class AddInTheMiddle(SilentTrim):
        def run(self, ctx: RunContext) -> RunContext:
            assert ctx.frame is not None
            ctx.frame = ctx.frame.select("name", pl.lit(1).alias("extra"), "amount")
            ctx.lineage.emit(step=self.name, column="extra", operation="column_added")
            return ctx

    result = Pipeline([LoadFrame(), AddInTheMiddle()]).run(make_context(tmp_path))
    assert result.frame is not None and result.frame.columns == ["name", "extra", "amount"]


def test_negative_zero_is_an_accepted_blind_spot() -> None:
    """Documented in `column_fingerprints`. If this starts failing, update that docstring."""
    plus = column_fingerprints(pl.DataFrame({"x": [0.0, 1.0]}))
    minus = column_fingerprints(pl.DataFrame({"x": [-0.0, 1.0]}))
    assert plus == minus
