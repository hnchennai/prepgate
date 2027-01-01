# SPDX-License-Identifier: Apache-2.0
"""Slice 0b-1, fix round 1: the reviews of e3b31c7.

- Raw file life: a job that ends `failed` or `cancelled` leaves no raw file, Inspect or
  Apply, and the deletion is recorded in lineage or, with no bundle left, in
  `<run>/raw_deletion.json`. Only a `done` Inspect keeps it, for Apply.
- B1: a cancel inside the raw file step, after a step failure or during the manifest
  still ends with the raw file gone and recorded, and the right job state.
- S2 to S5 and C6 to C10 as the fix round file numbers them.

Synthetic data only.
"""

import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from canary.sentinels import CANARY_FIXTURE
from helpers import REPO_CONFIG
from prepgate_engine import cli, serve
from prepgate_engine.lineage import read_events, verify_chain
from prepgate_engine.storage import LocalFolderStorage
from serve_helpers import (
    CONSOLE_SCRIPT,
    FAKE_CHILD,
    TESTS,
    WAIT_SECONDS,
    child_env,
    in_process,
    new_run,
    run_folder,
    server_process,
)

INPUTS = {"as_of_date": "2026-10-31", "dataset_name": "Canary tape", "synthetic": True}
FAKE = [sys.executable, str(FAKE_CHILD)]
CANCEL_CLI = [sys.executable, str(TESTS / "serve_cancel_cli.py")]
DELETION_KEYS = {
    "schema",
    "job",
    "when",
    "deleted_at",
    "sha256",
    "size_bytes",
    "verified_absent",
    "reason",
}


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


@pytest.fixture
def key_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in child_env().items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    marks = tmp_path / "marks"
    marks.mkdir()
    monkeypatch.setenv("FAKE_CHILD_DIR", str(marks))

    def choose(mode: str) -> Path:
        monkeypatch.setenv("FAKE_CHILD_MODE", mode)
        return marks

    return choose


@pytest.fixture
def cancel_at(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    mark = tmp_path / "reached"

    def choose(point: str) -> Path:
        monkeypatch.setenv("CANCEL_POINT", point)
        monkeypatch.setenv("CANCEL_MARK", str(mark))
        return mark

    return choose


def wait_until(check, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("the condition did not hold in time")


def assert_conflict(reply, message: str | None = None) -> None:
    assert reply.status == 409, reply.body
    body = reply.json
    assert set(body) == {"error_code", "message"} and body["error_code"] == "HTTP_CONFLICT"
    assert serve.MESSAGES.get(body["message"]) == "HTTP_CONFLICT"
    if message is not None:
        assert body["message"] == message


def raw_events(folder: Path) -> list[dict]:
    events = read_events(folder / "bundle" / "lineage.jsonl")
    return [e for e in events if e["operation"].startswith("raw_file")]


def job_record(home: Path, run_id: str) -> dict:
    return json.loads((run_folder(home, run_id) / "job.json").read_text(encoding="utf-8"))


def inspected(client, home: Path) -> str:
    """A run whose real Inspect is done."""
    run_id = new_run(home, CANARY_FIXTURE, INPUTS)
    assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
    assert client.wait_for_job(run_id)["state"] == "done"
    return run_id


# --- B1: a cancel that lands inside the raw file step, after a failure, or in the manifest ---


def test_b1_a_cancel_inside_the_raw_file_step_still_deletes_and_records_it(
    home: Path, key_env: None, cancel_at
) -> None:
    mark = cancel_at("raw_step")
    with in_process(home, command=CANCEL_CLI) as (client, _):
        run_id = inspected(client, home)
        client.request("POST", f"/runs/{run_id}/apply")
        wait_until(mark.exists)
        assert client.request("POST", f"/runs/{run_id}/cancel").status == 202
        record = client.wait_for_job(run_id)
    folder = run_folder(home, run_id)
    assert (record["job"], record["state"], record["error_code"]) == (
        "apply",
        "cancelled",
        "INTERRUPTED",
    )
    assert list((folder / "raw").iterdir()) == [], "the raw file is gone"
    events = raw_events(folder)
    assert [e["operation"] for e in events] == ["raw_file_deleted"]
    assert events[0]["parameters"]["when"] == "end_of_apply", "the CLI finished its own delete"
    assert events[0]["parameters"]["verified_absent"] is True
    assert verify_chain(folder / "bundle" / "lineage.jsonl").ok


def test_b1_a_cancel_after_a_step_failure_still_deletes_and_records_it(
    home: Path, key_env: None, cancel_at
) -> None:
    mark = cancel_at("after_failure")
    with in_process(home, command=CANCEL_CLI) as (client, _):
        run_id = inspected(client, home)
        client.request("POST", f"/runs/{run_id}/apply")
        wait_until(mark.exists)
        assert client.request("POST", f"/runs/{run_id}/cancel").status == 202
        record = client.wait_for_job(run_id)
    folder = run_folder(home, run_id)
    # The step failed before the cancel came: the job failed, with the step's own code.
    assert (record["state"], record["error_code"]) == ("failed", "UNEXPECTED_ERROR")
    assert list((folder / "raw").iterdir()) == []
    events = raw_events(folder)
    assert [e["operation"] for e in events] == ["raw_file_deleted"]
    assert events[0]["parameters"]["when"] == "after_failure"
    assert verify_chain(folder / "bundle" / "lineage.jsonl").ok


def test_b1_a_cancel_during_the_manifest_lets_the_finished_apply_stand(
    home: Path, key_env: None, cancel_at
) -> None:
    mark = cancel_at("manifest")
    with in_process(home, command=CANCEL_CLI) as (client, _):
        run_id = inspected(client, home)
        client.request("POST", f"/runs/{run_id}/apply")
        wait_until(mark.exists)
        assert client.request("POST", f"/runs/{run_id}/cancel").status == 202
        record = client.wait_for_job(run_id)
    folder = run_folder(home, run_id)
    assert (record["state"], record["error_code"]) == ("done", None), "every step had run"
    assert list((folder / "raw").iterdir()) == []
    events = raw_events(folder)
    assert [e["operation"] for e in events] == ["raw_file_deleted"]
    assert events[0]["parameters"]["when"] == "end_of_apply"
    manifest = json.loads((folder / "bundle" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest, "the manifest was written whole"


def test_b1a_a_delete_cut_short_is_finished_by_the_failure_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """`raw_disposed` is set only once the outcome is recorded. A Ctrl-C inside the delete
    leaves it unset, so the disposal after the failure deletes the file and records it."""
    from apply_helpers import WORKSPACE, inspect, set_key, write_tape

    set_key(monkeypatch)
    source = write_tape(tmp_path / "in", CANARY_FIXTURE.read_text(encoding="utf-8"), "c.csv")
    out = tmp_path / "out"
    inspect(source, out)
    original = LocalFolderStorage.unlink_exact
    calls: list[str] = []

    def cut_short(self: LocalFolderStorage, key: str) -> None:
        calls.append(key)
        if len(calls) == 1:
            raise KeyboardInterrupt
        original(self, key)

    monkeypatch.setattr(LocalFolderStorage, "unlink_exact", cut_short)
    capfd.readouterr()
    code = cli.main(
        [
            "run",
            *("--input", str(source), "--out", str(out), "--config", str(REPO_CONFIG)),
            *("--phase", "apply", "--workspace", WORKSPACE, "--raw-retention", "delete"),
        ]
    )
    assert code == 130, capfd.readouterr().err[-300:]
    assert len(calls) == 2, "the failure path tried again"
    assert not source.exists()
    events = [e for e in read_events(out / "lineage.jsonl") if e["operation"].startswith("raw_")]
    assert [e["operation"] for e in events] == ["raw_file_deleted"]
    assert events[0]["parameters"]["when"] == "after_failure"


# --- Raw file life: every failed or cancelled job leaves no raw file, and says so ---


def test_a_file_refused_at_ingest_is_deleted_and_recorded_beside_the_run(
    home: Path, key_env: None
) -> None:
    empty = home.parent / "empty.csv"
    empty.write_bytes(b"")
    with in_process(home) as (client, _):
        run_id = new_run(home, empty, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        record = client.wait_for_job(run_id)
    folder = run_folder(home, run_id)
    assert (record["state"], record["error_code"]) == ("failed", "FILE_EMPTY")
    assert list((folder / "raw").iterdir()) == []
    assert not (folder / "bundle" / "lineage.jsonl").exists(), "a refused file stores nothing"
    deletion = json.loads((folder / "raw_deletion.json").read_text(encoding="utf-8"))
    assert set(deletion) == DELETION_KEYS
    assert deletion["schema"] == 1 and deletion["job"] == "inspect"
    assert deletion["verified_absent"] is True and deletion["reason"] is None
    assert deletion["sha256"] == hashlib.sha256(b"").hexdigest()
    assert deletion["size_bytes"] == 0 and deletion["when"] == "after_job"
    assert deletion["deleted_at"].endswith("+00:00")


def test_a_cancelled_inspect_deletes_the_raw_file_and_its_lineage_records_it(
    home: Path, key_env: None, cancel_at
) -> None:
    mark = cancel_at("inspect_step")
    with in_process(home, command=CANCEL_CLI) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        wait_until(mark.exists)
        client.request("POST", f"/runs/{run_id}/cancel")
        record = client.wait_for_job(run_id)
    folder = run_folder(home, run_id)
    assert (record["state"], record["error_code"]) == ("cancelled", "INTERRUPTED")
    assert list((folder / "raw").iterdir()) == []
    events = raw_events(folder)
    assert [e["operation"] for e in events] == ["raw_file_deleted"]
    params = events[0]["parameters"]
    assert params["when"] == "after_job" and params["verified_absent"] is True
    assert params["sha256"] == hashlib.sha256(CANARY_FIXTURE.read_bytes()).hexdigest()
    assert verify_chain(folder / "bundle" / "lineage.jsonl").ok
    assert not (folder / "raw_deletion.json").exists(), "one record, in lineage"


def test_an_apply_refused_before_it_starts_deletes_the_raw_file(home: Path, key_env: None) -> None:
    with in_process(home) as (client, _):
        run_id = inspected(client, home)
        raw = run_folder(home, run_id) / "raw" / CANARY_FIXTURE.name
        assert raw.is_file(), "a done Inspect keeps the raw file for Apply"
        raw.write_bytes(raw.read_bytes() + b"L-9,1\n")  # not the file Inspect read
        client.request("POST", f"/runs/{run_id}/apply")
        record = client.wait_for_job(run_id)
    folder = run_folder(home, run_id)
    assert record["state"] == "failed" and record["error_code"] is not None
    assert list((folder / "raw").iterdir()) == []
    events = raw_events(folder)
    assert [e["operation"] for e in events] == ["raw_file_deleted"]
    assert events[0]["parameters"]["when"] == "after_job"


# --- S2: a finished run's job.json is never overwritten ---


def test_s2_inspect_runs_only_on_a_run_with_no_job(home: Path, fake) -> None:
    fake("record")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        assert client.wait_for_job(run_id)["state"] == "done"
        before = (run_folder(home, run_id) / "job.json").read_bytes()
        assert_conflict(
            client.request("POST", f"/runs/{run_id}/inspect"), serve.INSPECT_DONE.message
        )
        assert (run_folder(home, run_id) / "job.json").read_bytes() == before


def test_s2_apply_needs_the_last_job_to_be_a_done_inspect(home: Path, fake) -> None:
    fake("record")
    with in_process(home, command=FAKE) as (client, _):
        fresh = new_run(home, CANARY_FIXTURE)
        assert_conflict(client.request("POST", f"/runs/{fresh}/apply"), serve.NO_INSPECT.message)
        assert not (run_folder(home, fresh) / "job.json").exists()

        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        client.wait_for_job(run_id)
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        assert client.wait_for_job(run_id)["job"] == "apply"
        before = (run_folder(home, run_id) / "job.json").read_bytes()
        for phase in ("apply", "inspect"):
            assert_conflict(client.request("POST", f"/runs/{run_id}/{phase}"))
        assert (run_folder(home, run_id) / "job.json").read_bytes() == before

    fake("bad_code")
    with in_process(home, command=FAKE) as (client, _):
        failed = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{failed}/inspect")
        assert client.wait_for_job(failed)["state"] == "failed"
        before = (run_folder(home, failed) / "job.json").read_bytes()
        assert_conflict(client.request("POST", f"/runs/{failed}/apply"), serve.NO_INSPECT.message)
        assert (run_folder(home, failed) / "job.json").read_bytes() == before


# --- S3: one server per home; a second one changes nothing ---


def second_server(home: Path, port: int) -> tuple[int, str]:
    process = subprocess.Popen(
        [
            str(CONSOLE_SCRIPT),
            "serve",
            *("--home", str(home), "--config", str(REPO_CONFIG), "--port", str(port)),
        ],
        env=child_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _, err = process.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        _, err = process.communicate()
    return process.returncode, err


@pytest.mark.parametrize("same_port", [False, True], ids=["another_port", "the_same_port"])
def test_s3_a_second_server_on_the_same_home_exits_and_changes_nothing(
    home: Path, fake, same_port: bool
) -> None:
    fake("sleep")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        # Since slice 2b-1 the job's own server writes its pid and step as it runs.
        # Compare once those are in.
        wait_until(lambda: client.request("GET", f"/runs/{run_id}/job").json["step"] is not None)
        before = (run_folder(home, run_id) / "job.json").read_bytes()
        code, err = second_server(home, client.port if same_port else 0)
        assert code == 1, err[-300:]
        expected = "SERVER_PORT_UNAVAILABLE" if same_port else "SERVER_HOME_IN_USE"
        assert f"[{expected}]" in err
        assert (run_folder(home, run_id) / "job.json").read_bytes() == before
        assert client.request("GET", f"/runs/{run_id}/job").json["state"] == "running"
        client.request("POST", f"/runs/{run_id}/cancel")
        client.wait_for_job(run_id)


# --- S4: SIGHUP stops the server the way SIGTERM does ---


def test_s4_sighup_stops_the_server_cleanly(home: Path) -> None:
    with server_process(home) as running:
        assert running.client.request("GET", "/health").status == 200
        running.process.send_signal(signal.SIGHUP)
        running.process.communicate(timeout=WAIT_SECONDS)
        code = running.process.returncode
        err = running.log_path.read_text(encoding="utf-8")
    assert code == 0, err[-300:]
    events = [json.loads(line)["event"] for line in err.splitlines()]
    assert events[-1] == "server_stopped"


# --- S5: at shutdown a cancelled CLI is waited for; a killed child is never `cancelled` ---


def test_s5_shutdown_waits_for_a_cancelled_cli_to_finish_its_disposal(home: Path, fake) -> None:
    marks = fake("slow_cancel")
    with in_process(home, command=FAKE) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        wait_until((marks / "ready").exists)
        runner.shutdown(timeout=0.2)
        assert (marks / "disposed").exists(), "the CLI was not killed on the deadline"
    record = job_record(home, run_id)
    assert (record["state"], record["error_code"]) == ("cancelled", "INTERRUPTED")


def test_s5_a_child_killed_at_shutdown_is_failed_never_cancelled(home: Path, fake) -> None:
    fake("never_ready")
    with in_process(home, command=FAKE) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        time.sleep(0.5)
        runner.shutdown(timeout=0.2)
    record = job_record(home, run_id)
    assert record["state"] == "failed"
    # The server deleted the raw file itself and verified it, so the deletion is confirmed.
    assert record["error_code"] == "UNEXPECTED_ERROR"
    folder = run_folder(home, run_id)
    assert list((folder / "raw").iterdir()) == []
    assert json.loads((folder / "raw_deletion.json").read_text())["verified_absent"] is True


def test_s5_a_child_killed_after_the_raw_file_went_is_failed_unconfirmed(home: Path, fake) -> None:
    fake("crash_after_unlink")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        record = client.wait_for_job(run_id)
    assert (record["state"], record["error_code"]) == ("failed", "RAW_DELETE_UNCONFIRMED")


# --- C6: Sec-Fetch-Site other than same-origin or none is refused ---


@pytest.mark.parametrize("site", ["cross-site", "same-site", "Cross-Site", "bogus"])
def test_c6_a_fetch_from_another_site_gets_403(home: Path, site: str) -> None:
    with in_process(home) as (client, _):
        reply = client.request("GET", "/health", headers={"Sec-Fetch-Site": site})
    assert reply.status == 403 and reply.json["error_code"] == "HTTP_FORBIDDEN"
    assert site.encode() not in reply.body


@pytest.mark.parametrize("site", ["same-origin", "none"])
def test_c6_same_origin_and_none_are_accepted(home: Path, site: str) -> None:
    with in_process(home) as (client, _):
        reply = client.request("GET", "/health", headers={"Sec-Fetch-Site": site})
    assert reply.status == 200


# --- C7: at most two jobs at once ---


def test_c7_a_third_job_at_once_gets_409(home: Path, fake) -> None:
    fake("sleep")
    with in_process(home, command=FAKE) as (client, runner):
        runs = [new_run(home, CANARY_FIXTURE) for _ in range(3)]
        for run_id in runs[:2]:
            assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        assert_conflict(
            client.request("POST", f"/runs/{runs[2]}/inspect"), serve.TOO_MANY_JOBS.message
        )
        assert not (run_folder(home, runs[2]) / "job.json").exists()
        assert runner.running() == set(runs[:2])
        for run_id in runs[:2]:
            client.request("POST", f"/runs/{run_id}/cancel")
            client.wait_for_job(run_id)


# --- C8: the job's Python ignores PYTHON* variables and the user site ---


def test_c8_the_job_runs_python_isolated(
    home: Path, key_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert list(serve.ENGINE_COMMAND) == [sys.executable, "-I", "-m", "prepgate_engine"]
    planted = tmp_path / "planted"
    planted.mkdir()
    marker = tmp_path / "planted-code-ran"
    (planted / "sitecustomize.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\n", encoding="utf-8"
    )
    monkeypatch.setenv("PYTHONPATH", str(planted))
    with in_process(home) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        assert client.wait_for_job(run_id)["state"] == "done"
    assert not marker.exists(), "PYTHONPATH reached the job"


# --- C10: the home folder is an absolute path ---


@pytest.mark.parametrize("how", ["flag", "variable"])
def test_c10_a_relative_home_is_refused(how: str, tmp_path: Path) -> None:
    """In its own process: a server that wrongly starts would otherwise never return."""
    arguments = [str(CONSOLE_SCRIPT), "serve", "--config", str(REPO_CONFIG), "--port", "0"]
    env = child_env()
    if how == "flag":
        arguments += ["--home", "relative/home"]
    else:
        env["PREPGATE_HOME"] = "relative/home"
    process = subprocess.Popen(
        arguments, cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    try:
        _, err = process.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        _, err = process.communicate()
    assert process.returncode == 1, err.decode()[-300:]
    assert b"[SERVER_HOME_NOT_ABSOLUTE]" in err
    assert not (tmp_path / "relative").exists(), "nothing was made"


def test_c10_the_default_home_resolves_to_an_absolute_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = Path(__file__).parents[1]
    monkeypatch.chdir(engine)
    monkeypatch.delenv("PREPGATE_HOME", raising=False)
    home = serve.resolve_home(None)
    assert home.is_absolute()
    assert home == (engine.parent / ".local" / "prepgate").resolve()
    monkeypatch.setenv("PREPGATE_HOME", str(engine.parent / "elsewhere"))
    assert serve.resolve_home(None) == engine.parent / "elsewhere"


# --- Wording: the idle sweep runs inside the engine server ---


def test_the_idle_sweep_is_the_engine_servers_not_the_web_apps() -> None:
    text = serve.__doc__ or ""
    assert "web app's idle sweep" not in text
    assert "idle sweep" in text and "engine server" in text
    adr = Path(__file__).parents[2] / "docs" / "adr" / "0001-local-engine-http-contract.md"
    assert "raw_deletion.json" in adr.read_text(encoding="utf-8")


def test_a_raw_file_with_a_second_name_is_not_deleted_and_that_is_recorded(
    home: Path, fake, capfd: pytest.CaptureFixture[str]
) -> None:
    """Deleting one name would not remove the contents, so the server refuses, as the
    CLI's `raw_file` step does. The refusal is recorded and logged, nothing else fails."""
    from prepgate_engine.logging_setup import setup_logging

    fake("bad_code")
    setup_logging()
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        raw = run_folder(home, run_id) / "raw" / CANARY_FIXTURE.name
        other = home.parent / "second-name.csv"
        os.link(raw, other)
        client.request("POST", f"/runs/{run_id}/inspect")
        record = client.wait_for_job(run_id)
    assert (record["state"], record["error_code"]) == ("failed", "UNEXPECTED_ERROR")
    assert raw.exists() and other.exists()
    deletion = json.loads((run_folder(home, run_id) / "raw_deletion.json").read_text())
    assert (deletion["verified_absent"], deletion["reason"]) == (False, "other_links")
    assert deletion["sha256"] is None and deletion["deleted_at"] is None
    events = [json.loads(line)["event"] for line in capfd.readouterr().err.splitlines()]
    assert "raw_file_kept" in events and "server_error" not in events
