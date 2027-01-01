# SPDX-License-Identifier: Apache-2.0
"""The `residual_preview` step of Inspect (slice 3b-1): what the residual scan of Apply
would redact in each column, known before Apply runs (D33, D63).

The review screen shows, for every column not masked whole, how many cells the residual
scan will hide and whether its rule will hide the whole column. The engine server reads
no data, so Inspect works it out and records it in `columns.json`:

1. The safe fixes of Apply (`StandardiseStep.fixed`) run on the frame with a copy of the
   column metadata. Nothing of the run changes: the frame, the columns and the lineage
   log are as they were. The mask step scans the fixed frame, so the preview does too.
2. Every column the scan can reach after any review (`pii.actions.residual_reachable`:
   no masking or text class, and not one the engine is unsure about and masks by
   default) is scanned by `mask.residual_hits`, the mask step's own function. The others
   are masked whole or kept with a reason whatever a person chooses, so they are not
   scanned: on the demo tape that cuts this step's scan from about 6 s to under 2 s.
3. `pii.actions.whole_column_redacted`, the mask step's own rule, says whether the whole
   column would be redacted.

`ColumnMeta.residual_preview` holds `{"cells": n, "whole_column": bool}` for a scanned
column, null for one not scanned. The review screen leaves it out for a column that is
masked whole or kept with a reason, as the mask step does.

What it cannot see: a role a person confirms on the review screen can switch on the code
fix (upper case, one space) or the number fix for a column. The scanner reads through
case and separators, so the counts are not expected to move. The test that runs Apply
after a review compares the two.

One lineage event per column and a summary. Counts and config values only.
"""

import copy
import dataclasses
import logging

from prepgate_engine.apply.mask import residual_hits
from prepgate_engine.apply.standardise import StandardiseStep
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.pii.actions import (
    residual_reachable,
    unsure_defaults,
    whole_column_redacted,
)
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.pii.text_scanner import NativeScanner
from prepgate_engine.pii.tokens import load_masking_settings

STEP_NAME = "residual_preview"
OP_COLUMN = "residual_previewed"
OP_SUMMARY = "residual_preview_summary"


class ResidualPreviewStep:
    name = STEP_NAME
    phase = Phase.INSPECT

    def run(self, ctx: RunContext) -> RunContext:
        if ctx.frame is None:
            raise EngineError(ErrorCode.RAW_FILE_MISSING)
        recognisers = load_recognisers(ctx.config)
        settings = load_masking_settings(ctx.config)
        scanner = NativeScanner(recognisers)
        # The fixes run on a copy of the columns: Inspect records no fix, unit or date
        # format. The frame they return is a new frame, and ctx.frame stays as it is.
        trial = dataclasses.replace(ctx, columns=copy.deepcopy(ctx.columns))
        fixed, _ = StandardiseStep().fixed(trial)
        names = list(fixed.columns)
        metas = ctx.columns
        unsure = unsure_defaults(
            names,
            {name: metas[name].pii_class for name in names},
            {name: metas[name].pii_basis for name in names},
            {name: metas[name].needs_review for name in names},
            settings,
            {name: metas[name].type for name in names},
        )
        with_hits = scanned = 0
        for name in names:
            if not residual_reachable(metas[name].pii_class, unsure.get(name)):
                metas[name].residual_preview = None
                ctx.lineage.emit(
                    step=self.name,
                    operation=OP_COLUMN,
                    column=name,
                    parameters={"scanned": False},
                    rows_affected=0,
                )
                continue
            scanned += 1
            _, found = residual_hits(fixed, name, recognisers, scanner)
            cells = int(found.sum())
            filled = fixed.height - fixed.get_column(name).null_count()
            whole = whole_column_redacted(cells, filled, settings)
            ctx.columns[name].residual_preview = {"cells": cells, "whole_column": whole}
            with_hits += cells > 0
            ctx.lineage.emit(
                step=self.name,
                operation=OP_COLUMN,
                column=name,
                parameters={
                    "scanned": True,
                    "cells": cells,
                    "whole_column": whole,
                    "redact_column_share": settings.redact_column_share,
                    "scanner": scanner.name,
                },
                rows_affected=0,
            )
        ctx.lineage.emit(
            step=self.name,
            operation=OP_SUMMARY,
            parameters={
                "columns": fixed.width,
                "columns_scanned": scanned,
                "columns_with_hits": with_hits,
            },
        )
        log_event(LogEvent.RESIDUAL_PREVIEWED, level=logging.INFO, columns_with_hits=with_hits)
        return ctx
