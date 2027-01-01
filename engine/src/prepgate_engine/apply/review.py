# SPDX-License-Identifier: Apache-2.0
"""The review step of Apply: hold detection to what Inspect recorded, then take in what
a person chose in the reviewed `columns.json`.

Order of work:
1. The inferred type and the suggested role of every column, as the profile step of
   Inspect wrote them. Apply has no profile step.
2. The class per column must be the class in the `columns.json` Inspect wrote. The file
   and the config are the same (the command line checked both), so a difference means
   the engine itself changed between the two phases. The run stops.
3. The confirmed roles, as in Inspect.
4. One masking plan per column (`pii.actions.build_plans`), and the keep reasons and
   descriptions checked once more. The command line ran the same checks before the run
   started.

Every change of column metadata is one lineage event that names the column. A keep
reason and a description (slice 3b-1, D60) are the only lineage parameters a person
typed. Each is trimmed, capped, free of control characters, scanned for IDs and free of
banned words, by one function (`pii.actions.typed_text_fault`).
"""

import logging

from prepgate_engine.context import PROTECTED_HEADER, Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.pii.actions import (
    CLASS_CONFIRMED,
    KEEP,
    SOURCE_FALLBACK,
    SOURCE_USER,
    ColumnPlan,
    build_plans,
    check_descriptions,
    check_keep_reasons,
    cleared_after_review,
    needs_review_after,
    typed,
    unsure_defaults,
)
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.pii.text_scanner import NativeScanner
from prepgate_engine.pii.tokens import load_masking_settings
from prepgate_engine.profile.facts import column_facts
from prepgate_engine.roles.reviewed import (
    ColumnChoice,
    apply_reviewed_roles,
    confirm_outcome_role,
)

STEP_NAME = "review"
MASK_PLANS = "mask_plans"  # key in ctx.scratch. Use `mask_plans(ctx)` to read
OP_ACTION_SET = "action_set"
OP_ROLES_CONFIRMED = "roles_confirmed"
OP_SUMMARY = "review_summary"
QUASI_GENDER = "quasi_gender"


def mask_plans(ctx: RunContext) -> list[ColumnPlan]:
    """The plans of this phase. An engine error when the review step has not run."""
    plans = ctx.scratch.get(MASK_PLANS)
    if not isinstance(plans, list):
        raise EngineError(ErrorCode.RAW_FILE_MISSING)
    return plans


class ReviewStep:
    name = STEP_NAME
    phase = Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        if ctx.frame is None:
            raise EngineError(ErrorCode.RAW_FILE_MISSING)
        review = ctx.apply_review
        names = ctx.frame.columns
        facts = column_facts(ctx)
        for index, name in enumerate(names):
            meta, role = ctx.columns[name], facts.roles[index]
            meta.type = facts.inferred[index].type
            meta.role_suggestion = role.suggestion
            meta.unit_hint = role.unit_hint
            meta.protected = (
                role.protected
                or meta.pii_class == QUASI_GENDER
                or PROTECTED_HEADER in meta.pii_flags
            )
            meta.leakage_suspect = role.leakage_suspect
            meta.leakage_basis = role.leakage_basis

        if review is not None:
            differing = sum(
                ctx.columns[name].pii_class != review.inspect_classes.get(name) for name in names
            ) + len(set(review.inspect_classes) - set(names))
            if differing:
                raise EngineError(ErrorCode.APPLY_DETECTION_CHANGED, columns=differing)

        reviewed = review.reviewed if review is not None else None
        if reviewed is not None and not reviewed.names <= set(names):
            raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
        ctx.reviewed = reviewed
        confirmed = apply_reviewed_roles(ctx)
        # The outcome column holds the outcome role, confirmed with no click (D61).
        outcome = confirm_outcome_role(ctx)
        ctx.lineage.emit(
            step=self.name,
            operation=OP_ROLES_CONFIRMED,
            parameters={
                "columns_reviewed": len(reviewed.names) if reviewed is not None else 0,
                "roles": confirmed,
                "no_role": len(reviewed.no_role) if reviewed is not None else 0,
                "outcome_role": outcome,
            },
        )

        recognisers = load_recognisers(ctx.config)
        settings = load_masking_settings(ctx.config)
        classes = {name: ctx.columns[name].pii_class for name in names}
        unsure = unsure_defaults(
            names,
            classes,
            {name: ctx.columns[name].pii_basis for name in names},
            {name: ctx.columns[name].needs_review for name in names},
            settings,
            {name: ctx.columns[name].type for name in names},
        )
        plans = build_plans(
            names,
            classes,
            {name: ctx.columns[name].suggested_action for name in names},
            reviewed,
            recognisers,
            unsure,
        )
        scanner = NativeScanner(recognisers)
        check_keep_reasons(plans, reviewed, settings, scanner)
        check_descriptions(plans, reviewed, settings, scanner)

        uncleared = 0
        for plan in plans:
            meta = ctx.columns[plan.name]
            choice = reviewed.choices.get(plan.name, ColumnChoice()) if reviewed else ColumnChoice()
            detected = meta.pii_class
            if plan.class_source == CLASS_CONFIRMED:
                meta.pii_class = plan.pii_class
                meta.pii_basis = [CLASS_CONFIRMED]
                meta.suggested_action = recognisers.of(plan.pii_class or "").suggested_action
            meta.needs_review = needs_review_after(meta.needs_review, choice, plan)
            cleared = cleared_after_review(meta.pii_cleared, choice, meta.pii_class)
            if meta.pii_cleared and not cleared:
                meta.pii_cleared = False
                uncleared += 1
            meta.masking_action = plan.action
            meta.action_source = plan.source
            meta.keep_reason = plan.reason if plan.action == KEEP else None
            meta.description = typed(choice.description)
            parameters: dict[str, int | bool | str | None] = {
                "pii_class": meta.pii_class,
                "class_source": plan.class_source,
                "detected_class": detected,
                "masking_action": plan.action,
                "action_source": plan.source,
                "cleared": meta.pii_cleared,
            }
            if meta.keep_reason is not None:
                parameters["keep_reason"] = meta.keep_reason
            if meta.description is not None:
                parameters["description"] = meta.description
            ctx.lineage.emit(
                step=self.name, operation=OP_ACTION_SET, column=plan.name, parameters=parameters
            )
        ctx.scratch[MASK_PLANS] = plans
        counts = {
            "columns": len(plans),
            "columns_masked": sum(plan.masks for plan in plans),
            "classes_confirmed": sum(plan.class_source == CLASS_CONFIRMED for plan in plans),
            "actions_chosen": sum(plan.source == SOURCE_USER for plan in plans),
            "actions_fallback": sum(plan.source == SOURCE_FALLBACK for plan in plans),
            "kept_with_reason": sum(plan.kept_with_reason for plan in plans),
            "uncleared": uncleared,
        }
        ctx.lineage.emit(step=self.name, operation=OP_SUMMARY, parameters=dict(counts))
        log_event(LogEvent.APPLY_REVIEWED, level=logging.INFO, **counts)
        return ctx
