# SPDX-License-Identifier: Apache-2.0
"""Slice 3b-1: a description per column (spec D39, D60). Synthetic data only.

A description is optional typed text. It is held to exactly the keep reason's rules
(trimmed, the same length cap, no control or format character, no ID, no banned word),
by the same function. Apply's review step writes it to `columns.json` and to the
column's `action_set` lineage event. The RAG gate `roles_or_descriptions` counts a
column with one, and pack section 3 prints it beside the column.
"""

import json
from pathlib import Path

import pytest

from apply_helpers import Done, apply, inspect, run_both, set_key, write_tape
from canary.sentinels import CANARY_FIXTURE, SENTINELS, find_sentinels
from helpers import REPO_CONFIG, config_with
from pack_helpers import pages, section
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.pii.actions import TextFault, typed_text_fault
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.pii.text_scanner import NativeScanner
from prepgate_engine.pii.tokens import load_masking_settings
from prepgate_engine.readiness.config import load_use_case
from prepgate_engine.roles.reviewed import read_reviewed_columns
from prepgate_engine.settings import load_dictionary
from test_banned_words import BANNED

CONFIG = load_config(REPO_CONFIG)
DESCRIPTION = "Branch code of the lending office"


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    set_key(monkeypatch)


def canary(tmp_path: Path) -> Path:
    return write_tape(tmp_path / "in", CANARY_FIXTURE.read_text(encoding="utf-8"), "canary.csv")


def snapshot(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def last_error(done: Done) -> str:
    return done.stderr.splitlines()[-1]


# --- One rule for typed text, shared by the keep reason and the description ---

LIMIT = load_masking_settings(CONFIG).reason_max_chars
SCANNER = NativeScanner(load_recognisers(CONFIG))


@pytest.mark.parametrize(
    ("text", "fault"),
    [
        ("Branch staff, not customers", None),
        ("x" * LIMIT, None),
        ("x" * (LIMIT + 1), TextFault.INVALID),
        ("line one\nline two", TextFault.INVALID),
        ("soft\u00adhyphen", TextFault.INVALID),
        (f"call {SENTINELS['mobile']}", TextFault.HAS_ID),
        (f"PAN {SENTINELS['pan_spaced']}", TextFault.HAS_ID),
        (f"mail {SENTINELS['email']}", TextFault.HAS_ID),
        ("Kept, " + BANNED[0], TextFault.WORDING),
    ],
)
def test_one_function_judges_typed_text(text: str, fault: TextFault | None) -> None:
    assert typed_text_fault(text, LIMIT, SCANNER) is fault


def test_the_reader_takes_a_description_and_refuses_one_that_is_not_text() -> None:
    dictionary = load_dictionary(CONFIG)
    good = {"a": {"description": DESCRIPTION}, "b": {"description": None}}
    reviewed = read_reviewed_columns(json.dumps(good).encode(), dictionary, 10)
    assert reviewed.choices["a"].description == DESCRIPTION
    assert reviewed.choices["b"].description is None
    assert DESCRIPTION not in repr(reviewed.choices["a"]), "typed text is never printed"
    with pytest.raises(EngineError) as caught:
        read_reviewed_columns(json.dumps({"a": {"description": 17}}).encode(), dictionary, 10)
    assert caught.value.code is ErrorCode.REVIEWED_COLUMNS_INVALID


# --- Apply writes it to columns.json and to the column's action_set event ---


def test_apply_writes_a_description_to_columns_json_and_its_action_set_event(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    def describe(columns: dict[str, dict]) -> None:
        columns["loan_amount"]["description"] = f"  {DESCRIPTION}  "

    done = run_both(canary(tmp_path), tmp_path, capfd, edit=describe)
    assert done.code == 0, last_error(done)
    assert done.columns["loan_amount"]["description"] == DESCRIPTION, "trimmed"
    assert all(
        meta["description"] is None for name, meta in done.columns.items() if name != "loan_amount"
    )
    events = [e for e in done.apply_events if e["operation"] == "action_set"]
    described = [e for e in events if "description" in e["parameters"]]
    assert [e["column"] for e in described] == ["loan_amount"]
    assert described[0]["parameters"]["description"] == DESCRIPTION
    assert DESCRIPTION not in done.stderr and DESCRIPTION not in done.stdout


@pytest.mark.parametrize(
    ("description", "code"),
    [
        ("x" * (LIMIT + 1), "DESCRIPTION_INVALID"),
        ("bell \x07 inside", "DESCRIPTION_INVALID"),
        (f"Owner said so, call {SENTINELS['mobile']}", "DESCRIPTION_HAS_PII"),
        (f"Same as {SENTINELS['aadhaar_valid_spaced']}", "DESCRIPTION_HAS_PII"),
        ("Amounts, " + BANNED[1], "DESCRIPTION_WORDING"),
    ],
)
def test_the_command_line_refuses_a_description_that_breaks_the_rules(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], description: str, code: str
) -> None:
    source, out = canary(tmp_path), tmp_path / "out"
    inspect(source, out)
    before = snapshot(out)

    def describe(columns: dict[str, dict]) -> None:
        columns["loan_amount"]["description"] = description

    done = apply(source, out, capfd, edit=describe)
    assert done.code == 1 and f"[{code}]" in last_error(done)
    assert "column 7" in last_error(done), "by position, never by name"
    assert "loan_amount" not in done.stderr
    assert snapshot(out) == before, "not one byte of the bundle changed"
    assert not find_sentinels([done.stdout, done.stderr])


def test_an_empty_description_is_no_description(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    def describe(columns: dict[str, dict]) -> None:
        columns["loan_amount"]["description"] = "   "

    done = run_both(canary(tmp_path), tmp_path, capfd, edit=describe)
    assert done.code == 0, last_error(done)
    assert done.columns["loan_amount"]["description"] is None


# --- The RAG roles gate counts a column with a description (D60) ---


def rag_gate(done: Done) -> dict:
    scores = done.json("scores.json")
    rag = next(item for item in scores["results"] if item["use_case"] == "rag_llm")
    return next(gate for gate in rag["gates"] if gate["id"] == "roles_or_descriptions")


def test_the_gate_config_has_the_switch_and_its_comment_is_true() -> None:
    gate = next(
        g for g in load_use_case(CONFIG, "rag_llm").gates if g.id == "roles_or_descriptions"
    )
    assert gate.params["description_counts"] is True
    text = (REPO_CONFIG / "readiness" / "rag_llm.yaml").read_text(encoding="utf-8")
    assert "has no description" not in text


def test_a_description_counts_for_the_rag_roles_gate_and_scores_stay_byte_identical(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source = canary(tmp_path)

    def describe_two(columns: dict[str, dict]) -> None:
        columns["loan_amount"]["description"] = DESCRIPTION
        columns["loan_id"].update(role="loan_id", description="The loan number")

    plain = run_both(source, tmp_path / "plain", capfd)
    first = run_both(source, tmp_path / "a", capfd, edit=describe_two)
    second = run_both(source, tmp_path / "b", capfd, edit=describe_two)
    assert plain.code == first.code == second.code == 0
    assert (first.out / "scores.json").read_bytes() == (second.out / "scores.json").read_bytes()
    before, after = rag_gate(plain), rag_gate(first)
    assert before["detail"]["described"] == 0
    # loan_id has a role and a description: it counts once, as a confirmed role.
    assert (after["detail"]["confirmed"], after["detail"]["described"]) == (1, 1)
    assert after["detail"]["columns"] == 12
    assert after["measured"] == pytest.approx(2 / 12, abs=1e-6)


def test_with_the_switch_off_a_description_does_not_count(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    config = config_with(
        tmp_path,
        {"readiness/rag_llm.yaml": [("description_counts: true", "description_counts: false")]},
    )

    def describe(columns: dict[str, dict]) -> None:
        columns["loan_amount"]["description"] = DESCRIPTION

    done = run_both(canary(tmp_path), tmp_path, capfd, edit=describe, config=config)
    assert done.code == 0, last_error(done)
    assert rag_gate(done)["detail"]["described"] == 0


# --- Pack section 3 prints the description beside its column, escaped ---


def test_pack_section_3_prints_a_description_escaped_and_nothing_when_there_is_none(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    typed = "Amounts in <b>rupees</b> & paise"

    def describe(columns: dict[str, dict]) -> None:
        columns["loan_amount"]["description"] = typed

    done = run_both(canary(tmp_path), tmp_path, capfd, edit=describe)
    assert done.code == 0, last_error(done)
    text = section(pages((done.out / "evidence_pack.pdf").read_bytes()), 3)
    assert typed in text, "printed as typed: the markup was escaped, not drawn"
    assert text.count(typed) == 1
    plain = run_both(canary(tmp_path / "p"), tmp_path / "p", capfd)
    assert typed not in section(pages((plain.out / "evidence_pack.pdf").read_bytes()), 3)


# --- The new codes: declared and worded like the KEEP_REASON_* codes ---


@pytest.mark.parametrize(
    ("keep", "described"),
    [
        (ErrorCode.KEEP_REASON_INVALID, ErrorCode.DESCRIPTION_INVALID),
        (ErrorCode.KEEP_REASON_HAS_PII, ErrorCode.DESCRIPTION_HAS_PII),
        (ErrorCode.KEEP_REASON_WORDING, ErrorCode.DESCRIPTION_WORDING),
    ],
)
def test_each_description_code_takes_the_keep_reason_codes_numbers(
    keep: ErrorCode, described: ErrorCode
) -> None:
    from prepgate_engine.errors import MESSAGES

    params = {"column_index": 7, "limit": LIMIT}
    assert set(_fields(MESSAGES[described])) == set(_fields(MESSAGES[keep]))
    text = EngineError(described, **params).message
    assert "column 7" in text and "description" in text and "{" not in text
    assert not any(word in text.lower() for word in BANNED)


def test_the_review_codes_are_fixed_sentences_with_no_numbers() -> None:
    from prepgate_engine.errors import FILE_REFUSALS, MESSAGES

    for code in (ErrorCode.REVIEW_INVALID, ErrorCode.REVIEW_INCOMPLETE):
        assert "{" not in MESSAGES[code] and MESSAGES[code].endswith(".")
        assert code not in FILE_REFUSALS, "not a refused file: the run goes on"
    assert "raw file was kept" in MESSAGES[ErrorCode.REVIEW_INCOMPLETE]


def _fields(message: str) -> list[str]:
    import string

    return [name for _, name, _, _ in string.Formatter().parse(message) if name]


# --- Fix round 1, item 3: the typed-text rule's gaps (synthetic numbers only) ---

_FILLERS = ("\u115f", "\u1160", "\u3164", "\uffa0")


@pytest.mark.parametrize(
    "text",
    [
        # Default-ignorable fillers render as nothing, as wording.py drops them.
        *(f"Ref 2345{f}6789{f}0123" for f in _FILLERS),
        *(f"ABCPE{f}1234F" for f in _FILLERS),
        # Any run of marks between digit groups is a separator.
        "Ref 2345|6789|0123",
        "Ref 2345*6789*0123",
        "Ref 2345#6789#0123",
        "Ref 2345 ~ 6789 ~ 0123",
        "Ref 2345 | 6789 | 0123",
        "Ref 98765|43210",
        "ID ABCPE|1234|F",
        # Cyrillic and Greek capitals that look like Latin letters, in a PAN.
        "PAN \u0410\u0412\u0421\u0420\u0415 1234 F",  # Cyrillic A B C P E
        "PAN \u0391\u0392\u0397\u03a1\u0395 1234 \u039a",  # Greek A B H P E, K
        "PAN ABCPE 1234 \u0405",  # Cyrillic S as the last letter
        # Small capital letters (fix round 2, item 3), in a PAN.
        "PAN \u1d00\u0299\u1d04\u1d18\u1d07 1234 \ua730",  # small caps A B C P E, F
        "PAN \u1d22\u1d22\u1d0b\u1d18\u0280 1234 \u029f",  # small caps Z Z K P R, L
        "PAN ABCPE 1234 \u0262",  # small capital G as the last letter
    ],
)
def test_each_way_round_the_id_rule_is_closed(text: str) -> None:
    from prepgate_engine.pii.actions import judge_typed_texts

    assert typed_text_fault(text, LIMIT, SCANNER) is TextFault.HAS_ID
    # The same through the batch a review takes (one scan copy for many texts).
    fresh = NativeScanner(load_recognisers(CONFIG))
    judge_typed_texts(["A plain note", text], LIMIT, fresh)
    assert typed_text_fault(text, LIMIT, fresh) is TextFault.HAS_ID
    assert typed_text_fault("A plain note", LIMIT, fresh) is None


@pytest.mark.parametrize(
    "text",
    [
        "Rs 1,250 | 30 days",
        "Grade A | B | C",
        "Tenure 12 * 3 months",
        "Код филиала",  # Cyrillic words, no ID shape
        "Κωδικός υποκαταστήματος",  # Greek words
        "Branch code, 4 letters",
    ],
)
def test_plain_text_still_passes_the_id_rule(text: str) -> None:
    assert typed_text_fault(text, LIMIT, SCANNER) is None


# --- Fix round 1, item 4: a text is scanned once per config ---


def test_the_same_text_is_scanned_once_per_scanner_and_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prepgate_engine.pii import actions

    calls: list[str] = []
    real = actions.reason_holds_id

    def counted(text: str, scanner, copy=None) -> bool:
        calls.append(text)
        return real(text, scanner, copy)

    monkeypatch.setattr(actions, "reason_holds_id", counted)
    text = "A plain note seen once, " + chr(0x41 + id(calls) % 26) * 3
    for _ in range(3):
        assert typed_text_fault(text, LIMIT, SCANNER) is None
    assert len(calls) == 1
    other = NativeScanner(load_recognisers(CONFIG))
    assert typed_text_fault(text, LIMIT, other) is None
    assert typed_text_fault(text, LIMIT - 1, SCANNER) is None
    assert len(calls) == 3, "another scanner or limit is checked again"
    # Many at once: one pass, then each is a look-up.
    from prepgate_engine.pii.actions import judge_typed_texts

    batch = [f"Batch note {chr(0x41 + n)}{chr(0x41 + id(calls) % 26)}" for n in range(5)]
    judge_typed_texts([*batch, None, "  "], LIMIT, SCANNER)
    assert len(calls) == 3 + 5
    assert all(typed_text_fault(text, LIMIT, SCANNER) is None for text in batch)
    assert len(calls) == 3 + 5
