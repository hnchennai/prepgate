# SPDX-License-Identifier: Apache-2.0
"""The two check runs of Apply: before and after standardise, both before masking.

They feed the readiness slice's "score before and after". The collections use case is
scored on contact fields before masking (spec section 8), which is why neither run sees
a masked cell. Checks change no cell. Each run writes one value-free findings file.
"""

import logging

from prepgate_engine.checks.engine import STATUS_NOT_RUN, STATUS_OK, Stage, run_checks
from prepgate_engine.checks.findings import findings_bytes, quality_flags
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.report import cell_kinds, ingest_report
from prepgate_engine.logging_setup import LogEvent, log_event

FINDINGS_BEFORE_NAME = "findings_before.json"
FINDINGS_AFTER_NAME = "findings_after.json"
OP_CHECKS_RUN = "checks_run"


class ApplyCheckStep:
    phase = Phase.APPLY

    def __init__(self, stage: Stage) -> None:
        if stage not in (Stage.BEFORE, Stage.AFTER):
            raise EngineError(ErrorCode.CHECK_STAGE_INVALID)
        self.stage = stage
        self.name = "check_before" if stage is Stage.BEFORE else "check_after"
        self.file_name = FINDINGS_BEFORE_NAME if stage is Stage.BEFORE else FINDINGS_AFTER_NAME

    def run(self, ctx: RunContext) -> RunContext:
        if ctx.frame is None:
            raise EngineError(ErrorCode.RAW_FILE_MISSING)
        run = run_checks(
            ctx.frame,
            ctx.columns,
            ctx.config,
            ctx.run_inputs,
            self.stage,
            report=ingest_report(ctx),
            kinds=cell_kinds(ctx),
        )
        if self.stage is Stage.AFTER:
            # The flags in the final `columns.json` describe the cleaned data.
            flags = quality_flags(run)
            for name, meta in ctx.columns.items():
                meta.quality_flags = flags.get(name, [])
        ctx.storage.write_bytes(self.file_name, findings_bytes(run, ctx.config))
        statuses = [finding.result.status for finding in run.findings]
        with_failures = sum(
            finding.result.status == STATUS_OK and bool(finding.result.count)
            for finding in run.findings
        )
        ctx.lineage.emit(
            step=self.name,
            operation=OP_CHECKS_RUN,
            parameters={
                "stage": self.stage.value,
                "findings": len(statuses),
                "with_failures": with_failures,
                "not_run": statuses.count(STATUS_NOT_RUN),
            },
        )
        log_event(
            LogEvent.FINDINGS_WRITTEN,
            level=logging.INFO,
            findings=len(statuses),
            with_failures=with_failures,
            not_run=statuses.count(STATUS_NOT_RUN),
        )
        return ctx
