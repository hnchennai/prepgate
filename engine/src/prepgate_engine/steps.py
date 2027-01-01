# SPDX-License-Identifier: Apache-2.0
"""The steps and their order. This is the one place the order lives."""

from prepgate_engine.apply.checks import ApplyCheckStep
from prepgate_engine.apply.export import ExportStep
from prepgate_engine.apply.mask import MaskStep
from prepgate_engine.apply.residual_preview import ResidualPreviewStep
from prepgate_engine.apply.review import ReviewStep
from prepgate_engine.apply.standardise import StandardiseStep
from prepgate_engine.checks.engine import Stage
from prepgate_engine.checks.step import CheckStep
from prepgate_engine.context import Phase
from prepgate_engine.ingest.step import IngestStep
from prepgate_engine.pack.step import PackStep
from prepgate_engine.pii.step import DetectPiiStep
from prepgate_engine.pipeline import Pipeline
from prepgate_engine.profile.step import ProfileStep
from prepgate_engine.raw_file import RawFileStep
from prepgate_engine.readiness.step import ScoreStep


def default_pipeline() -> Pipeline:
    """Spec order: ingest, detect_pii, profile, check, standardise, mask, score, pack, export.

    Inspect runs ingest, detect_pii, profile, check and residual_preview: the safe fixes
    and the residual scan of Apply run on a copy, so the review screen can say what the
    scan will redact (slice 3b-1). Nothing of the run changes. Apply starts with ingest again:
    the engine keeps no working copy of raw values between phases, so Apply reads the raw
    file itself, and detects again so the classes belong to the frame in memory.

    Apply: ingest, detect_pii, review (detection held to Inspect, the reviewed choices
    taken in), check before the fixes, standardise, check after the fixes, mask, export,
    score. Both check runs come before the mask step: the collections use case is scored
    on contact fields before masking. Score runs last: it reads the files export wrote
    (the final columns.json) and never the frame. Then `raw_file` keeps or deletes the
    raw input (slice 5a): nothing after it reads the raw file. The pack comes last and reads
    the bundle files and the lineage log only. The manifest, written after it, covers it.

    Later slices add their step to this list. A step that belongs after another one
    can also be plugged in with `Pipeline.insert_after`, for example `model` after `mask`.
    """
    return Pipeline(
        [
            IngestStep(Phase.INSPECT),
            DetectPiiStep(),
            ProfileStep(),
            CheckStep(),
            ResidualPreviewStep(),
            IngestStep(Phase.APPLY),
            DetectPiiStep(phase=Phase.APPLY),
            ReviewStep(),
            ApplyCheckStep(Stage.BEFORE),
            StandardiseStep(),
            ApplyCheckStep(Stage.AFTER),
            MaskStep(),
            ExportStep(),
            ScoreStep(),
            RawFileStep(),
            PackStep(),
        ]
    )
