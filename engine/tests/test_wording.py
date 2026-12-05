# SPDX-License-Identifier: Apache-2.0
"""Fix round 1 of slice 5a, S7: a banned word typed by a person is refused at input.

The pack prints the dataset name, source system, owner, purpose, retention and keep
reasons as typed. Spec AC 21 says three words appear nowhere in the pack, so they are
refused where they come in: the run inputs and the reviewed file. The engine holds the
SHA-256 of each word, not the word: the banned-words test scans the engine's source.
This test holds the engine's list to the test's own, so there is one list.
"""

import hashlib
import json
from pathlib import Path

import pytest

from apply_helpers import WORKSPACE, inspect, set_key, write_tape
from canary.sentinels import CANARY_FIXTURE
from helpers import REPO_CONFIG
from prepgate_engine import cli
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError
from prepgate_engine.run_inputs import build_run_inputs
from prepgate_engine.settings import load_ingest_settings
from prepgate_engine.wording import BANNED_SHA256, holds_banned_word
from test_banned_words import BANNED, find_banned

WORDS = [word.capitalize() for word in BANNED]


def test_the_engines_list_is_the_banned_words_tests_list() -> None:
    assert (
        frozenset(hashlib.sha256(word.encode("ascii")).hexdigest() for word in BANNED)
        == BANNED_SHA256
    )


@pytest.mark.parametrize(
    "text",
    [
        "Fully " + WORDS[0] + " book",
        "non-" + BANNED[0],
        WORDS[1].upper() + " data",
        "is_" + BANNED[2],
        "<b>" + WORDS[2] + "</b>",
    ],
)
def test_the_engine_finds_what_the_test_finds(text: str) -> None:
    assert find_banned(text) and holds_banned_word(text)


@pytest.mark.parametrize(
    "text", ["Pre-flight check. Not a certification.", "compliance team", "certificate", ""]
)
def test_the_engine_leaves_other_words_alone(text: str) -> None:
    assert not find_banned(text) and not holds_banned_word(text)


@pytest.mark.parametrize("key", ["dataset_name", "source_system", "owner", "purpose", "retention"])
def test_a_run_input_with_a_banned_word_is_refused(key: str) -> None:
    settings = load_ingest_settings(load_config(REPO_CONFIG))
    with pytest.raises(EngineError) as caught:
        build_run_inputs({key: "October book, " + WORDS[1]}, settings)
    assert caught.value.code == "RUN_INPUT_WORDING"
    assert build_run_inputs({key: "October book"}, settings)


def test_a_keep_reason_with_a_banned_word_is_refused_and_apply_does_not_start(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    set_key(monkeypatch)
    source = write_tape(tmp_path / "in", CANARY_FIXTURE.read_text(encoding="utf-8"), "c.csv")
    out = tmp_path / "out"
    inspect(source, out)
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    columns = json.loads((out / "columns.json").read_text())
    columns["customer_name"].update(masking_action="keep", keep_reason="Kept, " + BANNED[0])
    reviewed = tmp_path / "reviewed.json"
    reviewed.write_text(json.dumps(columns), encoding="utf-8")
    capfd.readouterr()
    arguments = [
        "run",
        *("--input", str(source), "--out", str(out), "--config", str(REPO_CONFIG)),
        *("--phase", "apply", "--workspace", WORKSPACE, "--columns", str(reviewed)),
    ]
    assert cli.main(arguments) == 1
    err = capfd.readouterr().err
    assert "[KEEP_REASON_WORDING]" in err and "column 2" in err
    assert not find_banned(err)
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before


# --- fix round 2, R1: format characters and full-width letters do not hide a word ---

SOFT_HYPHEN = BANNED[1][:5] + "­" + BANNED[1][5:]
ZERO_WIDTH = BANNED[0][:4] + "​" + BANNED[0][4:]
FULL_WIDTH = "".join(chr(ord(char) + 0xFEE0) for char in BANNED[2])


@pytest.mark.parametrize(
    ("typed", "code"),
    [
        (SOFT_HYPHEN, "RUN_INPUT_INVALID"),
        (ZERO_WIDTH, "RUN_INPUT_INVALID"),
        ("plain⁠words", "RUN_INPUT_INVALID"),
        (FULL_WIDTH, "RUN_INPUT_WORDING"),
    ],
)
@pytest.mark.parametrize("key", ["dataset_name", "source_system", "owner", "purpose", "retention"])
def test_r1_a_run_input_hiding_a_word_is_refused(key: str, typed: str, code: str) -> None:
    settings = load_ingest_settings(load_config(REPO_CONFIG))
    with pytest.raises(EngineError) as caught:
        build_run_inputs({key: "October book " + typed}, settings)
    assert caught.value.code == code


@pytest.mark.parametrize(
    ("typed", "code"),
    [
        (SOFT_HYPHEN, "KEEP_REASON_INVALID"),
        (ZERO_WIDTH, "KEEP_REASON_INVALID"),
        (FULL_WIDTH, "KEEP_REASON_WORDING"),
    ],
)
def test_r1_a_keep_reason_hiding_a_word_is_refused(
    typed: str,
    code: str,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_key(monkeypatch)
    source = write_tape(tmp_path / "in", CANARY_FIXTURE.read_text(encoding="utf-8"), "c.csv")
    out = tmp_path / "out"
    inspect(source, out)
    columns = json.loads((out / "columns.json").read_text())
    columns["customer_name"].update(masking_action="keep", keep_reason="Kept, " + typed)
    reviewed = tmp_path / "reviewed.json"
    reviewed.write_text(json.dumps(columns), encoding="utf-8")
    capfd.readouterr()
    arguments = [
        "run",
        *("--input", str(source), "--out", str(out), "--config", str(REPO_CONFIG)),
        *("--phase", "apply", "--workspace", WORKSPACE, "--columns", str(reviewed)),
    ]
    assert cli.main(arguments) == 1
    assert f"[{code}]" in capfd.readouterr().err
    assert not (out / "evidence_pack.pdf").exists()


# --- fix round 3: invisible marks inside a word do not hide it ---

CGJ = BANNED[1][:3] + "͏" + BANNED[1][3:]
VS1 = BANNED[0][:6] + "︀" + BANNED[0][6:]
MONGOLIAN_FVS = BANNED[2][:2] + "᠋" + BANNED[2][2:]
VS17 = BANNED[1][:2] + "\U000e0100" + BANNED[1][2:]
HANGUL_FILLER = BANNED[0][:5] + "ㅤ" + BANNED[0][5:]


@pytest.mark.parametrize("typed", [CGJ, VS1, MONGOLIAN_FVS, VS17, HANGUL_FILLER])
@pytest.mark.parametrize("key", ["dataset_name", "source_system", "owner", "purpose", "retention"])
def test_r4_a_run_input_hiding_a_word_with_an_invisible_mark_is_refused(
    key: str, typed: str
) -> None:
    settings = load_ingest_settings(load_config(REPO_CONFIG))
    with pytest.raises(EngineError) as caught:
        build_run_inputs({key: "October book " + typed}, settings)
    assert caught.value.code == "RUN_INPUT_WORDING"


@pytest.mark.parametrize(
    "text", ["Ramé Shāh", "Ramé Shāh", "राम कुमार", "சுரேஷ்", "Pune branch, क्षेत्र"]
)
def test_r4_genuine_accents_and_indic_text_are_accepted(text: str) -> None:
    settings = load_ingest_settings(load_config(REPO_CONFIG))
    assert build_run_inputs({"owner": text}, settings).owner == text
    assert not holds_banned_word(text)


@pytest.mark.parametrize("typed", [CGJ, VS1])
def test_r4_a_keep_reason_hiding_a_word_with_an_invisible_mark_is_refused(
    typed: str,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_key(monkeypatch)
    source = write_tape(tmp_path / "in", CANARY_FIXTURE.read_text(encoding="utf-8"), "c.csv")
    out = tmp_path / "out"
    inspect(source, out)
    columns = json.loads((out / "columns.json").read_text())
    columns["customer_name"].update(masking_action="keep", keep_reason="Kept, " + typed)
    reviewed = tmp_path / "reviewed.json"
    reviewed.write_text(json.dumps(columns), encoding="utf-8")
    capfd.readouterr()
    arguments = [
        "run",
        *("--input", str(source), "--out", str(out), "--config", str(REPO_CONFIG)),
        *("--phase", "apply", "--workspace", WORKSPACE, "--columns", str(reviewed)),
    ]
    assert cli.main(arguments) == 1
    assert "[KEEP_REASON_WORDING]" in capfd.readouterr().err
    assert not (out / "evidence_pack.pdf").exists()
