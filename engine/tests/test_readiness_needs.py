# SPDX-License-Identifier: Apache-2.0
"""Slice 4b (spec D69): each gate carries one plain "what it needs" line in its readiness
config, key `needs`. The loader requires it and holds it to the same plain-text rule as a
gate's name. The web reads the lines from config by gate id; scores.json does not carry
them, so adding or editing a line changes no score.
"""

from pathlib import Path

import pytest
import yaml

from helpers import REPO_CONFIG, config_with
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.readiness.config import load_use_case
from test_banned_words import find_banned

USE_CASES = ("credit_model", "rag_llm", "collections_bot")
MAX_NEEDS = 160


def _gates_in_file(use_case: str) -> list[dict]:
    text = (REPO_CONFIG / "readiness" / f"{use_case}.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text)["gates"]


@pytest.mark.parametrize("use_case", USE_CASES)
def test_every_gate_in_the_repo_config_has_a_plain_needs_line(use_case: str) -> None:
    loaded = load_use_case(load_config(REPO_CONFIG), use_case)
    written = {item["id"]: item["needs"] for item in _gates_in_file(use_case)}
    assert [gate.id for gate in loaded.gates] == list(written)
    for gate in loaded.gates:
        assert gate.needs == written[gate.id]
        assert 0 < len(gate.needs) <= MAX_NEEDS
        assert gate.needs.endswith("."), gate.id
        assert find_banned(gate.needs) == []
        assert "\u2014" not in gate.needs


def test_a_gate_without_a_needs_line_is_refused(tmp_path: Path) -> None:
    edited = config_with(
        tmp_path,
        {
            "readiness/credit_model.yaml": [
                (
                    "    needs: An outcome column named at upload.\n",
                    "",
                )
            ]
        },
    )
    with pytest.raises(EngineError) as raised:
        load_use_case(load_config(edited), "credit_model")
    assert raised.value.code is ErrorCode.CONFIG_VALUE_INVALID


@pytest.mark.parametrize(
    "line",
    [
        '""',
        "Needs this; and that.",
        "Is this plain?",
        "[a, list]",
        "x" * (MAX_NEEDS + 1),
    ],
    ids=["empty", "semicolon", "question-mark", "list", "too-long"],
)
def test_a_needs_line_that_is_not_plain_text_is_refused(tmp_path: Path, line: str) -> None:
    edited = config_with(
        tmp_path,
        {
            "readiness/rag_llm.yaml": [
                (
                    "    needs: An action a person chose in the review for every free-text column."
                    " The default does not count.\n",
                    f"    needs: {line}\n",
                )
            ]
        },
    )
    with pytest.raises(EngineError) as raised:
        load_use_case(load_config(edited), "rag_llm")
    assert raised.value.code is ErrorCode.CONFIG_VALUE_INVALID


def test_control_an_edited_plain_needs_line_loads(tmp_path: Path) -> None:
    edited = config_with(
        tmp_path,
        {
            "readiness/collections_bot.yaml": [
                (
                    "    needs: A mapped DPD column with no negative cell.\n",
                    "    needs: A DPD column with no cell below zero.\n",
                )
            ]
        },
    )
    loaded = load_use_case(load_config(edited), "collections_bot")
    gate = next(gate for gate in loaded.gates if gate.id == "dpd_not_negative")
    assert gate.needs == "A DPD column with no cell below zero."
