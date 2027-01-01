# SPDX-License-Identifier: Apache-2.0
"""Slice 3b-1: the review routes of the engine server.

Contract: decisions D56 to D64. `GET` and `PUT /runs/{id}/review`,
and Apply refused while the saved review has a blocking choice. HTTP carries column
positions, never column names. Synthetic data only.
"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from apply_helpers import write_tape
from canary.sentinels import CANARY_FIXTURE, SENTINELS, assert_no_sentinels
from helpers import REPO_CONFIG
from prepgate_engine import cli, serve
from prepgate_engine.config import load_config
from prepgate_engine.errors import MESSAGES, ErrorCode
from prepgate_engine.roles.reviewed import made_for, read_reviewed_columns
from prepgate_engine.settings import load_dictionary
from serve_helpers import child_env, in_process, new_run, run_folder

INPUTS = {"as_of_date": "2026-10-31", "dataset_name": "Review tape", "synthetic": True}
COLUMN_KEYS = {
    "position",
    "group",
    "why",
    "detected_class",
    "pii_class",
    "class_source",
    # 3b-2 fix round 1, item 2: the class saved in the review.
    "class_choice",
    "cleared",
    "default_action",
    "masking_action",
    "action_source",
    "offered_actions",
    "needs_reason",
    "residual",
    "role_suggestion",
    "role",
    "keep_reason",
    "description",
    # Fix round 1, item 1: typed text that breaks the rules is never sent back.
    "keep_reason_withheld",
    "description_withheld",
}
BODY_KEYS = {"schema", "editable", "not_editable_because", "outcome_position", "columns"}
BODY_KEYS |= {"blocking", "summary"}
WHY_ORDER = ("pii", "needs_review", "free_text", "protected", "residual")
# Canary columns whose names are no role id, class or code: none may reach HTTP or a log.
NAMES = ("customer_name", "loan_amount", "collector_remarks", "aadhaar_no")
NAMES += ("bank_account_no", "ifsc_code", "residence_address")
# The canary columns detection flags "needs review".
NEEDS_REVIEW = ("pan", "aadhaar", "aadhaar_no", "bank_account_no")
LIMIT = timedelta(minutes=120)

# A stray mobile in an amount column, and twelve-digit loan numbers of which some pass the
# Aadhaar checksum by chance: the residual scan redacts those cells one by one (D33).
STRAY = "9000000033"
RESIDUAL_TAPE = "loan_account_no,sanctioned_amount,tenure,product\n" + "".join(
    f"{400000000000 + 7919 * n},{STRAY if n == 17 else 1250000 + 1000 * (n % 13)},"
    f"{12 + n % 5},{'PH'[n % 2]}L\n"
    for n in range(200)
)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


@pytest.fixture
def key_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in child_env().items():
        monkeypatch.setenv(name, value)


class Clock:
    def __init__(self) -> None:
        self.offset = timedelta(0)

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.offset


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def job(kind: str, state: str, finished: datetime | None = None) -> dict:
    moment = finished or datetime.now(UTC)
    return {
        "schema": 1,
        "job": kind,
        "state": state,
        "error_code": None,
        "started_at": stamp(moment),
        "finished_at": None if state == "running" else stamp(moment),
        "step": None,
        "rows": None,
        "pid": None,
    }


def write_job(home: Path, run_id: str, record: dict) -> None:
    (run_folder(home, run_id) / "job.json").write_text(json.dumps(record), encoding="utf-8")


def inspected(
    home: Path, tmp_path: Path, text: str | None = None, inputs: dict | None = None
) -> str:
    """A run whose Inspect finished: the real command line wrote its bundle."""
    source = (
        CANARY_FIXTURE
        if text is None
        else write_tape(tmp_path / f"in-{uuid.uuid4().hex[:6]}", text, "tape.csv")
    )
    run_id = new_run(home, source, inputs or INPUTS)
    folder = run_folder(home, run_id)
    raw = next((folder / "raw").iterdir())
    arguments = [
        "run",
        *("--input", str(raw), "--out", str(folder / "bundle"), "--config", str(REPO_CONFIG)),
        *("--phase", "inspect", "--workspace", "local", "--inputs", str(folder / "inputs.json")),
    ]
    assert cli.main(arguments) == 0
    write_job(home, run_id, job("inspect", "done"))
    return run_id


def inspect_columns(home: Path, run_id: str) -> dict[str, dict]:
    path = run_folder(home, run_id) / "bundle" / "columns.json"
    return json.loads(path.read_text(encoding="utf-8"))


def position_of(home: Path, run_id: str, name: str) -> int:
    return inspect_columns(home, run_id)[name]["position"]


def by_position(body: dict) -> dict[int, dict]:
    return {column["position"]: column for column in body["columns"]}


def put(client, run_id: str, columns: list[dict], schema: int = 1):
    body = json.dumps({"schema": schema, "columns": columns}).encode("utf-8")
    return client.request("PUT", f"/runs/{run_id}/review", body=body)


def entry(position: int, **fields: object) -> dict:
    base = {
        "position": position,
        "role": None,
        "pii_class": None,
        "masking_action": None,
        "keep_reason": None,
        "description": None,
        "pii_cleared": None,
    }
    base.update(fields)
    return base


def assert_refusal(reply, status: int, code: str) -> None:
    assert reply.status == status, reply.body
    assert set(reply.json) == {"error_code", "message"}
    assert reply.json["error_code"] == code
    assert serve.MESSAGES.get(reply.json["message"]) == code


# --- GET: only after a done Inspect ---


def test_get_review_needs_a_finished_inspect(home: Path) -> None:
    run_id = new_run(home, CANARY_FIXTURE, INPUTS)
    with in_process(home) as (client, _):
        assert_refusal(client.request("GET", f"/runs/{run_id}/review"), 409, "HTTP_CONFLICT")
        write_job(home, run_id, job("inspect", "failed"))
        assert_refusal(client.request("GET", f"/runs/{run_id}/review"), 409, "HTTP_CONFLICT")
        other = uuid.uuid4().hex
        assert_refusal(client.request("GET", f"/runs/{other}/review"), 404, "HTTP_NOT_FOUND")
        assert_refusal(client.request("POST", f"/runs/{run_id}/review"), 405, METHOD)


METHOD = "HTTP_METHOD_NOT_ALLOWED"


def test_get_review_after_inspect_has_the_contracts_shape_and_no_column_name(
    home: Path, tmp_path: Path
) -> None:
    run_id = inspected(home, tmp_path)
    recorded = inspect_columns(home, run_id)
    with in_process(home) as (client, _):
        reply = client.request("GET", f"/runs/{run_id}/review")
    assert reply.status == 200, reply.body
    body = reply.json
    assert set(body) == BODY_KEYS
    assert (body["schema"], body["editable"], body["not_editable_because"]) == (1, True, None)
    assert body["outcome_position"] is None, "the canary run names no outcome"
    assert [c["position"] for c in body["columns"]] == list(range(1, len(recorded) + 1))
    for column in body["columns"]:
        assert set(column) == COLUMN_KEYS
        # With no review, a column is in "Needs a decision" exactly when it has a why code.
        assert column["group"] == ("decision" if column["why"] else "other")
        assert column["class_choice"] is None
        assert list(column["why"]) == [code for code in WHY_ORDER if code in column["why"]]
        assert column["masking_action"] in column["offered_actions"]
        assert column["role"] is None and column["keep_reason"] is None
        assert column["description"] is None
        assert (column["keep_reason_withheld"], column["description_withheld"]) == (False, False)
    # Detection's answer, position by position.
    for name, meta in recorded.items():
        column = by_position(body)[meta["position"]]
        assert column["detected_class"] == meta["pii_class"]
        assert column["pii_class"] == meta["pii_class"]
        assert column["cleared"] is meta["pii_cleared"]
        # `pii`: a class, detected or given (contract), free text and mixed included.
        assert ("pii" in column["why"]) is (meta["pii_class"] is not None), name
    remarks = by_position(body)[recorded["collector_remarks"]["position"]]
    assert "free_text" in remarks["why"] and remarks["group"] == "decision"
    assert body["blocking"] == []
    summary = body["summary"]
    assert set(summary) == {"columns", "masked", "kept_with_reason", "dropped", "roles_confirmed"}
    assert summary["columns"] == len(recorded) and summary["roles_confirmed"] == 0
    for name in NAMES:
        assert name not in reply.body.decode("utf-8"), name


# --- PUT: the whole draft, checked, written by the engine ---


def test_put_saves_the_draft_and_answers_with_the_state_just_saved(
    home: Path, tmp_path: Path
) -> None:
    run_id = inspected(home, tmp_path)
    folder = run_folder(home, run_id)
    pan = position_of(home, run_id, "pan")
    amount = position_of(home, run_id, "loan_amount")
    loan = position_of(home, run_id, "loan_id")
    remarks = position_of(home, run_id, "collector_remarks")
    with in_process(home) as (client, _):
        reply = put(
            client,
            run_id,
            [
                entry(loan, role="loan_id", description="  The loan number  "),
                entry(pan, masking_action="keep", keep_reason="Firm PANs, not customers"),
                entry(amount, role="none", pii_class="name", pii_cleared=False),
                entry(remarks, masking_action="redact"),
            ],
        )
        assert reply.status == 200, reply.body
        again = client.request("GET", f"/runs/{run_id}/review")
    assert reply.json == again.json
    body = by_position(reply.json)
    assert (body[loan]["role"], body[loan]["description"]) == ("loan_id", "The loan number")
    assert (body[pan]["masking_action"], body[pan]["action_source"]) == ("keep", "user")
    assert body[pan]["keep_reason"] == "Firm PANs, not customers"
    assert body[pan]["needs_reason"] is True
    assert (body[amount]["pii_class"], body[amount]["class_source"]) == ("name", "confirmed")
    assert body[amount]["detected_class"] is None and body[amount]["cleared"] is False
    assert body[amount]["masking_action"] == "token" and "pii" in body[amount]["why"]
    assert body[amount]["role"] == "none"
    assert body[remarks]["masking_action"] == "redact"
    assert reply.json["blocking"] == []
    summary = reply.json["summary"]
    assert (summary["kept_with_reason"], summary["roles_confirmed"]) == (1, 1)

    # The file is the reviewed file the command line reads, made for this Inspect.
    data = (folder / "reviewed_columns.json").read_bytes()
    recorded = inspect_columns(home, run_id)
    dictionary = load_dictionary(load_config(REPO_CONFIG))
    reviewed = read_reviewed_columns(data, dictionary, 100)
    assert reviewed.names == set(recorded)
    assert reviewed.roles == {"loan_id": "loan_id"} and reviewed.no_role == {"loan_amount"}
    assert made_for(data, recorded["pan"]["inspect_fingerprint"])
    assert reviewed.choices["loan_id"].description == "The loan number"
    assert not list(folder.glob("*.tmp*")), "written beside, then renamed"


def test_put_lists_every_problem_and_writes_nothing(home: Path, tmp_path: Path) -> None:
    run_id = inspected(home, tmp_path)
    folder = run_folder(home, run_id)
    pan = position_of(home, run_id, "pan")
    amount = position_of(home, run_id, "loan_amount")
    loan = position_of(home, run_id, "loan_id")
    ifsc = position_of(home, run_id, "ifsc_code")
    mobile = position_of(home, run_id, "mobile")
    with in_process(home) as (client, _):
        assert put(client, run_id, [entry(loan, description="kept")]).status == 200
        before = (folder / "reviewed_columns.json").read_bytes()
        reply = put(
            client,
            run_id,
            [
                entry(99),
                entry(loan, role="not_a_role"),
                entry(amount, role="loan_id"),
                entry(ifsc, role="loan_id"),
                entry(pan, pii_class="passport", keep_reason="Firm PANs, call " + STRAY),
                entry(mobile, masking_action="partial", description="mail " + SENTINELS["email"]),
                entry(mobile, pii_cleared=True),
            ],
        )
    assert reply.status == 422, reply.body
    body = reply.json
    assert set(body) == {"error_code", "message", "problems"}
    assert body["error_code"] == "REVIEW_INVALID"
    assert body["message"] == MESSAGES[ErrorCode.REVIEW_INVALID]
    found = {(p["position"], p["field"], p["code"]) for p in body["problems"]}
    assert found >= {
        (99, "position", "REVIEW_INVALID"),
        (loan, "role", "REVIEW_INVALID"),
        (amount, "role", "REVIEW_INVALID"),
        (ifsc, "role", "REVIEW_INVALID"),
        (pan, "pii_class", "REVIEW_INVALID"),
        (pan, "keep_reason", "KEEP_REASON_HAS_PII"),
        (mobile, "position", "REVIEW_INVALID"),
    }
    assert body["problems"] == sorted(
        body["problems"], key=lambda p: (p["position"] is None, p["position"] or 0)
    )
    assert all(set(p) == {"position", "field", "code"} for p in body["problems"])
    assert (folder / "reviewed_columns.json").read_bytes() == before, "nothing written"
    assert STRAY not in reply.body.decode() and SENTINELS["email"] not in reply.body.decode()


@pytest.mark.parametrize(
    ("fields", "field", "code"),
    [
        ({"masking_action": "partial"}, "masking_action", "REVIEW_INVALID"),
        ({"masking_action": "shred"}, "masking_action", "REVIEW_INVALID"),
        ({"pii_cleared": True}, "pii_cleared", "REVIEW_INVALID"),
        ({"pii_class": "quasi_dob"}, "pii_class", "REVIEW_INVALID"),
        ({"description": "x" * 201}, "description", "DESCRIPTION_INVALID"),
        ({"description": "a\u200bb"}, "description", "DESCRIPTION_INVALID"),
        ({"description": "PAN " + SENTINELS["pan"]}, "description", "DESCRIPTION_HAS_PII"),
        ({"description": "Fully certified"}, "description", "DESCRIPTION_WORDING"),
        ({"keep_reason": "Fully certified"}, "keep_reason", "KEEP_REASON_WORDING"),
        ({"keep_reason": "x" * 201}, "keep_reason", "KEEP_REASON_INVALID"),
        ({"keep_reason": 17}, "keep_reason", "REVIEW_INVALID"),
        ({"role": 7}, "role", "REVIEW_INVALID"),
    ],
)
def test_put_refuses_each_kind_of_bad_field(
    home: Path, tmp_path: Path, fields: dict, field: str, code: str
) -> None:
    run_id = inspected(home, tmp_path)
    mobile = position_of(home, run_id, "mobile")
    with in_process(home) as (client, _):
        reply = put(client, run_id, [entry(mobile, **fields)])
    assert reply.status == 422, reply.body
    assert reply.json["problems"] == [{"position": mobile, "field": field, "code": code}]
    assert not (run_folder(home, run_id) / "reviewed_columns.json").exists()


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'{"schema": 2, "columns": []}',
        b'{"schema": 1}',
        b'{"schema": 1, "columns": {}}',
        b'{"schema": 1, "columns": [7]}',
        b'{"schema": 1, "columns": [{"position": 1, "colour": "red"}]}',
        b'{"schema": 1, "columns": [{"position": true}]}',
        b'{"schema": 1, "columns": [], "columns": []}',
        b'{"schema": 1, "columns": [], "extra": 1}',
    ],
)
def test_put_refuses_a_body_off_its_shape(home: Path, tmp_path: Path, body: bytes) -> None:
    run_id = inspected(home, tmp_path)
    with in_process(home) as (client, _):
        reply = client.request("PUT", f"/runs/{run_id}/review", body=body)
    assert reply.status == 422, reply.body
    assert reply.json["error_code"] == "REVIEW_INVALID" and reply.json["problems"]
    assert not (run_folder(home, run_id) / "reviewed_columns.json").exists()


def test_put_takes_a_body_over_the_old_cap_and_refuses_one_over_its_own(
    home: Path, tmp_path: Path
) -> None:
    run_id = inspected(home, tmp_path)
    count = len(inspect_columns(home, run_id))
    words = "Plain words about this column " * 6
    columns = [entry(n, description=words[:200].strip()) for n in range(1, count + 1)]
    with in_process(home) as (client, _):
        body = json.dumps({"schema": 1, "columns": columns}).encode()
        assert len(body) > serve.MAX_BODY_BYTES
        assert client.request("PUT", f"/runs/{run_id}/review", body=body).status == 200
        # Refused on its Content-Length, before a byte of it is read.
        over = serve.MAX_REVIEW_BODY_BYTES + 1
        head = (
            f"PUT /runs/{run_id}/review HTTP/1.1\r\nHost: 127.0.0.1:{client.port}\r\n"
            f"Content-Length: {over}\r\n\r\n"
        ).encode()
        raw = client.raw(head)
        assert raw.startswith(b"HTTP/1.0 413"), raw[:40]
        assert b'"HTTP_PAYLOAD_TOO_LARGE"' in raw
        # Other routes keep the old cap.
        reply = client.request("POST", f"/runs/{run_id}/cancel", body=b" " * 2048)
        assert_refusal(reply, 413, "HTTP_PAYLOAD_TOO_LARGE")


def test_a_column_left_out_of_the_draft_keeps_no_choice(home: Path, tmp_path: Path) -> None:
    run_id = inspected(home, tmp_path)
    pan = position_of(home, run_id, "pan")
    with in_process(home) as (client, _):
        assert put(client, run_id, [entry(pan, masking_action="redact")]).status == 200
        reply = put(client, run_id, [])
    assert reply.status == 200
    column = by_position(reply.json)[pan]
    assert (column["masking_action"], column["action_source"]) == (
        column["default_action"],
        "default",
    )


# --- A Keep with no reason is saved, blocks Apply, and the run stays reviewable ---


def test_a_keep_without_a_reason_is_saved_and_blocks_apply(home: Path, tmp_path: Path) -> None:
    run_id = inspected(home, tmp_path)
    folder = run_folder(home, run_id)
    pan = position_of(home, run_id, "pan")
    name = position_of(home, run_id, "customer_name")
    with in_process(home) as (client, _):
        reply = put(
            client, run_id, [entry(name, masking_action="keep"), entry(pan, masking_action="keep")]
        )
        assert reply.status == 200, reply.body
        assert reply.json["blocking"] == [
            {"position": min(pan, name), "code": "KEEP_NEEDS_REASON", "field": "keep_reason"},
            {"position": max(pan, name), "code": "KEEP_NEEDS_REASON", "field": "keep_reason"},
        ]
        before = (folder / "job.json").read_bytes()
        refused = client.request("POST", f"/runs/{run_id}/apply")
        assert refused.status == 409, refused.body
        assert refused.json == {
            "error_code": "REVIEW_INCOMPLETE",
            "message": MESSAGES[ErrorCode.REVIEW_INCOMPLETE],
        }
        assert (folder / "job.json").read_bytes() == before, "job.json not written"
        assert len(list((folder / "raw").iterdir())) == 1, "the raw file stays"
        again = client.request("GET", f"/runs/{run_id}/review")
        assert again.json["editable"] is True
        # Typed reasons clear the block.
        fixed = put(
            client,
            run_id,
            [
                entry(name, masking_action="keep", keep_reason="Branch staff"),
                entry(pan, masking_action="keep", keep_reason="Firm PANs"),
            ],
        )
        assert fixed.json["blocking"] == []


def test_apply_judges_the_bytes_it_hashed(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix round 2, item 1. Saves land between Apply's early judge and its lock: one
    after the early judge hashed a blocking review, one putting those same bytes back
    before the lock. The verdict the lock reuses must be the verdict on the bytes hashed,
    so Apply is refused and Inspect's columns are not copied aside."""
    run_id = inspected(home, tmp_path)
    folder = run_folder(home, run_id)
    saved = folder / "reviewed_columns.json"
    pan = position_of(home, run_id, "pan")
    with in_process(home) as (client, _):
        assert put(client, run_id, [entry(pan, masking_action="keep", keep_reason="Firm PANs")])
        fine = saved.read_bytes()
        assert put(client, run_id, [entry(pan, masking_action="keep")]).json["blocking"]
        blocks = saved.read_bytes()
        assert fine != blocks
        before = (folder / "job.json").read_bytes()
        recorded = serve.JobRunner._recorded
        landed: list[bytes] = []

        def a_save_lands(where: Path):
            # The bytes two saves wrote, in turn: the fine review, then the blocking one.
            if len(landed) < 2:
                landed.append(fine if not landed else blocks)
                saved.write_bytes(landed[-1])
            return recorded(where)

        monkeypatch.setattr(serve.JobRunner, "_recorded", staticmethod(a_save_lands))
        refused = client.request("POST", f"/runs/{run_id}/apply")
    assert landed == [fine, blocks], "both saves landed"
    assert refused.status == 409, refused.body
    assert refused.json == {
        "error_code": "REVIEW_INCOMPLETE",
        "message": MESSAGES[ErrorCode.REVIEW_INCOMPLETE],
    }
    assert (folder / "job.json").read_bytes() == before
    assert not (folder / "inspect_columns.json").exists()


# --- editable, and the 409s of a review that can no longer change ---


def test_an_expired_run_is_read_only(home: Path, tmp_path: Path) -> None:
    run_id = inspected(home, tmp_path)
    write_job(home, run_id, job("inspect", "done", datetime.now(UTC) - LIMIT * 2))
    with in_process(home) as (client, _):
        reply = client.request("GET", f"/runs/{run_id}/review")
        assert reply.status == 200, reply.body
        assert (reply.json["editable"], reply.json["not_editable_because"]) == (False, "expired")
        refused = put(client, run_id, [])
    assert refused.status == 409
    assert refused.json == {"error_code": "HTTP_CONFLICT", "message": serve.EXPIRED.message}


def test_a_running_job_and_a_busy_run_make_the_review_read_only(home: Path, tmp_path: Path) -> None:
    run_id = inspected(home, tmp_path)
    with in_process(home) as (client, runner):
        with runner._lock:
            runner._busy.add(run_id)
        reply = client.request("GET", f"/runs/{run_id}/review")
        assert (reply.json["editable"], reply.json["not_editable_because"]) == (False, "busy")
        assert_refusal(put(client, run_id, []), 409, "HTTP_CONFLICT")
        with runner._lock:
            runner._busy.discard(run_id)
            runner._orphans.add(run_id)
        reply = client.request("GET", f"/runs/{run_id}/review")
        assert reply.json["not_editable_because"] == "job_running"
        assert put(client, run_id, []).json["message"] == serve.JOB_RUNNING.message
        with runner._lock:
            runner._orphans.discard(run_id)
        assert put(client, run_id, []).status == 200


def test_saving_does_not_reset_the_idle_clock(home: Path, tmp_path: Path) -> None:
    clock = Clock()
    run_id = inspected(home, tmp_path)
    pan = position_of(home, run_id, "pan")
    with in_process(home, clock=clock) as (client, runner):
        clock.offset = LIMIT - timedelta(minutes=1)
        assert put(client, run_id, [entry(pan, masking_action="redact")]).status == 200
        clock.offset = LIMIT + timedelta(minutes=1)
        runner.sweep()
        assert (run_folder(home, run_id) / "expired.json").exists()
        reply = client.request("GET", f"/runs/{run_id}/review")
        assert reply.json["not_editable_because"] == "expired"
        assert by_position(reply.json)[pan]["masking_action"] == "redact", "still readable"


# --- What the review shows is what Apply then does (D33, D63) ---


def test_residual_and_actions_in_the_review_are_what_apply_then_does(
    home: Path, tmp_path: Path, key_env: None
) -> None:
    run_id = inspected(home, tmp_path, RESIDUAL_TAPE)
    folder = run_folder(home, run_id)
    loans = position_of(home, run_id, "loan_account_no")
    amount = position_of(home, run_id, "sanctioned_amount")
    with in_process(home) as (client, _):
        shown = client.request("GET", f"/runs/{run_id}/review").json
        assert shown["blocking"] == []
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        record = client.wait_for_job(run_id)
        assert (record["state"], record["error_code"]) == ("done", None)
        after = client.request("GET", f"/runs/{run_id}/review")
    applied = json.loads((folder / "bundle" / "columns.json").read_text(encoding="utf-8"))
    columns = by_position(shown)
    assert columns[amount]["residual"] == {"cells": 1, "whole_column": False}
    assert "residual" in columns[amount]["why"] and columns[amount]["group"] == "decision"
    assert columns[loans]["residual"]["cells"] > 0
    for name, meta in applied.items():
        column = columns[meta["position"]]
        stats = meta["mask_stats"]
        expected = None
        if stats.get("cells_redacted"):
            expected = {"cells": stats["cells_redacted"], "whole_column": False}
        elif meta["action_source"] == "residual_scan":
            expected = {"cells": stats["residual_pattern_cells"], "whole_column": True}
        assert column["residual"] == expected, name
        if meta["action_source"] != "residual_scan":
            assert (column["masking_action"], column["action_source"]) == (
                meta["masking_action"],
                meta["action_source"],
            ), name
    # After Apply the review is still served, read only, from what Inspect recorded.
    assert after.status == 200, after.body
    assert (after.json["editable"], after.json["not_editable_because"]) == (False, "applied")
    assert after.json["columns"] == shown["columns"]


def test_a_keep_with_a_reason_takes_a_column_out_of_the_residual_redaction(
    home: Path, tmp_path: Path, key_env: None
) -> None:
    run_id = inspected(home, tmp_path, RESIDUAL_TAPE)
    folder = run_folder(home, run_id)
    amount = position_of(home, run_id, "sanctioned_amount")
    with in_process(home) as (client, _):
        draft = [entry(amount, masking_action="keep", keep_reason="Checked by hand")]
        reply = put(client, run_id, draft)
        assert reply.status == 200, reply.body
        column = by_position(reply.json)[amount]
        assert column["residual"] is None and "residual" not in column["why"]
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        assert client.wait_for_job(run_id)["state"] == "done"
    applied = json.loads((folder / "bundle" / "columns.json").read_text(encoding="utf-8"))
    meta = applied["sanctioned_amount"]
    assert meta["masked_as"] == "none" and "cells_redacted" not in meta["mask_stats"]
    assert meta["mask_stats"]["residual_pattern_cells"] == 1


def test_a_description_saved_through_the_route_reaches_columns_json_and_lineage(
    home: Path, tmp_path: Path, key_env: None
) -> None:
    run_id = inspected(home, tmp_path)
    folder = run_folder(home, run_id)
    amount = position_of(home, run_id, "loan_amount")
    with in_process(home) as (client, _):
        assert put(client, run_id, [entry(amount, description="Rupees")]).status == 200
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        assert client.wait_for_job(run_id)["state"] == "done"
    applied = json.loads((folder / "bundle" / "columns.json").read_text(encoding="utf-8"))
    assert applied["loan_amount"]["description"] == "Rupees"
    lines = (folder / "bundle" / "lineage.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in lines]
    described = [e for e in events if e["parameters"].get("description") == "Rupees"]
    assert [(e["step"], e["operation"], e["column"]) for e in described] == [
        ("review", "action_set", "loan_amount")
    ]


# --- The log line, and no name or typed text anywhere but the file ---


def test_review_saved_and_refused_log_counts_only(
    home: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    from prepgate_engine.logging_setup import setup_logging

    setup_logging()
    run_id = inspected(home, tmp_path)
    pan = position_of(home, run_id, "pan")
    reason = "Firm PANs, not customers"
    capfd.readouterr()
    with in_process(home) as (client, _):
        client.request("GET", f"/runs/{run_id}/review")
        put(client, run_id, [entry(pan, masking_action="keep", keep_reason=reason)])
        put(client, run_id, [entry(pan, description="call " + SENTINELS["mobile"]), entry(99)])
        write_job(home, run_id, job("apply", "failed"))
        assert put(client, run_id, []).status == 409
    err = capfd.readouterr().err

    def lines(event: str) -> list[dict]:
        found = [json.loads(line) for line in err.splitlines() if f'"{event}"' in line]
        return [{k: v for k, v in x.items() if k not in ("ts", "level", "event")} for x in found]

    # Fix round 1, item 8: saved only once the file is written; a refusal is its own line.
    assert lines("review_saved") == [{"run_id": run_id, "columns": 1, "problems": 0}]
    assert lines("review_refused") == [
        {"run_id": run_id, "code": "REVIEW_INVALID", "columns": 2, "problems": 2},
        {"run_id": run_id, "code": "HTTP_CONFLICT", "not_editable_because": "applied"},
    ]
    assert reason not in err
    for name in NAMES:
        assert name not in err, name
    assert_no_sentinels([err])


# --- Fix round 1 ---

OUTCOME_TAPE = "loan_id,sanctioned_amount,tenure,converted_flag\n" + "".join(
    f"L-{n:04d},{1250000 + 1000 * (n % 13)},{12 + n % 5},{n % 2}\n" for n in range(60)
)
OUTCOME_INPUTS = {**INPUTS, "outcome_column": "converted_flag", "outcome_meaning": "converted"}
# Synthetic, shaped like an Aadhaar number and a PAN.
AADHAAR_LIKE = "2345 6789 0123"
PAN_LIKE = "ABCPE1234F"


def test_get_withholds_typed_text_that_breaks_the_rules(home: Path, tmp_path: Path) -> None:
    """Item 1. A reviewed file the engine did not write (or a config that changed) can hold
    text that breaks the rules. GET never sends it back: null, a withheld flag, and the
    code stays in `blocking`."""
    run_id = inspected(home, tmp_path)
    folder = run_folder(home, run_id)
    pan = position_of(home, run_id, "pan")
    loan = position_of(home, run_id, "loan_id")
    with in_process(home) as (client, _):
        draft = [
            entry(pan, masking_action="keep", keep_reason="REASON-SLOT"),
            entry(loan, description="DESCRIPTION-SLOT"),
        ]
        assert put(client, run_id, draft).status == 200
        path = folder / "reviewed_columns.json"
        text = path.read_text(encoding="utf-8")
        text = text.replace("REASON-SLOT", "Aadhaar " + AADHAAR_LIKE)
        text = text.replace("DESCRIPTION-SLOT", "PAN " + PAN_LIKE)
        path.write_text(text, encoding="utf-8")
        reply = client.request("GET", f"/runs/{run_id}/review")
    assert reply.status == 200, reply.body
    raw = reply.body.decode("utf-8")
    assert AADHAAR_LIKE not in raw and PAN_LIKE not in raw
    assert AADHAAR_LIKE.replace(" ", "") not in raw
    columns = by_position(reply.json)
    assert (columns[pan]["keep_reason"], columns[pan]["keep_reason_withheld"]) == (None, True)
    assert (columns[loan]["description"], columns[loan]["description_withheld"]) == (None, True)
    assert columns[pan]["description_withheld"] is False
    assert {(b["position"], b["field"], b["code"]) for b in reply.json["blocking"]} == {
        (pan, "keep_reason", "KEEP_REASON_HAS_PII"),
        (loan, "description", "DESCRIPTION_HAS_PII"),
    }


def test_the_outcome_role_is_fixed_and_a_note_is_allowed(home: Path, tmp_path: Path) -> None:
    """D61 as amended (fix round 2, decision A). The outcome column named at upload holds
    the outcome role, confirmed with no click. A person may add a description to it. Its
    class, action, keep reason and cleared flag may only be echoed as GET shows them. No
    other column may take the outcome role, and no column is offered it."""
    run_id = inspected(home, tmp_path, OUTCOME_TAPE, OUTCOME_INPUTS)
    outcome = position_of(home, run_id, "converted_flag")
    tenure = position_of(home, run_id, "tenure")
    with in_process(home) as (client, _):
        shown = client.request("GET", f"/runs/{run_id}/review").json
        # Item 11: outcome_position is set on a run with an outcome column.
        assert shown["outcome_position"] == outcome
        column = by_position(shown)[outcome]
        assert column["role"] == "outcome"
        assert shown["summary"]["roles_confirmed"] == 1
        # Detection suggests the outcome role here; that suggestion is never sent.
        assert inspect_columns(home, run_id)["converted_flag"]["role_suggestion"]["role"] == (
            "outcome"
        )
        assert all(
            c["role_suggestion"] is None or c["role_suggestion"]["role"] != "outcome"
            for c in shown["columns"]
        )
        echo = entry(
            outcome,
            role="outcome",
            pii_class=column["pii_class"],
            masking_action=column["masking_action"],
            pii_cleared=column["cleared"],
            description="1 when the lead converted within 90 days",
        )
        assert column["cleared"] is False
        saved = put(client, run_id, [echo])
        assert saved.status == 200, saved.body
        after = by_position(saved.json)[outcome]
        assert (after["role"], after["description"]) == (
            "outcome",
            "1 when the lead converted within 90 days",
        )
        assert saved.json["summary"]["roles_confirmed"] == 1
        assert put(client, run_id, [entry(outcome)]).status == 200
        assert (
            by_position(client.request("GET", f"/runs/{run_id}/review").json)[outcome]["role"]
            == "outcome"
        )
        for fields, field, code in (
            ({"role": "loan_id"}, "role", "REVIEW_INVALID"),
            ({"role": "none"}, "role", "REVIEW_INVALID"),
            ({"pii_class": "name"}, "pii_class", "REVIEW_INVALID"),
            ({"masking_action": "drop"}, "masking_action", "REVIEW_INVALID"),
            ({"masking_action": "keep", "keep_reason": "Needed"}, "keep_reason", "REVIEW_INVALID"),
            ({"description": "Call " + PAN_LIKE}, "description", "DESCRIPTION_HAS_PII"),
        ):
            reply = put(client, run_id, [entry(outcome, **fields)])
            assert reply.status == 422, (fields, reply.body)
            found = {(p["position"], p["field"], p["code"]) for p in reply.json["problems"]}
            assert (outcome, field, code) in found, fields
        reply = put(client, run_id, [entry(tenure, role="outcome")])
    assert reply.status == 422, reply.body
    assert reply.json["problems"] == [
        {"position": tenure, "field": "role", "code": "REVIEW_INVALID"}
    ]


def demo_shaped_tape(folder: Path, rows: int = 300) -> str:
    """The demo tape's 42 columns, from the generator, with fewer rows. Synthetic."""
    from prepgate_synth import fixtures

    tape, _ = fixtures.build_loan_tape(
        "demo_shaped", rows, 20261127, fixtures.NBFC, as_of=fixtures.AS_OF, months=60
    )
    folder.mkdir()
    return fixtures.write(tape, folder, 20261127, "demo", "demo_shaped").read_text("utf-8")


@pytest.mark.parametrize("named", [True, False], ids=["outcome_named", "no_outcome"])
def test_the_bulk_confirm_of_high_suggestions_is_saved(
    home: Path, tmp_path: Path, named: bool
) -> None:
    """D57: one button confirms the suggestion of every column with a high band that has
    no confirmed role yet. On the demo tape that draft is saved, with or without an
    outcome named (fix round 2, decision A)."""
    inputs = OUTCOME_INPUTS if named else INPUTS
    run_id = inspected(home, tmp_path, demo_shaped_tape(tmp_path / "demo"), inputs)
    with in_process(home) as (client, _):
        shown = client.request("GET", f"/runs/{run_id}/review").json
        draft = [
            entry(c["position"], role=c["role_suggestion"]["role"])
            for c in shown["columns"]
            if c["role"] is None
            and c["role_suggestion"] is not None
            and c["role_suggestion"]["band"] == "high"
        ]
        reply = put(client, run_id, draft)
    assert len(draft) >= 30
    assert reply.status == 200, reply.body
    columns = by_position(reply.json)
    flag = position_of(home, run_id, "converted_flag")
    assert columns[flag]["role"] == ("outcome" if named else None)
    assert reply.json["summary"]["roles_confirmed"] == len(draft) + named


NINE_TAPE = (
    "loan_id,sanctioned_amount,tenure,roi,branch_code,product,emi_amount,dpd,converted_flag\n"
    + "".join(
        f"L-{n:04d},{1250000 + 1000 * (n % 13)},{12 + n % 5},{11 + n % 4}.5,"
        f"BR{n % 7:02d},{'PH'[n % 2]}L,{21000 + 10 * n},{(n * 7) % 40},{n % 2}\n"
        for n in range(80)
    )
)


def test_a_nine_column_file_with_an_outcome_can_meet_the_rag_roles_gate(
    home: Path, tmp_path: Path, key_env: None
) -> None:
    """Fix round 2, decision A. At 90% a nine-column file needs every column counted. The
    outcome column counts as a confirmed role, so a role or a description on the other
    eight meets the gate."""
    run_id = inspected(home, tmp_path, NINE_TAPE, OUTCOME_INPUTS)
    folder = run_folder(home, run_id)
    recorded = inspect_columns(home, run_id)
    outcome = recorded["converted_flag"]["position"]
    draft = [
        entry(meta["position"], description=f"Column {meta['position']} of the tape")
        for name, meta in recorded.items()
        if name != "converted_flag"
    ]
    with in_process(home) as (client, _):
        reply = put(client, run_id, draft)
        assert reply.status == 200, reply.body
        assert reply.json["blocking"] == []
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        record = client.wait_for_job(run_id)
    assert (record["state"], record["error_code"]) == ("done", None)
    applied = json.loads((folder / "bundle" / "columns.json").read_text(encoding="utf-8"))
    assert applied["converted_flag"]["role"] == "outcome"
    assert [n for n, meta in applied.items() if meta["role"] == "outcome"] == ["converted_flag"]
    assert outcome == applied["converted_flag"]["position"]
    scores = json.loads((folder / "bundle" / "scores.json").read_text(encoding="utf-8"))
    rag = next(item for item in scores["results"] if item["use_case"] == "rag_llm")
    gate = next(g for g in rag["gates"] if g["id"] == "roles_or_descriptions")
    assert gate["detail"] == {
        "columns": 9,
        "confirmed": 1,
        "described": 8,
        "suggested_counted": 0,
    }
    assert gate["met"] is True


def test_review_replies_are_utf8_not_escaped(home: Path, tmp_path: Path) -> None:
    """Item 5. A description in another script comes back as UTF-8, not as escapes."""
    run_id = inspected(home, tmp_path)
    loan = position_of(home, run_id, "loan_id")
    text = "கடன் எண், ₹ லட்சத்தில்"
    with in_process(home) as (client, _):
        reply = put(client, run_id, [entry(loan, description=text)])
        again = client.request("GET", f"/runs/{run_id}/review")
    assert reply.status == 200, reply.body
    for answer in (reply, again):
        assert text.encode("utf-8") in answer.body
        assert b"\\u" not in answer.body


def test_put_after_apply_started_is_refused_with_the_started_apply_sentence(
    home: Path, tmp_path: Path
) -> None:
    run_id = inspected(home, tmp_path)
    write_job(home, run_id, job("apply", "failed"))
    with in_process(home) as (client, _):
        shown = client.request("GET", f"/runs/{run_id}/review")
        refused = put(client, run_id, [])
    assert (shown.json["editable"], shown.json["not_editable_because"]) == (False, "applied")
    assert refused.status == 409
    assert refused.json == {"error_code": "HTTP_CONFLICT", "message": serve.APPLIED.message}


def test_protected_and_needs_review_why_codes(home: Path, tmp_path: Path) -> None:
    run_id = inspected(home, tmp_path)
    amount = position_of(home, run_id, "loan_amount")
    aadhaar = position_of(home, run_id, "aadhaar")
    with in_process(home) as (client, _):
        before = by_position(client.request("GET", f"/runs/{run_id}/review").json)
        reply = put(client, run_id, [entry(amount, role="gender"), entry(aadhaar, pii_class="pan")])
    after = by_position(reply.json)
    assert "protected" not in before[amount]["why"]
    assert "protected" in after[amount]["why"] and after[amount]["group"] == "decision"
    # Detection flagged it; a person who gives it a class settles it.
    assert "needs_review" in before[aadhaar]["why"]
    assert "needs_review" not in after[aadhaar]["why"]


def test_any_choice_settles_needs_review_on_screen_and_in_apply(
    home: Path, tmp_path: Path, key_env: None
) -> None:
    """Fix round 2, decision B (D65). A flagged column stops being flagged once a person
    makes any choice for it: a class given or confirmed, an action chosen, or a keep with
    a reason. A keep with no reason is no choice yet. The column stays in its group, and
    Apply's columns.json says the same."""
    run_id = inspected(home, tmp_path)
    folder = run_folder(home, run_id)
    at = {name: position_of(home, run_id, name) for name in NEEDS_REVIEW}
    draft = [
        entry(at["pan"], masking_action="keep", keep_reason="Firm PANs, not customers"),
        entry(at["aadhaar"], pii_class="aadhaar"),  # the class detection found, confirmed
        entry(at["aadhaar_no"], masking_action="token"),  # the default, chosen
    ]
    with in_process(home) as (client, _):
        before = by_position(client.request("GET", f"/runs/{run_id}/review").json)
        unfinished = put(client, run_id, [entry(at["bank_account_no"], masking_action="keep")])
        assert unfinished.status == 200, unfinished.body
        reply = put(client, run_id, draft)
        assert reply.status == 200, reply.body
        assert reply.json["blocking"] == []
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        record = client.wait_for_job(run_id)
    assert (record["state"], record["error_code"]) == ("done", None)
    for name, place in at.items():
        assert "needs_review" in before[place]["why"], name
    flagged = by_position(unfinished.json)[at["bank_account_no"]]
    assert "needs_review" in flagged["why"], "a keep with no reason is no choice"
    after = by_position(reply.json)
    settled = {name: "needs_review" not in after[place]["why"] for name, place in at.items()}
    assert settled == {"pan": True, "aadhaar": True, "aadhaar_no": True, "bank_account_no": False}
    for name, place in at.items():
        assert after[place]["group"] == before[place]["group"] == "decision", name
    applied = json.loads((folder / "bundle" / "columns.json").read_text(encoding="utf-8"))
    assert {name: not applied[name]["needs_review"] for name in at} == settled


def test_a_complete_keep_settles_needs_review(home: Path, tmp_path: Path, key_env: None) -> None:
    """Fix round 3, item 1 (D65). A flagged column with no class needs no reason to be
    kept, so keeping it is a complete choice and settles the flag, on screen and in
    Apply's columns.json. (A keep that still needs a reason does not: see
    `test_any_choice_settles_needs_review_on_screen_and_in_apply`.)"""
    run_id = inspected(home, tmp_path, RESIDUAL_TAPE)
    folder = run_folder(home, run_id)
    amount = position_of(home, run_id, "sanctioned_amount")
    with in_process(home) as (client, _):
        before = by_position(client.request("GET", f"/runs/{run_id}/review").json)[amount]
        reply = put(client, run_id, [entry(amount, masking_action="keep")])
        assert reply.status == 200, reply.body
        assert reply.json["blocking"] == []
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        record = client.wait_for_job(run_id)
    assert (record["state"], record["error_code"]) == ("done", None)
    after = by_position(reply.json)[amount]
    assert before["pii_class"] is None and "needs_review" in before["why"]
    assert (after["masking_action"], after["needs_reason"]) == ("keep", False)
    assert "needs_review" not in after["why"]
    applied = json.loads((folder / "bundle" / "columns.json").read_text(encoding="utf-8"))
    assert applied["sanctioned_amount"]["needs_review"] is False


def test_a_hand_written_file_giving_outcome_to_another_column_is_unreadable(
    home: Path, tmp_path: Path
) -> None:
    """Fix round 3, item 2. Apply refuses a reviewed file that gives the outcome role to
    a column other than the named outcome, so the server reads such a file as it reads
    any file Apply would refuse: GET is a 500, and Apply is not started."""
    run_id = inspected(home, tmp_path, OUTCOME_TAPE, OUTCOME_INPUTS)
    folder = run_folder(home, run_id)
    saved = folder / "reviewed_columns.json"
    with in_process(home) as (client, _):
        assert put(client, run_id, []).status == 200
        document = json.loads(saved.read_text(encoding="utf-8"))
        document["tenure"]["role"] = "outcome"
        saved.write_text(json.dumps(document), encoding="utf-8")
        before = (folder / "job.json").read_bytes()
        shown = client.request("GET", f"/runs/{run_id}/review")
        started = client.request("POST", f"/runs/{run_id}/apply")
    assert shown.status == 500, shown.body
    assert shown.json == {
        "error_code": "HTTP_INTERNAL_ERROR",
        "message": serve.REVIEW_UNREADABLE.message,
    }
    assert started.status == 500, started.body
    assert started.json == shown.json
    assert (folder / "job.json").read_bytes() == before
    assert len(list((folder / "raw").iterdir())) == 1, "the raw file stays"
    assert not (folder / "inspect_columns.json").exists()


@pytest.mark.parametrize("damage", [b"not json", b"{}", b'{"loan_id": 7}'])
def test_a_review_that_cannot_be_read_is_a_500(home: Path, tmp_path: Path, damage: bytes) -> None:
    run_id = inspected(home, tmp_path)
    (run_folder(home, run_id) / "reviewed_columns.json").write_bytes(damage)
    with in_process(home) as (client, _):
        reply = client.request("GET", f"/runs/{run_id}/review")
    assert reply.status == 500
    assert reply.json == {
        "error_code": "HTTP_INTERNAL_ERROR",
        "message": serve.REVIEW_UNREADABLE.message,
    }


def test_a_file_that_does_not_read_back_is_never_put_in_place(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 9. The new file is read back with the reader Apply uses before the rename. A
    file that does not read back is never left in place; the last good one stays."""
    from prepgate_engine.errors import EngineError

    run_id = inspected(home, tmp_path)
    folder = run_folder(home, run_id)
    loan = position_of(home, run_id, "loan_id")
    with in_process(home) as (client, _):
        assert put(client, run_id, [entry(loan, description="First")]).status == 200
        before = (folder / "reviewed_columns.json").read_bytes()
        seen: list[bytes] = []

        def refuse(data: bytes, *args, **kwargs):
            seen.append(data)
            raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)

        monkeypatch.setattr(serve, "read_reviewed_columns", refuse)
        reply = put(client, run_id, [entry(loan, description="Second")])
    assert reply.status == 500
    assert seen and b"Second" in seen[0], "the new bytes were read back"
    assert (folder / "reviewed_columns.json").read_bytes() == before
    assert not list(folder.glob(".*tmp*")), "no temporary file left"


def test_the_folder_is_synced_after_the_rename(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import stat

    from prepgate_engine import storage

    run_id = inspected(home, tmp_path)
    synced: list[bool] = []
    real = os.fsync

    def fsync(fd: int) -> None:
        synced.append(stat.S_ISDIR(os.fstat(fd).st_mode))
        real(fd)

    monkeypatch.setattr(storage.os, "fsync", fsync)
    with in_process(home) as (client, _):
        assert put(client, run_id, []).status == 200
    assert synced[-1] is True, synced


@pytest.mark.slow
def test_a_wide_review_is_quick(home: Path, tmp_path: Path) -> None:
    """Item 4. 1000 columns, two 200-character texts each: PUT under 1.5 s, the GET after
    it under 150 ms (each text is judged once per config). Measured on the laptop: PUT
    about 260 ms, GET about 20 ms. CI gets three times the bound."""
    import os
    import time

    slack = 3.0 if os.environ.get("CI") else 1.0
    count = 1000
    header = ",".join(f"field_{n:04d}" for n in range(count))
    rows = "\n".join(",".join(str((r * 7 + n) % 50) for n in range(count)) for r in range(30))
    run_id = inspected(home, tmp_path, header + "\n" + rows + "\n")
    words = "plain words about what this column holds for the lender and its branch staff "

    def text(n: int, kind: str) -> str:
        letters = "".join(chr(0x61 + int(d)) for d in f"{n:04d}")
        return (f"{kind} {letters} " + words * 4)[:200].strip()

    draft = [
        entry(n, keep_reason=text(n, "reason"), description=text(n, "about"))
        for n in range(1, count + 1)
    ]
    with in_process(home) as (client, _):
        started = time.perf_counter()
        assert put(client, run_id, draft).status == 200
        put_seconds = time.perf_counter() - started
        started = time.perf_counter()
        assert client.request("GET", f"/runs/{run_id}/review").status == 200
        get_seconds = time.perf_counter() - started
    print(f"MEASURED wide review: PUT {put_seconds:.3f} s, GET {get_seconds:.3f} s")
    assert put_seconds < 1.5 * slack
    assert get_seconds < 0.15 * slack
