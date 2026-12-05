# SPDX-License-Identifier: Apache-2.0
"""The score step: the last step of Apply. It reads the bundle files, never the frame.

It runs after `export`, so it reads the final `columns.json` and every event of the mask
step. `prepgate-engine score --bundle` runs the same code on a finished bundle and gives
the same bytes (spec AC 18).
"""

import logging

from prepgate_engine.context import Phase, RunContext
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.readiness.score import (
    NOT_READY,
    READY,
    READY_WITH_FIXES,
    SCORES_NAME,
    read_inputs,
    score_readiness,
    scores_bytes,
)

OP_SCORES_WRITTEN = "scores_written"
OP_VERDICT = "readiness_verdict"
OP_EXPORT_MARKED = "export_marked"


class ScoreStep:
    name = "score"
    phase = Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        document = score_readiness(read_inputs(ctx.storage.read_bytes), ctx.config)
        ctx.storage.write_bytes(SCORES_NAME, scores_bytes(document))
        results = document["results"]
        verdicts = [result["verdict"] for result in results]
        for result in results:
            failed = sum(not gate["met"] for gate in result["gates"])
            ctx.lineage.emit(
                step=self.name,
                operation=OP_VERDICT,
                parameters={
                    "use_case": result["use_case"],
                    "verdict": result["verdict"],
                    "gates_failed": failed,
                    "score_before": result["score"]["before"]["score"],
                    "score_after": result["score"]["after"]["score"],
                    "config_sha256": result["config"]["sha256"],
                },
            )
            if result["export_mark"] is not None:
                ctx.lineage.emit(
                    step=self.name,
                    operation=OP_EXPORT_MARKED,
                    parameters={"mark": result["export_mark"], "use_case": result["use_case"]},
                )
        counts = {
            "use_cases": len(results),
            "not_ready": verdicts.count(NOT_READY),
            "ready_with_fixes": verdicts.count(READY_WITH_FIXES),
            "ready": verdicts.count(READY),
        }
        ctx.lineage.emit(step=self.name, operation=OP_SCORES_WRITTEN, parameters=counts)
        log_event(LogEvent.SCORES_WRITTEN, level=logging.INFO, **counts)
        return ctx
