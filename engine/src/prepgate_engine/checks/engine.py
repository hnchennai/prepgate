# SPDX-License-Identifier: Apache-2.0
"""The check runner: every check of the catalogue, in one pass over the data.

How it works:
- `run_checks` builds the parsed view once and asks each check for a probe per target.
  A target is a column, a group of columns, or the file.
- A probe is Polars expressions: `fail`, `examined` and a few named scalars. No check
  loops over cells in Python.
- The runner reads the probes back in a few `select`s, each over a handful of columns,
  so that the working columns of the whole file are never in memory together. Every
  cell is still read once per check. Per target it reads back the number of failures,
  the number examined and the row positions of the failures.
- A check that cannot run still reports, with a status and a reason code.
- Rows that ingest flagged as totals are left out of every row and cell count (spec
  decision D29). The view filters them out of the pass. STR-004 reports them, and the
  run states how many were left out and where they are.

What a finding holds: counts, row numbers, column names (the safe names of the ingest
report) and words written in config or in code. Never a cell value, and never a
statistic of a column that is not cleared. No column is cleared in this slice.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

import polars as pl

from prepgate_engine.checks.registry import NOT_BUILT, REGISTRY, Registered, validate_catalogue
from prepgate_engine.checks.view import (
    BASIS_CONFIRMED,
    BASIS_DETECTED,
    BASIS_RUN_INPUT,
    BASIS_SUGGESTED,
    ROLE_OUTCOME,
    ColumnRef,
    View,
    resolve_columns,
)
from prepgate_engine.config import LoadedConfig
from prepgate_engine.context import ColumnMeta
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.report import CellKinds, IngestReport
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.run_inputs import RunInputs
from prepgate_engine.settings import (
    CheckCatalogue,
    CheckEntry,
    load_dictionary,
    load_parsing_settings,
)

STATUS_OK = "ok"
STATUS_NOT_RUN = "not_run"
STATUS_NOT_EVALUABLE = "not_evaluable"

# Why a check did not run, or could not be evaluated. A fixed list, written in code.
REASON_NOT_BUILT = "not_built"
REASON_ROLE_NOT_MAPPED = "role_not_mapped"
REASON_OUTCOME_NOT_NAMED = "outcome_not_named"
REASON_AS_OF_MISSING = "as_of_missing"
REASON_NOTHING_TO_EXAMINE = "nothing_to_examine"
REASON_TYPE_NOT_SETTLED = "type_not_settled"
REASON_NO_USUAL_LENGTH = "no_usual_length"
REASON_SPREAD_NOT_MEASURABLE = "spread_not_measurable"
# A reason that goes with status `ok`: the check counted, and a statistic of a column
# that is not cleared was left out of the finding.
REASON_WITHHELD_NOT_CLEARED = "withheld_not_cleared"
# The same for a cleared column with too few cells to show a statistic of.
REASON_WITHHELD_TOO_FEW_CELLS = "withheld_too_few_cells"
REASONS_WITH_OK = (None, REASON_WITHHELD_NOT_CLEARED, REASON_WITHHELD_TOO_FEW_CELLS)
REASONS = frozenset(
    {
        REASON_WITHHELD_NOT_CLEARED,
        REASON_WITHHELD_TOO_FEW_CELLS,
        REASON_NOT_BUILT,
        REASON_ROLE_NOT_MAPPED,
        REASON_OUTCOME_NOT_NAMED,
        REASON_AS_OF_MISSING,
        REASON_NOTHING_TO_EXAMINE,
        REASON_TYPE_NOT_SETTLED,
        REASON_NO_USUAL_LENGTH,
        REASON_SPREAD_NOT_MEASURABLE,
    }
)

type DetailValue = int | bool | list[int] | list[str]

# Columns whose checks are read back together. More is faster and holds more in memory.
BATCH_COLUMNS = 8
# The one check that names the total rows. No other finding may name a row left out.
TOTAL_ROWS_CHECK = "STR-004"


class Stage(StrEnum):
    """When the checks run. Inspect runs them once. Apply runs them before and after
    standardise, for the two scores of the readiness slice."""

    INSPECT = "inspect"
    BEFORE = "before"
    AFTER = "after"


@dataclass
class Result:
    """What one target of one check found. Row numbers are source rows."""

    status: str = STATUS_OK
    reason: str | None = None
    count: int | None = None
    denominator: int | None = None
    # Source rows of the failures, lowest first. None for a check that has no rows.
    rows: list[int] | None = None
    # False when `rows` is known to be cut short (the ingest report lists 1,000 at most).
    rows_complete: bool = True
    detail: dict[str, DetailValue] = field(default_factory=dict)
    # The pass share is 1 or 0, whatever the count: a file-level yes or no.
    flag: bool = False


@dataclass
class Tally:
    """What the pass read back for one probe.

    `frame_rows` are 0-based. From the pass they are positions among the counted rows,
    total rows left out. From a probe that counts for itself (`Probe.count`) they are
    rows of the frame. `denominator` never holds a total row.
    """

    count: int
    denominator: int
    frame_rows: list[int]
    scalars: dict[str, object]


@dataclass
class Probe:
    """How one target of one check is counted.

    `fail` and `examined` are boolean expressions over the rows. `examined` left out
    means every row. `scalars` are extra aggregates read in the same pass. `finish`
    turns the tally into the result. `result` is an answer that needs no pass at all.
    `count` is for the one check that cannot be said in one expression without holding
    a second copy of the file: it does its own counting, with Polars, and hands back
    the tally.
    """

    fail: pl.Expr | None = None
    examined: pl.Expr | None = None
    scalars: dict[str, pl.Expr] = field(default_factory=dict)
    finish: Callable[[Tally, Result], Result] | None = None
    result: Result | None = None
    # Takes the most failing rows to keep (None: all of them) and hands back the tally.
    count: Callable[[int | None], Tally] | None = None
    flag: bool = False
    # Read over every data row, total rows included. Only for a check about the file or
    # its columns (an empty column), never for a count of rows or cells.
    every_row: bool = False


@dataclass
class Finding:
    entry: CheckEntry
    columns: tuple[ColumnRef, ...]
    result: Result
    role_basis: str | None = None


@dataclass
class CheckRun:
    """The findings of one call, in catalogue order and then by column position.

    `Finding.result.rows` holds every failing row only when `all_rows` was asked for.
    That is for tests, in memory. What is written out is capped, see `findings.py`.
    """

    stage: Stage
    catalogue: CheckCatalogue
    findings: list[Finding]
    # Every column of the frame, by its safe name from the ingest report.
    columns: list[ColumnRef]
    data_rows: int
    data_start_row: int
    all_rows: bool
    role_ids: frozenset[str]
    min_band: str
    # Source rows of the total rows left out of the row and cell counts, lowest first.
    # They are still rows of the dataset: `data_rows` counts them.
    total_rows_left_out: list[int] = field(default_factory=list)


def not_run(reason: str, **detail: DetailValue) -> Result:
    return Result(status=STATUS_NOT_RUN, reason=reason, detail=dict(detail))


def not_evaluable(reason: str, **detail: DetailValue) -> Result:
    return Result(status=STATUS_NOT_EVALUABLE, reason=reason, detail=dict(detail))


def _basis(entry: CheckEntry, columns: tuple[ColumnRef, ...]) -> str | None:
    """The weakest basis among the roles a finding rests on."""
    if entry.all_of == (ROLE_OUTCOME,):
        return BASIS_RUN_INPUT if columns else None
    bases = {column.role_basis for column in columns}
    for basis in (BASIS_DETECTED, BASIS_SUGGESTED, BASIS_CONFIRMED):
        if basis in bases:
            return basis
    return None


def _targets(
    entry: CheckEntry, registered: Registered, view: View
) -> list[tuple[ColumnRef, ...]] | Result:
    """The targets of one check, or why it cannot run."""
    if entry.applies_to == "file":
        return [()]
    if entry.applies_to == "all_columns":
        return [(column,) for column in view.header_columns]
    by_role = view.by_role
    if registered.follows_detection:
        # The role's own columns first, then the ones detection tagged with its class.
        by_role = {
            **by_role,
            **{
                role: [*by_role.get(role, []), *view.detected_as(role)]
                for role in (*entry.all_of, *entry.any_of)
                if by_role.get(role) or view.detected_as(role)
            },
        }
    if entry.applies_to == "types":
        return [
            (column,)
            for column in view.header_columns
            if column.kinds & set(entry.types) or column.role in entry.any_of
        ]
    if entry.all_of == (ROLE_OUTCOME,):
        # The outcome is what the caller named. The engine never picks one itself.
        return [(view.outcome,)] if view.outcome is not None else not_run(REASON_OUTCOME_NOT_NAMED)
    if entry.all_of:
        missing = [role for role in entry.all_of if role not in by_role]
        if missing:
            return not_run(REASON_ROLE_NOT_MAPPED, missing_roles=missing)
        if len(entry.all_of) == 1:
            return [(column,) for column in by_role[entry.all_of[0]]]
        return [tuple(by_role[role][0] for role in entry.all_of)]
    mapped = [column for role in entry.any_of for column in by_role.get(role, [])]
    if not mapped:
        return not_run(REASON_ROLE_NOT_MAPPED, missing_roles=list(entry.any_of))
    if registered.group:
        return [tuple(mapped)]
    return [(column,) for column in sorted(mapped, key=lambda column: column.position)]


def _aggregates(number: int, probe: Probe, sample: int | None) -> list[pl.Expr]:
    """The expressions one probe adds to the pass, named `<number>|<what>`."""
    made: list[pl.Expr] = []
    if probe.fail is not None:
        if probe.examined is None:
            fail = probe.fail.fill_null(False)
            made.append(pl.len().alias(f"{number}|d"))
        else:
            examined = probe.examined.fill_null(False)
            fail = (probe.fail & examined).fill_null(False)
            made.append(examined.sum().alias(f"{number}|d"))
        rows = fail.arg_true()
        if sample is not None:
            rows = rows.head(sample)
        made.append(fail.sum().alias(f"{number}|c"))
        made.append(rows.implode().alias(f"{number}|r"))
    made.extend(expr.alias(f"{number}|s|{key}") for key, expr in probe.scalars.items())
    return made


def _column_indexes(aggregates: list[pl.Expr]) -> set[int]:
    """The columns a probe reads. Every name in the view is a letter and the column's index."""
    return {int(name[1:]) for expr in aggregates for name in expr.meta.root_names()}


def _read_back(
    view: View, per_probe: list[list[pl.Expr]], *, every_row: bool = False
) -> dict[str, object]:
    """Run every probe's aggregates, a batch of columns at a time.

    A probe that reads one column goes with the other probes of that column. Probes that
    read several columns (date order, whole-row duplicates) are read back together at the end.
    `every_row` reads the total rows too, for the probes that ask for it.
    """
    by_column: dict[int, list[pl.Expr]] = {}
    across: list[pl.Expr] = []
    for aggregates in per_probe:
        indexes = _column_indexes(aggregates)
        if len(indexes) > 1:
            across.extend(aggregates)
        else:
            by_column.setdefault(min(indexes, default=0), []).extend(aggregates)
    ordered = sorted(by_column)
    batches = [
        [expr for index in ordered[start : start + BATCH_COLUMNS] for expr in by_column[index]]
        for start in range(0, len(ordered), BATCH_COLUMNS)
    ]
    row: dict[str, object] = {}
    for batch in (*batches, across):
        if batch:
            row.update(view.collect(batch, every_row=every_row))
    return row


def _whole(value: object) -> int:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0


def _read(
    number: int, probe: Probe, row: Mapping[str, object], view: View, sample: int | None
) -> Result:
    if probe.count is not None:
        tally = probe.count(sample)
        source_rows = [view.source_row(frame_row) for frame_row in tally.frame_rows]
    else:
        rows = row.get(f"{number}|r")
        tally = Tally(
            count=_whole(row.get(f"{number}|c")),
            denominator=_whole(row.get(f"{number}|d")),
            frame_rows=[int(item) for item in rows] if isinstance(rows, list) else [],
            scalars={key: row[f"{number}|s|{key}"] for key in probe.scalars},
        )
        source_rows = view.counted_source_rows(tally.frame_rows)
    result = Result(flag=probe.flag)
    if probe.fail is not None or probe.count is not None:
        result.count = tally.count
        result.denominator = tally.denominator
        result.rows = source_rows
    if probe.finish is not None:
        result = probe.finish(tally, result)
    if result.status == STATUS_OK and result.denominator == 0:
        # Nothing was examined, so there is no share to give.
        result.status, result.reason = STATUS_NOT_EVALUABLE, REASON_NOTHING_TO_EXAMINE
    return result


def run_checks(
    frame: pl.DataFrame,
    columns: dict[str, ColumnMeta],
    config: LoadedConfig,
    run_inputs: RunInputs,
    stage: Stage | str,
    *,
    report: IngestReport,
    kinds: CellKinds | None = None,
    all_rows: bool = False,
) -> CheckRun:
    """Run every check of the catalogue on `frame`. Nothing is changed and nothing is written.

    `columns` gives each column's inferred type, its confirmed role (`role`) and the
    engine's suggestion. `report` and `kinds` come from the ingest of the same phase.
    """
    if stage not in tuple(Stage):
        raise EngineError(ErrorCode.CHECK_STAGE_INVALID)
    catalogue = validate_catalogue(config)
    dictionary = load_dictionary(config)
    refs = resolve_columns(frame.columns, columns, dictionary, frozenset(report.overflow_columns))
    outcome = next(
        (ref for ref in refs if columns.get(ref.name, ColumnMeta()).outcome and ref.in_header),
        None,
    )
    view = View(
        frame,
        refs,
        load_parsing_settings(config),
        run_inputs.as_of_date,
        report,
        kinds,
        outcome,
        load_recognisers(config),
        {role.id: role.pii_class for role in dictionary.roles if role.pii_class is not None},
    )

    planned: list[tuple[CheckEntry, tuple[ColumnRef, ...], Probe]] = []
    for entry in catalogue.entries:
        if entry.id in NOT_BUILT:
            planned.append((entry, (), Probe(result=not_run(REASON_NOT_BUILT))))
            continue
        registered = REGISTRY[entry.id]
        if registered.dates and view.as_of is None:
            planned.append((entry, (), Probe(result=not_run(REASON_AS_OF_MISSING))))
            continue
        targets = _targets(entry, registered, view)
        if isinstance(targets, Result):
            planned.append((entry, (), Probe(result=targets)))
            continue
        for target in targets:
            planned.append((entry, target, registered.build(view, target, entry.params)))

    sample = None if all_rows else catalogue.sample_rows
    row: dict[str, object] = {}
    for every_row in (False, True):
        row.update(
            _read_back(
                view,
                [
                    _aggregates(number, probe, sample)
                    for number, (_, _, probe) in enumerate(planned)
                    if probe.result is None and probe.count is None and probe.every_row is every_row
                ],
                every_row=every_row,
            )
        )

    findings = [
        Finding(
            entry=entry,
            columns=target,
            result=(
                probe.result
                if probe.result is not None
                else _read(number, probe, row, view, sample)
            ),
            role_basis=_basis(entry, target),
        )
        for number, (entry, target, probe) in enumerate(planned)
    ]
    return CheckRun(
        stage=Stage(stage),
        catalogue=catalogue,
        findings=findings,
        columns=refs,
        data_rows=frame.height,
        data_start_row=report.data_start_row,
        all_rows=all_rows,
        role_ids=frozenset(role.id for role in dictionary.roles),
        min_band=dictionary.min_band_for_checks,
        total_rows_left_out=view.left_out_source_rows,
    )
