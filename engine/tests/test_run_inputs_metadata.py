# SPDX-License-Identifier: Apache-2.0
"""Slice 5a, decision 2 (4): optional run inputs for the pack's dataset metadata.

Spec section 9, item 4 (RBI draft para 48): source system, purpose, owner, retention. The
run inputs had no field for purpose or retention. They are optional, length-capped, free
of control characters and never logged, the same rules as the other free text.
"""

import json
from pathlib import Path

import pytest

from helpers import REPO_CONFIG
from prepgate_engine import cli
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError
from prepgate_engine.run_inputs import build_run_inputs, read_run_inputs, run_inputs_bytes
from prepgate_engine.settings import load_ingest_settings

TAPE = b"loan_id,amount\nL-1,100\nL-2,250\nL-3,75\n"
PURPOSE = "MARKER-PURPOSE Train a model of early default"
RETENTION = "MARKER-RETENTION Seven years after closure"


def settings():
    return load_ingest_settings(load_config(REPO_CONFIG))


def test_purpose_and_retention_are_taken_trimmed_and_written() -> None:
    inputs = build_run_inputs({"purpose": f"  {PURPOSE} ", "retention": RETENTION}, settings())
    assert (inputs.purpose, inputs.retention) == (PURPOSE, RETENTION)
    saved = json.loads(run_inputs_bytes(inputs))
    assert (saved["purpose"], saved["retention"]) == (PURPOSE, RETENTION)
    assert read_run_inputs(run_inputs_bytes(inputs), settings()) == inputs


def test_absent_purpose_and_retention_are_null() -> None:
    inputs = build_run_inputs({}, settings())
    assert (inputs.purpose, inputs.retention) == (None, None)
    saved = json.loads(run_inputs_bytes(inputs))
    assert saved["purpose"] is None and saved["retention"] is None


@pytest.mark.parametrize("key", ["purpose", "retention"])
@pytest.mark.parametrize("value", ["x" * 121, "two\nlines", "tab\there", 7, ["a"]])
def test_too_long_control_characters_and_non_text_are_refused(key: str, value: object) -> None:
    with pytest.raises(EngineError) as caught:
        build_run_inputs({key: value}, settings())
    assert caught.value.code == "RUN_INPUT_INVALID"


def test_the_flags_reach_run_inputs_json_and_nothing_else(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "tape.csv").write_bytes(TAPE)
    out = tmp_path / "out"
    arguments = [
        "run",
        *("--input", str(tmp_path / "in" / "tape.csv"), "--out", str(out)),
        *("--config", str(REPO_CONFIG), "--phase", "inspect", "--workspace", "ws-test"),
        *("--as-of", "2026-10-31", "--purpose", PURPOSE, "--retention", RETENTION),
    ]
    assert cli.main(arguments) == 0
    captured = capfd.readouterr()
    saved = json.loads((out / "run_inputs.json").read_text())
    assert (saved["purpose"], saved["retention"]) == (PURPOSE, RETENTION)
    elsewhere = captured.out + captured.err
    elsewhere += "".join(p.read_text() for p in out.iterdir() if p.name != "run_inputs.json")
    assert "MARKER-PURPOSE" not in elsewhere and "MARKER-RETENTION" not in elsewhere


def test_apply_takes_no_purpose_or_retention(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "tape.csv").write_bytes(TAPE)
    base = [
        "run",
        *("--input", str(tmp_path / "in" / "tape.csv"), "--out", str(tmp_path / "out")),
        *("--config", str(REPO_CONFIG), "--workspace", "ws-test"),
    ]
    assert cli.main([*base, "--phase", "inspect", "--as-of", "2026-10-31"]) == 0
    assert cli.main([*base, "--phase", "apply", "--purpose", PURPOSE]) == 1
    assert "[RUN_INPUT_INVALID]" in capfd.readouterr().err


def test_a_run_can_say_its_data_is_synthetic_and_says_nothing_by_default() -> None:
    """The pack prints a synthetic data notice when the run inputs say so."""
    assert build_run_inputs({}, settings()).synthetic is False
    inputs = build_run_inputs({"synthetic": True}, settings())
    assert inputs.synthetic is True
    assert json.loads(run_inputs_bytes(inputs))["synthetic"] is True
    for value in ("yes", 1, None):
        with pytest.raises(EngineError):
            build_run_inputs({"synthetic": value}, settings())


def test_the_synthetic_flag_reaches_run_inputs_json(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "tape.csv").write_bytes(TAPE)
    out = tmp_path / "out"
    arguments = [
        "run",
        *("--input", str(tmp_path / "in" / "tape.csv"), "--out", str(out)),
        *("--config", str(REPO_CONFIG), "--phase", "inspect", "--workspace", "ws-test"),
        *("--as-of", "2026-10-31", "--synthetic"),
    ]
    assert cli.main(arguments) == 0
    assert json.loads((out / "run_inputs.json").read_text())["synthetic"] is True
