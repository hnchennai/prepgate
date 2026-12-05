# SPDX-License-Identifier: Apache-2.0
"""What Inspect knows about every column before anything is written: the counts, the
inferred type and the role the header suggests.

`detect_pii` needs these to decide which columns are safe to show, and the profile step
needs the same ones. They are worked out once and kept in the working notes of the
phase. Nothing here is a cell value.
"""

from dataclasses import dataclass

from prepgate_engine.context import RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.report import ingest_report
from prepgate_engine.profile.infer import ColumnStats, Inferred, collect_stats, infer
from prepgate_engine.roles import HeaderInput, RoleResult, suggest_roles
from prepgate_engine.settings import load_dictionary, load_parsing_settings

COLUMN_FACTS = "column_facts"  # key in ctx.scratch. Use `column_facts(ctx)` to read


@dataclass(frozen=True)
class ColumnFacts:
    stats: list[ColumnStats]
    inferred: list[Inferred]
    roles: list[RoleResult]


def column_facts(ctx: RunContext) -> ColumnFacts:
    """The facts of this phase's frame. Made on the first call, read back after that."""
    found = ctx.scratch.get(COLUMN_FACTS)
    if isinstance(found, ColumnFacts):
        return found
    if ctx.frame is None:
        raise EngineError(ErrorCode.RAW_FILE_MISSING)
    as_of = ctx.run_inputs.as_of_date
    if as_of is None:
        raise EngineError(ErrorCode.AS_OF_DATE_INVALID)
    parsing = load_parsing_settings(ctx.config)
    stats = collect_stats(ctx.frame, parsing, as_of)
    inferred = [infer(column, parsing) for column in stats]
    # A header that was replaced by a position name has no text to match on.
    renamed = ingest_report(ctx).renamed_positions
    roles = suggest_roles(
        [
            HeaderInput(name, kind.type, shown=position not in renamed)
            for position, (name, kind) in enumerate(
                zip(ctx.frame.columns, inferred, strict=True), start=1
            )
        ],
        load_dictionary(ctx.config),
        parsing,
        outcome_meaning=ctx.run_inputs.outcome_meaning,
    )
    facts = ColumnFacts(stats, inferred, roles)
    ctx.scratch[COLUMN_FACTS] = facts
    return facts
