# SPDX-License-Identifier: Apache-2.0
"""Slice 3b-1: what the residual scan of Apply will redact, known after Inspect (D33, D63).

Inspect runs the safe fixes of Apply on a copy of the frame and scans every column the
way the mask step does. It records the hit cells per column and whether the mask step's
rule would redact the whole column. The review screen reads it. Counts only.
"""

import json
from pathlib import Path

import pytest

from apply_helpers import inspect, set_key, write_tape
from helpers import REPO_CONFIG
from prepgate_engine.config import load_config
from prepgate_engine.pii.actions import whole_column_redacted
from prepgate_engine.pii.tokens import load_masking_settings

SETTINGS = load_masking_settings(load_config(REPO_CONFIG))
STRAY = "9000000033"
STRAY_TAPE = "loan_id,sanctioned_amount,tenure,product\n" + "".join(
    f"L-{n:04d},{STRAY if n == 17 else 1250000 + 1000 * (n % 13)},{12 + n % 5},{'PH'[n % 2]}L\n"
    for n in range(60)
)


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    set_key(monkeypatch)


@pytest.mark.parametrize(
    ("hits", "filled", "whole"),
    [(0, 100, False), (19, 100, False), (20, 100, True), (1, 0, True), (1, 5, True), (1, 6, False)],
)
def test_the_whole_column_rule(hits: int, filled: int, whole: bool) -> None:
    assert SETTINGS.redact_column_share == 0.2
    assert whole_column_redacted(hits, filled, SETTINGS) is whole


def test_inspect_records_the_residual_preview_per_column_with_a_lineage_event(
    tmp_path: Path,
) -> None:
    source = write_tape(tmp_path / "in", STRAY_TAPE)
    out = tmp_path / "out"
    inspect(source, out)
    columns = json.loads((out / "columns.json").read_text(encoding="utf-8"))
    assert columns["sanctioned_amount"]["residual_preview"] == {"cells": 1, "whole_column": False}
    for name in ("loan_id", "tenure", "product"):
        assert columns[name]["residual_preview"] == {"cells": 0, "whole_column": False}, name
    lines = (out / "lineage.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in lines]
    preview = [e for e in events if e["step"] == "residual_preview"]
    assert sorted(e["column"] for e in preview if e["column"]) == sorted(columns)
    amount = next(e for e in preview if e["column"] == "sanctioned_amount")
    assert amount["parameters"] == {
        "scanned": True,
        "cells": 1,
        "whole_column": False,
        "redact_column_share": 0.2,
        "scanner": "native/v1",
    }
    assert STRAY not in "\n".join(lines)
    summary = next(e for e in preview if e["column"] is None)
    assert summary["parameters"]["columns_with_hits"] == 1
    assert summary["parameters"]["columns_scanned"] == 4
    # The preview runs the fixes on a copy: Inspect changes no column's fixes or cells.
    assert all(meta["fixes"] == [] for meta in columns.values())


MASKED_TAPE = "loan_id,mobile_no,notes,sanctioned_amount\n" + "".join(
    f"L-{n:04d},{9000000000 + 7919 * n},call {9100000000 + n} pls,{STRAY if n == 3 else 1250000}\n"
    for n in range(60)
)


def test_a_column_masked_whole_whatever_the_review_is_not_scanned(tmp_path: Path) -> None:
    """A column of a masking or text class is masked whole or kept with a reason, whatever
    a person chooses, so the scan cannot touch it and the preview skips it (null)."""
    source = write_tape(tmp_path / "in", MASKED_TAPE)
    out = tmp_path / "out"
    inspect(source, out)
    columns = json.loads((out / "columns.json").read_text(encoding="utf-8"))
    assert (columns["mobile_no"]["pii_class"], columns["notes"]["pii_class"]) == (
        "mobile",
        "free_text",
    )
    assert columns["mobile_no"]["residual_preview"] is None
    assert columns["notes"]["residual_preview"] is None
    assert columns["sanctioned_amount"]["residual_preview"] == {"cells": 1, "whole_column": False}
    assert columns["loan_id"]["residual_preview"] == {"cells": 0, "whole_column": False}
    events = [json.loads(line) for line in (out / "lineage.jsonl").read_text().splitlines()]
    skipped = [
        e["column"]
        for e in events
        if e["step"] == "residual_preview" and e["parameters"] == {"scanned": False}
    ]
    assert sorted(skipped) == ["mobile_no", "notes"]


@pytest.mark.parametrize(
    ("pii_class", "unsure_action", "reachable"),
    [
        (None, None, True),
        ("quasi_gender", None, True),
        ("mobile", None, False),
        ("free_text", None, False),
        ("mixed", None, False),
        (None, "redact", False),
        # The config may make the unsure default keep: the scan can reach that column.
        (None, "keep", True),
    ],
)
def test_which_columns_the_residual_scan_can_reach(
    pii_class: str | None, unsure_action: str | None, reachable: bool
) -> None:
    from prepgate_engine.pii.actions import residual_reachable

    assert residual_reachable(pii_class, unsure_action) is reachable
