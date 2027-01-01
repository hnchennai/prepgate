# SPDX-License-Identifier: Apache-2.0
from pathlib import Path

import polars as pl

from helpers import make_context
from prepgate_engine.context import ColumnMeta, Phase
from prepgate_engine.run_inputs import RunInputs

# Slice 2a-i added these fields. Each has a default that claims nothing.
NEW_IN_2A = {
    "leakage_basis": None,
    "protected": False,
    "position": None,
    "role_suggestion": None,
    "unit_hint": None,
    "pii_cleared": False,
    # Slice 3a-1 added these. Each has a default that claims nothing.
    "pii_basis": [],
    "needs_review": False,
    "pii_stats": {},
    "suggested_action": None,
    "pii_flags": [],
    # Slice 3a-2: what Apply records per column.
    "action_source": None,
    "keep_reason": None,
    "mask_stats": {},
    "fixes": [],
    "unit": None,
    "masked_as": None,
    "date_format": None,
    "cells_unparsed": None,
    # Slice 3b-1: what a person typed about the column, and the residual scan's preview.
    "description": None,
    "residual_preview": None,
    # Fix round 1 of 3a-2: every column carries the fingerprint of its Inspect (the
    # upload and the config), so a reviewed file from another can be refused. Not a
    # ColumnMeta field: written from the context. No ingest ran here, so it is null.
    "inspect_fingerprint": None,
}


def test_context_starts_with_no_frame_and_no_columns(tmp_path: Path) -> None:
    ctx = make_context(tmp_path)
    assert ctx.frame is None
    assert ctx.columns == {}
    assert ctx.phase is Phase.INSPECT
    assert Phase("apply") is Phase.APPLY


def test_columns_serialise_for_columns_json(tmp_path: Path) -> None:
    ctx = make_context(tmp_path)
    ctx.columns["pan"] = ColumnMeta(type="String", role="identifier", pii_class="pan")
    ctx.columns["converted_flag"] = ColumnMeta(type="Boolean", outcome=True)
    assert ctx.columns_json() == {
        "pan": {
            "type": "String",
            "role": "identifier",
            "pii_class": "pan",
            "masking_action": None,
            "quality_flags": [],
            "outcome": False,
            "leakage_suspect": False,
            **NEW_IN_2A,
        },
        "converted_flag": {
            "type": "Boolean",
            "role": None,
            "pii_class": None,
            "masking_action": None,
            "quality_flags": [],
            "outcome": True,
            "leakage_suspect": False,
            **NEW_IN_2A,
        },
    }


def test_repr_of_the_context_never_shows_the_frame(tmp_path: Path) -> None:
    ctx = make_context(tmp_path)
    ctx.frame = pl.DataFrame({"pan": ["MARKER-CELL-VALUE"]})
    assert "MARKER-CELL-VALUE" not in repr(ctx)
    assert "MARKER-CELL-VALUE" not in str(ctx)


def test_repr_of_the_context_never_shows_scratch_or_what_a_person_typed(tmp_path: Path) -> None:
    ctx = make_context(tmp_path)
    ctx.scratch["cell_kind"] = pl.DataFrame({"pan": ["MARKER-IN-SCRATCH"]})
    ctx.run_inputs = RunInputs(owner="MARKER-OWNER-NAME", dataset_name="MARKER-DATASET")
    assert "MARKER" not in repr(ctx) and "MARKER" not in str(ctx)


def test_no_column_is_cleared_by_default() -> None:
    assert ColumnMeta().pii_cleared is False


def test_repr_of_a_column_never_shows_its_description() -> None:
    meta = ColumnMeta(description="MARKER-DESCRIPTION", keep_reason="MARKER-REASON")
    assert "MARKER" not in repr(meta) and "MARKER" not in str(meta)
