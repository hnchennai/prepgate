# SPDX-License-Identifier: Apache-2.0
"""Reviewed columns: `run --columns <columns.json>` supplies the roles a person confirmed.

Criterion H of slice 2a-ii, decision 4. A check uses the confirmed role when one is
given, otherwise the high-band suggestion, otherwise it reports `not_run`. Each finding
says which basis it rests on. A file that is not what Inspect wrote is refused with a
fixed message, and nothing of it reaches an output.
"""

import json
from pathlib import Path

import pytest

from checks_helpers import tape
from helpers import REPO_CONFIG
from prepgate_engine import cli
from prepgate_engine.config import load_config
from prepgate_engine.errors import MESSAGES, EngineError, ErrorCode
from prepgate_engine.roles.reviewed import read_reviewed_columns
from prepgate_engine.settings import load_dictionary

DICTIONARY = load_dictionary(load_config(REPO_CONFIG))
HEADERS = ["loan_id", "start_dt", "end_dt", "sanctioned_amount", "group_cd", "bucket_days"]
TAPE = tape(
    HEADERS,
    [
        ["L001", "15-01-2026", "20-01-2026", "100000", "F", "0"],
        ["L002", "25-01-2026", "18-01-2026", "200000", "M", "30"],
        ["L003", "21-01-2026", "21-01-2026", "300000", "F", "-5"],
        ["L004", "22-01-2026", "", "50000", "M", "60"],
    ],
)
# Made up, and shaped so that a search of the outputs would find it.
PLANTED = "ZZ-PLANTED-NAME-0001"


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "tape.csv").write_bytes(TAPE)
    return tmp_path


def args(workdir: Path, out: str = "out", *extra: str, phase: str = "inspect") -> list[str]:
    base = [
        "run",
        *("--input", str(workdir / "in" / "tape.csv")),
        *("--out", str(workdir / out)),
        *("--config", str(REPO_CONFIG)),
        *("--phase", phase, "--workspace", "ws-reviewed"),
    ]
    return [*base, *(("--as-of", "2026-10-31") if phase == "inspect" else ()), *extra]


def reviewed(workdir: Path, roles: dict[str, object], name: str = "reviewed.json") -> Path:
    """The draft `columns.json` of a first Inspect, with roles filled in by a person."""
    draft_dir = workdir / "draft"
    if not draft_dir.exists():
        assert cli.main(args(workdir, "draft")) == 0
    draft = json.loads((draft_dir / "columns.json").read_text())
    for column, role in roles.items():
        draft[column]["role"] = role
    path = workdir / name
    path.write_text(json.dumps(draft), encoding="utf-8")
    return path


def findings(workdir: Path, out: str = "out") -> dict[str, list[dict]]:
    by_check: dict[str, list[dict]] = {}
    for item in json.loads((workdir / out / "findings.json").read_text())["findings"]:
        by_check.setdefault(item["check_id"], []).append(item)
    return by_check


def test_a_reviewed_columns_file_changes_which_checks_run_and_the_role_basis(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    path = reviewed(workdir, {"start_dt": "sanction_date", "end_dt": "disbursal_date"})
    before = findings(workdir, "draft")
    order = before["CON-001"][0]
    assert (order["status"], order["reason"], order["role_basis"]) == (
        "not_run",
        "role_not_mapped",
        None,
    )
    assert order["detail"] == {"missing_roles": ["sanction_date", "disbursal_date"]}
    assert before["UNQ-002"][0]["role_basis"] == "suggested", "the header says loan id"
    capfd.readouterr()

    assert cli.main(args(workdir, "out", "--columns", str(path))) == 0
    captured = capfd.readouterr()
    after = findings(workdir)
    order = after["CON-001"][0]
    assert (order["status"], order["count"], order["denominator"]) == ("ok", 1, 3)
    assert (order["columns"], order["roles"]) == (
        ["start_dt", "end_dt"],
        ["sanction_date", "disbursal_date"],
    )
    assert order["role_basis"] == "confirmed" and order["sample_rows"] == [3]
    assert [item["role_basis"] for item in after["TIM-002"]] == ["confirmed", "confirmed"]
    assert after["TIM-001"][0]["status"] == "ok" and before["TIM-001"][0]["status"] == "not_run"
    # A role that was only suggested is still used, and still says so.
    assert after["UNQ-002"][0]["role_basis"] == "suggested"

    columns = json.loads((workdir / "out" / "columns.json").read_text())
    assert (columns["start_dt"]["role"], columns["end_dt"]["role"]) == (
        "sanction_date",
        "disbursal_date",
    )
    assert columns["loan_id"]["role"] is None, "a suggestion is not a confirmation"
    document = json.loads((workdir / "out" / "findings.json").read_text())
    assert document["roles"]["findings_on_confirmed_roles"] > 0
    events = [
        json.loads(line) for line in (workdir / "out" / "lineage.jsonl").read_text().splitlines()
    ]
    confirmed = [event for event in events if event["operation"] == "roles_confirmed"]
    assert [(e["step"], e["column"], e["parameters"]) for e in confirmed] == [
        ("check", None, {"columns_reviewed": 6, "roles": 2, "no_role": 0})
    ]
    # The file names columns. A column name is header text, so no log line holds one.
    assert not [name for name in HEADERS if name in captured.err]
    assert cli.main(["verify-lineage", str(workdir / "out" / "lineage.jsonl")]) == 0


def test_a_confirmed_role_wins_over_the_suggestion_and_takes_the_role_from_it(
    workdir: Path,
) -> None:
    """`bucket_days` is confirmed as the loan id. The header that says loan id loses it."""
    path = reviewed(workdir, {"bucket_days": "loan_id", "group_cd": "gender"})
    assert cli.main(args(workdir, "out", "--columns", str(path))) == 0
    keys = findings(workdir)["UNQ-002"]
    assert [(item["column"], item["role_basis"]) for item in keys] == [("bucket_days", "confirmed")]
    columns = json.loads((workdir / "out" / "columns.json").read_text())
    assert columns["group_cd"]["protected"] is True, "the flag follows the confirmed role"
    draft = json.loads((workdir / "draft" / "columns.json").read_text())
    assert draft["group_cd"]["protected"] is False and draft["group_cd"]["role"] is None


def test_a_leakage_flag_follows_the_confirmed_role_and_the_outcome_meaning(workdir: Path) -> None:
    path = reviewed(workdir, {"bucket_days": "dpd"})
    outcome = ("--outcome", "group_cd", "--outcome-meaning", "defaulted")
    assert cli.main(args(workdir, "out", "--columns", str(path), *outcome)) == 0
    columns = json.loads((workdir / "out" / "columns.json").read_text())
    assert (columns["bucket_days"]["leakage_suspect"], columns["bucket_days"]["leakage_basis"]) == (
        True,
        "role_when_outcome",
    )
    negative = findings(workdir)["VAL-012"][0]
    assert (negative["count"], negative["denominator"], negative["role_basis"]) == (
        1,
        4,
        "confirmed",
    )
    assert findings(workdir)["VAL-030"][0]["role_basis"] == "run_input"


def test_the_draft_inspect_wrote_is_accepted_as_it_is_and_confirms_nothing(workdir: Path) -> None:
    path = reviewed(workdir, {})
    result = read_reviewed_columns(path.read_bytes(), DICTIONARY, 1000)
    assert result.roles == {} and result.names == frozenset(HEADERS)
    assert "loan_id" not in repr(result), "the record does not print column names"
    assert cli.main(args(workdir, "out", "--columns", str(path))) == 0
    assert (workdir / "out" / "findings.json").read_bytes() == (
        workdir / "draft" / "findings.json"
    ).read_bytes()


def test_role_none_rejects_the_suggestion_and_null_or_no_key_keeps_it(workdir: Path) -> None:
    """Fix round 1, S6. `"role": "none"` says: this column has no role, do not use the
    suggestion. `null`, or no `role` key at all, confirms nothing."""
    assert findings(workdir, "draft") if (workdir / "draft").exists() else True
    rejected = reviewed(workdir, {"loan_id": "none"}, "rejected.json")
    assert findings(workdir, "draft")["UNQ-002"][0]["role_basis"] == "suggested"
    assert cli.main(args(workdir, "out", "--columns", str(rejected))) == 0
    after = findings(workdir)
    keys = after["UNQ-002"][0]
    assert (keys["status"], keys["reason"], keys["detail"]) == (
        "not_run",
        "role_not_mapped",
        {"missing_roles": ["loan_id"]},
    )
    missing = next(item for item in after["CMP-001"] if item["column"] == "loan_id")
    assert (missing["role"], missing["role_basis"]) == (None, "confirmed")
    other = next(item for item in after["CMP-001"] if item["column"] == "sanctioned_amount")
    assert (other["role"], other["role_basis"]) == ("sanctioned_amount", "suggested")
    columns = json.loads((workdir / "out" / "columns.json").read_text())
    assert columns["loan_id"]["role"] == "none", "the choice is on record, and reads back"
    events = (workdir / "out" / "lineage.jsonl").read_text()
    assert '"columns_reviewed":6' in events and '"no_role":1' in events

    # The file Inspect just wrote is itself a valid reviewed file, with the same meaning.
    again = read_reviewed_columns((workdir / "out" / "columns.json").read_bytes(), DICTIONARY, 1000)
    assert (again.roles, again.no_role) == ({}, frozenset({"loan_id"}))

    # null and a missing key: nothing is confirmed, the suggestion is still used.
    for number, entry in enumerate(({"role": None}, {"type": "id"}, {})):
        path = workdir / f"kept-{number}.json"
        path.write_text(json.dumps({"loan_id": entry}))
        kept = read_reviewed_columns(path.read_bytes(), DICTIONARY, 1000)
        assert (kept.roles, kept.no_role) == ({}, frozenset())
        assert cli.main(args(workdir, f"kept-{number}", "--columns", str(path))) == 0
        assert findings(workdir, f"kept-{number}")["UNQ-002"][0]["role_basis"] == "suggested"


MALFORMED = {
    "not_json": b"{not json",
    "a_list": b'[{"role": null}]',
    "empty": b"{}",
    "entry_is_not_an_object": json.dumps({"loan_id": "loan_id"}).encode(),
    "unknown_key": json.dumps({"loan_id": {"role": None, PLANTED: 1}}).encode(),
    "role_not_in_the_dictionary": json.dumps({"loan_id": {"role": PLANTED}}).encode(),
    "role_is_a_number": json.dumps({"loan_id": {"role": 7}}).encode(),
    "one_role_for_two_columns": json.dumps(
        {"loan_id": {"role": "loan_id"}, "start_dt": {"role": "loan_id"}}
    ).encode(),
    "blank_column_name": json.dumps({"": {"role": None}}).encode(),
    "too_many_columns": json.dumps({f"c{n}": {"role": None} for n in range(1001)}).encode(),
    "too_large": b'{"loan_id": {"role": null}}' + b" " * (4 * 1024 * 1024),
    "nested_too_deep": b"[" * 100000,
}


@pytest.mark.parametrize("case", sorted(MALFORMED))
def test_a_malformed_reviewed_columns_file_is_refused_with_a_fixed_message(
    workdir: Path, capfd: pytest.CaptureFixture[str], case: str
) -> None:
    path = workdir / "reviewed.json"
    path.write_bytes(MALFORMED[case])
    assert cli.main(args(workdir, "out", "--columns", str(path))) == 1
    captured = capfd.readouterr()
    last = captured.err.splitlines()[-1]
    assert "[REVIEWED_COLUMNS_INVALID]" in last
    assert MESSAGES[ErrorCode.REVIEWED_COLUMNS_INVALID] in last
    assert not (workdir / "out").exists(), "refused before the run began"
    assert captured.out == "" and PLANTED not in captured.err


def test_a_reviewed_columns_file_that_is_not_there_is_refused(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(args(workdir, "out", "--columns", str(workdir / "nowhere.json"))) == 1
    assert "[REVIEWED_COLUMNS_INVALID]" in capfd.readouterr().err.splitlines()[-1]


def test_a_column_that_is_not_in_the_file_is_refused_and_nothing_is_stored(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    path = workdir / "reviewed.json"
    path.write_text(json.dumps({"loan_id": {"role": "loan_id"}, PLANTED: {"role": None}}))
    assert cli.main(args(workdir, "out", "--columns", str(path))) == 1
    captured = capfd.readouterr()
    assert "[REVIEWED_COLUMN_NOT_FOUND]" in captured.err.splitlines()[-1]
    assert captured.err.splitlines()[-1].endswith("Nothing was stored.")
    assert json.loads(captured.out) == {
        "status": "refused",
        "code": "REVIEWED_COLUMN_NOT_FOUND",
        "phase": "inspect",
    }
    assert not (workdir / "out").exists()
    assert PLANTED not in captured.out + captured.err
    # The same folder takes the next run.
    assert cli.main(args(workdir, "out")) == 0


def test_apply_takes_a_reviewed_columns_file_and_still_no_run_input(
    workdir: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Changed in slice 3a-2 (decision 12: `run --phase apply --columns <file>`). Until
    then Apply refused `--columns`. It still refuses every run input: Apply reads the
    file exactly as Inspect did."""
    path = reviewed(workdir, {})
    assert cli.main(args(workdir, "draft", "--as-of", "2026-10-31", phase="apply")) == 1
    assert "[RUN_INPUT_INVALID]" in capfd.readouterr().err.splitlines()[-1]
    assert cli.main(args(workdir, "draft", "--columns", str(path), phase="apply")) == 0
    assert (workdir / "draft" / "masked.csv").exists()


def test_the_reader_is_the_one_place_a_role_is_checked() -> None:
    def refused(data: object) -> bool:
        try:
            read_reviewed_columns(json.dumps(data).encode(), DICTIONARY, 10)
        except EngineError as error:
            return error.code is ErrorCode.REVIEWED_COLUMNS_INVALID
        return False

    # A role that several columns may hold can be given to several.
    two_names = {"a": {"role": "name"}, "b": {"role": "name"}}
    assert read_reviewed_columns(json.dumps(two_names).encode(), DICTIONARY, 10).roles == {
        "a": "name",
        "b": "name",
    }
    assert refused({"a": {"role": "dpd"}, "b": {"role": "dpd"}})
    assert refused({f"c{n}": {"role": None} for n in range(11)})
    assert refused({"x" * 257: {"role": None}})


def test_rejecting_a_suggestion_keeps_the_protected_and_leakage_flags(tmp_path: Path) -> None:
    """`"role": "none"` says the suggestion is wrong. It must not quietly take away a
    protected or leakage flag: a person who rejects a role has not said the column is safe."""
    headers = ["loan_id", "gender", "write_off_date", "sanctioned_amount"]
    rows = [[f"L{n:03d}", "F" if n % 2 else "M", "15-01-2026", str(100000 + n)] for n in range(12)]
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "tape.csv").write_bytes(tape(headers, rows))
    path = reviewed(tmp_path, {"gender": "none", "write_off_date": "none"})
    draft = json.loads((tmp_path / "draft" / "columns.json").read_text())
    assert draft["gender"]["protected"] is True, "precondition: the suggestion set the flag"
    assert draft["write_off_date"]["leakage_suspect"] is True, "precondition"
    assert cli.main(args(tmp_path, "out", "--columns", str(path))) == 0
    after = json.loads((tmp_path / "out" / "columns.json").read_text())
    assert (after["gender"]["role"], after["gender"]["protected"]) == ("none", True)
    assert after["write_off_date"]["role"] == "none"
    assert after["write_off_date"]["leakage_suspect"] is True
