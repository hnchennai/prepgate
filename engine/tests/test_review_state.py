# SPDX-License-Identifier: Apache-2.0
"""Slice 3b-1 fix round 1: the review body, read without the server. Synthetic data only."""

import json
from pathlib import Path

import pytest

from apply_helpers import inspect, set_key
from canary.sentinels import CANARY_FIXTURE
from helpers import REPO_CONFIG
from prepgate_engine.config import load_config
from prepgate_engine.pii.actions import MASKING_CLASSES, TEXT_CLASSES, residual_redacts
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.pii.text_scanner import NativeScanner
from prepgate_engine.pii.tokens import load_masking_settings
from prepgate_engine.review_state import (
    MAX_GET_BODY_BYTES,
    Recorded,
    read_draft,
    recorded_columns,
    review_body,
)
from prepgate_engine.roles.reviewed import read_reviewed_columns
from prepgate_engine.settings import load_dictionary, load_ingest_settings

CONFIG = load_config(REPO_CONFIG)
DICTIONARY = load_dictionary(CONFIG)
RECOGNISERS = load_recognisers(CONFIG)
SETTINGS = load_masking_settings(CONFIG)
SCANNER = NativeScanner(RECOGNISERS)
MAX_COLUMNS = load_ingest_settings(CONFIG).max_columns


@pytest.fixture(scope="module")
def canary_columns(tmp_path_factory: pytest.TempPathFactory) -> dict:
    with pytest.MonkeyPatch.context() as patch:
        set_key(patch)
        out = tmp_path_factory.mktemp("review-state") / "out"
        inspect(CANARY_FIXTURE, out)
    return json.loads((out / "columns.json").read_text(encoding="utf-8"))


def body_for(columns: dict, draft: list[dict]) -> dict:
    recorded = recorded_columns(json.dumps(columns).encode())
    saved = read_draft(
        json.dumps({"schema": 1, "columns": draft}).encode(),
        recorded,
        DICTIONARY,
        RECOGNISERS,
        SETTINGS,
        SCANNER,
    )
    assert saved.data is not None, saved.problems
    reviewed = read_reviewed_columns(saved.data, DICTIONARY, MAX_COLUMNS)
    return review_body(recorded, reviewed, DICTIONARY, RECOGNISERS, SETTINGS, SCANNER, None)


def test_summary_counts_what_apply_does(canary_columns: dict) -> None:
    """Items 6 and 11. `masked` counts the columns masked in place and the columns the
    residual rule redacts whole; `dropped` counts the dropped ones, apart."""
    columns = json.loads(json.dumps(canary_columns))
    loan = columns["loan_id"]["position"]
    amount = columns["loan_amount"]["position"]
    # Inspect's preview: the residual rule redacts loan_id whole, loan_amount cell by cell.
    columns["loan_id"]["residual_preview"] = {"cells": 30, "whole_column": True}
    columns["loan_amount"]["residual_preview"] = {"cells": 1, "whole_column": False}
    classed = [m["position"] for m in columns.values() if m["pii_class"] is not None]
    drop, keep = columns["email"]["position"], columns["mobile"]["position"]
    body = body_for(
        columns,
        [
            {"position": drop, "masking_action": "drop"},
            {"position": keep, "masking_action": "keep", "keep_reason": "Branch phones"},
        ],
    )
    summary = body["summary"]
    assert summary["dropped"] == 1
    assert summary["kept_with_reason"] == 1
    # Every classed column but the dropped and the kept one, plus loan_id redacted whole.
    assert summary["masked"] == len(classed) - 2 + 1
    shown = {c["position"]: c for c in body["columns"]}
    assert shown[loan]["residual"] == {"cells": 30, "whole_column": True}
    assert shown[amount]["residual"] == {"cells": 1, "whole_column": False}


def test_the_review_and_the_mask_step_share_the_skip_rule() -> None:
    """Item 7: one function says when the residual rule may redact a column."""
    import inspect as source

    from prepgate_engine import review_state
    from prepgate_engine.apply import mask

    assert "residual_redacts(" in source.getsource(review_state.review_body)
    assert "residual_redacts(" in source.getsource(mask.MaskStep.run)
    assert callable(residual_redacts)


def test_the_get_body_at_the_caps_is_under_its_stated_maximum() -> None:
    """Item 5. The largest body GET can send: the column cap, every column with the
    longest values the engine can show and two texts at the length cap in four-byte
    characters, every why code and a residual. Written into the contract and the ADR."""
    longest_class = max((*MASKING_CLASSES, *TEXT_CLASSES), key=len)
    longest_role = max((role.id for role in DICTIONARY.roles), key=len)
    count = MAX_COLUMNS
    columns = {
        f"c{n:04d}": {
            "position": n,
            "pii_class": "pan" if n % 2 else longest_class,
            "needs_review": True,
            "type": "free_text",
            "pii_cleared": False,
            "residual_preview": {"cells": 10**9, "whole_column": False},
            "role_suggestion": {"role": longest_role, "band": "medium"},
            "outcome": False,
            "inspect_fingerprint": "f" * 64,
        }
        for n in range(1, count + 1)
    }
    text = "\U0001f600" * SETTINGS.reason_max_chars
    recorded = Recorded(columns=columns, names=tuple(columns))
    document = {
        name: {
            "role": longest_role if n == 1 else "none",
            "pii_class": None,
            "masking_action": "keep",
            "keep_reason": text,
            "description": text,
            "pii_cleared": None,
            "inspect_fingerprint": "f" * 64,
        }
        for n, name in enumerate(columns, start=1)
    }
    data = json.dumps(document, ensure_ascii=False).encode("utf-8")
    reviewed = read_reviewed_columns(data, DICTIONARY, count)
    body = review_body(recorded, reviewed, DICTIONARY, RECOGNISERS, SETTINGS, SCANNER, None)
    assert all(c["keep_reason"] == text for c in body["columns"])
    size = len(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    print(f"MEASURED largest GET body at the caps: {size} bytes")
    assert size <= MAX_GET_BODY_BYTES
    assert MAX_GET_BODY_BYTES == 4 * 1024 * 1024


def test_a_reviewed_file_from_the_draft_is_what_the_reader_takes(
    canary_columns: dict, tmp_path: Path
) -> None:
    body = body_for(canary_columns, [])
    assert body["blocking"] == [] and body["outcome_position"] is None


# --- Slice 3b-2 fix round 1 ---


def _by_position(body: dict) -> dict[int, dict]:
    return {c["position"]: c for c in body["columns"]}


def _plain(columns: dict) -> str:
    """A column the review asks nothing about: no class, no flag, not protected."""
    body = _by_position(body_for(columns, []))
    for name, meta in columns.items():
        if body[meta["position"]]["why"] == [] and meta.get("type") != "free_text":
            return name
    raise AssertionError("the canary file has no plain column")


def test_a_choice_never_takes_a_column_out_of_needs_a_decision(canary_columns: dict) -> None:
    """Item 1 (3b-2). D65 settles `needs_review`, and a Drop clears `residual`. The column
    stays in "Needs a decision", so its choice can still be seen and undone."""
    columns = json.loads(json.dumps(canary_columns))
    flagged, residual = _plain(columns), None
    columns[flagged]["needs_review"] = True
    for name, meta in columns.items():
        if name != flagged and _by_position(body_for(columns, []))[meta["position"]]["why"] == []:
            residual = name
            break
    assert residual is not None
    columns[residual]["residual_preview"] = {"cells": 3, "whole_column": False}
    f, r = columns[flagged]["position"], columns[residual]["position"]
    before = _by_position(body_for(columns, []))
    assert (before[f]["why"], before[f]["group"]) == (["needs_review"], "decision")
    assert (before[r]["why"], before[r]["group"]) == (["residual"], "decision")
    choices = [
        {"position": f, "masking_action": "redact"},
        {"position": r, "masking_action": "drop"},
    ]
    after = _by_position(body_for(columns, choices))
    assert after[f]["why"] == [] and after[r]["why"] == [], "the choices settle both"
    assert after[f]["group"] == after[r]["group"] == "decision"


def test_a_class_given_adds_a_column_to_needs_a_decision(canary_columns: dict) -> None:
    """Item 1 (3b-2), the other direction: a choice can add a column to the group."""
    columns = json.loads(json.dumps(canary_columns))
    plain = columns[_plain(columns)]["position"]
    assert _by_position(body_for(columns, []))[plain]["group"] == "other"
    given = _by_position(body_for(columns, [{"position": plain, "pii_class": "name"}]))[plain]
    assert (given["group"], given["why"][0]) == ("decision", "pii")
    # A role alone adds nothing: the column stays in "Every other column".
    roled = _by_position(body_for(columns, [{"position": plain, "role": "branch"}]))[plain]
    assert roled["group"] == "other"


def test_class_choice_is_the_class_saved_in_the_review(canary_columns: dict) -> None:
    """Item 2 (3b-2). Confirming the detected class is a choice (D65), and GET shows it in
    `class_choice`: `class_source` stays `detected` for it."""
    columns = json.loads(json.dumps(canary_columns))
    detected = next(m for m in columns.values() if m.get("pii_class") in MASKING_CLASSES)
    place, cls = detected["position"], detected["pii_class"]
    other = next(c for c in sorted(MASKING_CLASSES) if c != cls)
    plain = columns[_plain(columns)]["position"]
    untouched = _by_position(body_for(columns, []))
    assert untouched[place]["class_choice"] is None and untouched[plain]["class_choice"] is None
    confirmed = _by_position(body_for(columns, [{"position": place, "pii_class": cls}]))[place]
    assert (confirmed["class_choice"], confirmed["class_source"]) == (cls, "detected")
    changed = _by_position(body_for(columns, [{"position": place, "pii_class": other}]))[place]
    assert (changed["class_choice"], changed["class_source"]) == (other, "confirmed")
    given = _by_position(body_for(columns, [{"position": plain, "pii_class": "name"}]))[plain]
    assert given["class_choice"] == "name"
