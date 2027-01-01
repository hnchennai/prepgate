# SPDX-License-Identifier: Apache-2.0
"""The step interface and the runner."""

import logging
from collections.abc import Iterable
from typing import Protocol, runtime_checkable

import polars as pl

from prepgate_engine import sigterm
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import (
    EngineError,
    ErrorCode,
    LineageViolation,
    StepFailed,
    exc_type_name,
    safe_token,
)
from prepgate_engine.lineage import LineageWriter, canonical_json
from prepgate_engine.logging_setup import LogEvent, log_event

RUNNER = "runner"
PHASE_STARTED = "phase_started"
PHASE_COMPLETED = "phase_completed"

type Fingerprint = tuple[str, int, int]


@runtime_checkable
class Step(Protocol):
    """Every step looks like this. It takes the run context and returns it.

    A step emits a lineage event, with its own name, for each column it changes,
    adds or drops. The runner checks this after every step.
    """

    name: str
    phase: Phase

    def run(self, ctx: RunContext) -> RunContext: ...


def column_fingerprints(frame: pl.DataFrame | None) -> dict[str, Fingerprint]:
    """A cheap hash per column: type, length and row hashes mixed with the row number.

    The dict keeps the frame's column order, and the runner compares that order too.

    What this guard is and is not:
    - It catches a silent change. It does not judge whether the lineage event that was
      emitted describes the change truthfully.
    - It is not a defence against a hostile step. A step that wants to cheat can.
    - Accepted blind spot: `-0.0` and `0.0` hash the same, and so do NaNs of either
      sign. A step that only flips the sign of a zero is not seen.
    """
    if frame is None:
        return {}
    row_number = pl.int_range(pl.len(), dtype=pl.UInt64).alias("row")
    prints: dict[str, Fingerprint] = {}
    for name in frame.columns:
        series = frame.get_column(name)
        hashes = frame.select(row_number, series.alias("value")).hash_rows(seed=17)
        prints[name] = (str(series.dtype), series.len(), int(hashes.bitwise_xor() or 0))
    return prints


# Column metadata that decides what is shown and what is masked. A step that changes one
# of these for a column must name the column in a lineage event, as for a cell change.
GUARDED_METADATA = (
    "pii_class",
    "pii_basis",
    "pii_cleared",
    "needs_review",
    "pii_stats",
    "suggested_action",
    "pii_flags",
    "masking_action",
)


def metadata_marks(ctx: RunContext) -> dict[str, str]:
    """The guarded metadata of every column, as one comparable string per column."""
    return {
        name: canonical_json({key: getattr(meta, key) for key in GUARDED_METADATA})
        for name, meta in ctx.columns.items()
    }


def _violation(
    before: dict[str, Fingerprint], after: dict[str, Fingerprint], named: set[str]
) -> tuple[tuple[str, ...], bool]:
    """Columns changed, added or dropped without an event, and whether order changed."""
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    kept_before = [name for name in before if name in after]
    kept_after = [name for name in after if name in before]
    return tuple(sorted(changed - named)), kept_before != kept_after


class Pipeline:
    """An ordered list of steps. The order is set where the pipeline is built."""

    def __init__(self, steps: Iterable[Step] = ()) -> None:
        self._steps: list[Step] = []
        for step in steps:
            self._check_new(step)
            self._steps.append(step)

    def _check_new(self, step: Step) -> None:
        """A name is used once per phase. Ingest runs in both, because Apply re-reads the file."""
        if any(old.name == step.name and old.phase == step.phase for old in self._steps):
            raise EngineError(ErrorCode.PIPELINE_STEP_DUPLICATE)

    @property
    def steps(self) -> tuple[Step, ...]:
        return tuple(self._steps)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(step.name for step in self._steps)

    def insert_after(self, anchor: str, step: Step) -> None:
        if anchor not in self.names:
            raise EngineError(ErrorCode.PIPELINE_STEP_UNKNOWN)
        self._check_new(step)
        # Prefer the anchor of the new step's own phase. A name can sit in both phases.
        places = [i for i, old in enumerate(self._steps) if old.name == anchor]
        same_phase = [i for i in places if self._steps[i].phase == step.phase]
        self._steps.insert((same_phase or places)[0] + 1, step)

    def run(self, ctx: RunContext) -> RunContext:
        """Run the steps of the context's phase, in order. Stop at the first failure."""
        phase = ctx.phase
        steps = [step for step in self._steps if step.phase == phase]
        ctx.lineage.emit(step=RUNNER, operation=PHASE_STARTED, parameters={"phase": phase.value})
        scratch = ctx.scratch
        try:
            for step in steps:
                ctx = _run_step(step, ctx)
        finally:
            # Working notes of the phase hold raw-derived data. They end with the phase.
            scratch.clear()
            ctx.scratch.clear()
        ctx.lineage.emit(
            step=RUNNER,
            operation=PHASE_COMPLETED,
            parameters={"phase": phase.value, "steps": [step.name for step in steps]},
        )
        return ctx


def _run_step(step: Step, ctx: RunContext) -> RunContext:
    """Run one step behind two guards.

    Guard 1, safe failure: anything raised that is not an EngineError, SystemExit and
    KeyboardInterrupt included, is reduced to its class name. Its message and traceback
    are dropped, because data libraries put cell values in them. The new error is raised
    outside the `except` block, so the original is not chained to it either.

    Guard 2, no transform without an event: every column whose fingerprint changed, and
    every column added or dropped, must be named by a lineage event this step emitted.
    A change in column order needs a frame-level event (column null) from this step.

    Guard 3, no metadata change without an event: a column whose PII class, basis,
    cleared flag, review flag, statistics, flags or masking action changed must be named
    by a lineage event of this step too.
    """
    lineage = ctx.lineage
    mark = lineage.next_seq
    step_name = safe_token(step.name)
    run_id = safe_token(ctx.run_id)
    log_event(LogEvent.STEP_STARTED, step=step_name, run_id=run_id)

    result: RunContext | None = None
    failure: EngineError | None = None
    exc_class: type | None = None
    try:
        # A cancel noted while an exception was handled in the last step stops the run
        # here, recorded as this step's failure, like a cancel that lands inside it.
        sigterm.checkpoint()
        before = column_fingerprints(ctx.frame)
        marks = metadata_marks(ctx)
        result = step.run(ctx)
        if not isinstance(result, RunContext):
            failure = EngineError(ErrorCode.STEP_CONTRACT)
        else:
            after = column_fingerprints(result.frame)
            named = lineage.columns_named_since(mark, step.name)
            unnamed, reordered = _violation(before, after, named)
            # Guard 3: PII metadata. A column that is new to the frame was named above.
            now = metadata_marks(result)
            silent = {name for name in now if name in marks and now[name] != marks[name]} - named
            unnamed = tuple(sorted({*unnamed, *silent}))
            # A reorder touches no single column. It needs a frame-level event (column null).
            reordered = reordered and not lineage.frame_event_since(mark, step.name)
            if unnamed or reordered:
                failure = LineageViolation(step.name, unnamed, reordered)
    except EngineError as error:
        # The step may have raised it while handling a data library error. Cut that link.
        error.__cause__ = None
        error.__context__ = None
        failure = error
    except BaseException as error:
        # BaseException on purpose: SystemExit and KeyboardInterrupt carry text too.
        exc_class = type(error)

    if failure is None and exc_class is None:
        assert result is not None
        log_event(LogEvent.STEP_COMPLETED, step=step_name, run_id=run_id)
        return result

    if failure is None:
        assert exc_class is not None
        failure = StepFailed(step.name, exc_class)
    exc_type = exc_type_name(exc_class or type(failure))
    log_event(
        LogEvent.STEP_FAILED,
        level=logging.ERROR,
        step=step_name,
        run_id=run_id,
        code=failure.code.value,
        exc_type=exc_type,
    )
    _record_failure(lineage, step.name, failure.code, exc_type)
    raise failure


def _record_failure(lineage: LineageWriter, step: str, code: ErrorCode, exc_type: str) -> None:
    try:
        lineage.emit(
            step=step,
            operation="step_failed",
            parameters={"code": code.value, "exc_type": exc_type},
        )
    except BaseException:
        log_event(LogEvent.LINEAGE_WRITE_FAILED, level=logging.ERROR, step=safe_token(step))
