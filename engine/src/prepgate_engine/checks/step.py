# SPDX-License-Identifier: Apache-2.0
"""The check step of Inspect: run the catalogue, write `findings.json`, flag the columns.

Checks change no cell, so the step writes no transform event. It runs inside the
runner's guard: anything a data library raises here is reduced to its class name.
"""

import logging

from prepgate_engine.checks.engine import STATUS_NOT_RUN, STATUS_OK, Stage, run_checks
from prepgate_engine.checks.findings import FINDINGS_NAME, findings_bytes, quality_flags
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.report import cell_kinds, ingest_report
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.roles.reviewed import apply_reviewed_roles

STEP_NAME = "check"
ROLES_CONFIRMED = "roles_confirmed"


class CheckStep:
    name = STEP_NAME
    phase = Phase.INSPECT

    def run(self, ctx: RunContext) -> RunContext:
        if ctx.frame is None:
            raise EngineError(ErrorCode.RAW_FILE_MISSING)
        report = ingest_report(ctx)
        confirmed = apply_reviewed_roles(ctx)
        if ctx.reviewed is not None:
            # A person's choices now steer which checks run. The log of the run says so.
            ctx.lineage.emit(
                step=self.name,
                operation=ROLES_CONFIRMED,
                parameters={
                    "columns_reviewed": len(ctx.reviewed.names),
                    "roles": confirmed,
                    "no_role": len(ctx.reviewed.no_role),
                },
            )
        run = run_checks(
            ctx.frame,
            ctx.columns,
            ctx.config,
            ctx.run_inputs,
            Stage.INSPECT,
            report=report,
            kinds=cell_kinds(ctx),
        )
        flags = quality_flags(run)
        for name, meta in ctx.columns.items():
            meta.quality_flags = flags.get(name, [])
        ctx.storage.write_bytes(FINDINGS_NAME, findings_bytes(run, ctx.config))
        statuses = [finding.result.status for finding in run.findings]
        log_event(
            LogEvent.FINDINGS_WRITTEN,
            level=logging.INFO,
            findings=len(statuses),
            with_failures=sum(
                finding.result.status == STATUS_OK and bool(finding.result.count)
                for finding in run.findings
            ),
            not_run=statuses.count(STATUS_NOT_RUN),
        )
        return ctx
