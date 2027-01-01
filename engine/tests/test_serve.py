# SPDX-License-Identifier: Apache-2.0
"""Slice 0b-1: `prepgate-engine serve`, the engine's HTTP wrapper on localhost.

Spec D30, D31, AC 13, AC 14 and AC 24 for the local demo ("the engine listens on
localhost only and refuses any other origin"). The contract is docs/adr/0001.
Synthetic data only. The canary and no-network parts live in their own files.
"""

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pypdf
import pytest

from canary.sentinels import CANARY_FIXTURE, SENTINELS, assert_no_sentinels
from helpers import REPO_CONFIG
from prepgate_engine import __version__, cli, serve
from prepgate_engine.errors import ErrorCode
from serve_helpers import (
    CONSOLE_SCRIPT,
    FAILING_CLI,
    FAKE_CHILD,
    JOB_KEYS,
    WEB_ORIGIN,
    child_env,
    in_process,
    new_run,
    run_folder,
    server_process,
)

INPUTS = {"as_of_date": "2026-10-31", "dataset_name": "Canary tape", "synthetic": True}
FAKE = [sys.executable, str(FAKE_CHILD)]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


@pytest.fixture
def key_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Jobs inherit the environment. The local workspace key comes from it."""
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


def assert_error(reply, status: int, code: str) -> None:
    """Every error is exactly {"error_code", "message"}, with a sentence from the catalogue."""
    assert reply.status == status, reply.body
    body = reply.json
    assert set(body) == {"error_code", "message"}
    assert body["error_code"] == code
    assert serve.MESSAGES.get(body["message"]) == code, "a fixed sentence of that code"


def wait_until(check, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("the condition did not hold in time")


# --- Criterion 1: bound to 127.0.0.1 only, no flag for any other address ---


def test_the_server_binds_127_0_0_1(home: Path) -> None:
    with in_process(home) as (client, _):
        assert client.request("GET", "/health").status == 200
    server = serve.make_server(serve.JobRunner(home, REPO_CONFIG), port=0, web_origin=WEB_ORIGIN)
    try:
        assert server.server_address[0] == "127.0.0.1"
    finally:
        server.server_close()


@pytest.mark.parametrize("flag", ["--host", "--bind", "--address", "--listen"])
def test_there_is_no_flag_to_bind_another_address(
    home: Path, flag: str, capfd: pytest.CaptureFixture[str]
) -> None:
    arguments = ["serve", "--home", str(home), "--config", str(REPO_CONFIG)]
    assert cli.main([*arguments, flag, "0.0.0.0"]) == 2
    assert "[USAGE]" in capfd.readouterr().err


def test_serve_flags_are_home_config_port_and_web_origin() -> None:
    parser = cli._parser()
    serve_parser = parser._subparsers._group_actions[0].choices["serve"]  # type: ignore[union-attr]
    flags = {flag for action in serve_parser._actions for flag in action.option_strings}
    assert flags == {"-h", "--help", "--home", "--config", "--port", "--web-origin"}


@pytest.mark.parametrize(
    "origin",
    ["http://0.0.0.0:3000", "https://evil.example", "http://127.0.0.1", "*", "null"],
)
def test_a_web_origin_off_localhost_is_refused_at_start(
    home: Path, origin: str, capfd: pytest.CaptureFixture[str]
) -> None:
    arguments = ["serve", "--home", str(home), "--config", str(REPO_CONFIG)]
    assert cli.main([*arguments, "--web-origin", origin]) == 1
    assert "[USAGE]" in capfd.readouterr().err


def test_serve_starts_says_where_it_listens_and_stops_on_sigterm(home: Path) -> None:
    with server_process(home) as running:
        listening = json.loads(running.stdout_first)
        assert listening == {
            "status": "listening",
            "host": "127.0.0.1",
            "port": running.client.port,
            "engine_version": __version__,
        }
        assert running.client.request("GET", "/health").status == 200
        _, err, code = running.stop()
    assert code == 0
    events = [json.loads(line)["event"] for line in err.splitlines()]
    assert events[0] == "server_started" and events[-1] == "server_stopped"


# --- Criterion 2: Host and Origin, 403 with no echo ---


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "evil.example:{port}",
        "127.0.0.1",
        "127.0.0.1:1",
        "localhost",
        "0.0.0.0:{port}",
        "[::1]:{port}",
        "127.0.0.1:{port}.evil.example",
        "",
    ],
)
def test_a_host_other_than_localhost_and_the_port_gets_403_with_no_echo(
    home: Path, host: str
) -> None:
    with in_process(home) as (client, _):
        value = host.format(port=client.port)
        reply = client.request("GET", "/health", host=value)
        assert_error(reply, 403, "HTTP_FORBIDDEN")
        if value:
            assert value.encode() not in reply.body
            assert not any(value in header for header in reply.headers.values())


def test_both_local_host_names_are_accepted_in_any_case(home: Path) -> None:
    with in_process(home) as (client, _):
        for host in ("127.0.0.1:{port}", "localhost:{port}", "LocalHost:{port}"):
            assert (
                client.request("GET", "/health", host=host.format(port=client.port)).status == 200
            )


def test_a_missing_or_doubled_host_header_gets_403(home: Path) -> None:
    with in_process(home) as (client, _):
        good = f"127.0.0.1:{client.port}".encode()
        missing = client.raw(b"GET /health HTTP/1.1\r\nConnection: close\r\n\r\n")
        assert missing.startswith(b"HTTP/1.0 403 ")
        doubled = client.raw(
            b"GET /health HTTP/1.1\r\nHost: " + good + b"\r\nHost: evil.example\r\n\r\n"
        )
        assert doubled.startswith(b"HTTP/1.0 403 ") and b"evil" not in doubled


@pytest.mark.parametrize(
    "origin",
    [
        "http://evil.example",
        "http://127.0.0.1:3001",
        "http://localhost:3000",
        "https://127.0.0.1:3000",
        "null",
        "http://127.0.0.1:3000/",
        SENTINELS["email"],
    ],
)
def test_an_origin_other_than_the_web_origin_gets_403_with_no_echo(home: Path, origin: str) -> None:
    with in_process(home) as (client, _):
        reply = client.request("GET", "/health", origin=origin)
        assert_error(reply, 403, "HTTP_FORBIDDEN")
        assert origin.encode() not in reply.body
        assert not any(origin in value for value in reply.headers.values())
        run_id = new_run(home)
        assert_error(client.request("POST", f"/runs/{run_id}/inspect", origin=origin), 403,
                     "HTTP_FORBIDDEN")  # fmt: skip
        assert not (run_folder(home, run_id) / "job.json").exists(), "refused before routing"


def test_the_web_origin_and_no_origin_are_accepted(home: Path) -> None:
    with in_process(home) as (client, _):
        assert client.request("GET", "/health", origin=WEB_ORIGIN).status == 200
        assert client.request("GET", "/health").status == 200


def test_no_response_carries_a_cors_header(home: Path) -> None:
    with in_process(home) as (client, _):
        replies = [
            client.request("GET", "/health", origin=WEB_ORIGIN),
            client.request("GET", "/health", origin="http://evil.example"),
            client.request("OPTIONS", "/health", origin=WEB_ORIGIN),
            client.request("GET", "/nowhere"),
        ]
    for reply in replies:
        assert not [key for key in reply.headers if key.lower().startswith("access-control-")]


# --- Criterion 3: health ---


def test_health_returns_the_engine_version(home: Path) -> None:
    with in_process(home) as (client, _):
        reply = client.request("GET", "/health")
    assert reply.status == 200
    assert reply.json == {"status": "ok", "engine_version": __version__}
    assert reply.headers["Content-Type"] == "application/json"
    assert reply.headers["Cache-Control"] == "no-store"


# --- Criterion 4: jobs, job.json, 202 at once, one job per run ---


def test_inspect_starts_a_job_answers_202_at_once_and_writes_job_json(home: Path, fake) -> None:
    fake("sleep")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        started = time.monotonic()
        reply = client.request("POST", f"/runs/{run_id}/inspect")
        assert time.monotonic() - started < 2.0, "the reply did not wait for the job"
        assert reply.status == 202
        record = reply.json
        assert set(record) == JOB_KEYS
        assert record["schema"] == 1 and record["job"] == "inspect"
        assert record["state"] == "running" and record["error_code"] is None
        assert record["finished_at"] is None
        assert record["started_at"].endswith("+00:00")
        on_disk = json.loads((run_folder(home, run_id) / "job.json").read_text())
        # The reply never waits for the job's process, so its pid is null. The record gets the pid
        # once that process has started, before or after this read.
        assert record["pid"] is None
        assert on_disk["pid"] is None or type(on_disk["pid"]) is int
        assert {**on_disk, "pid": None} == {**record, "pid": None}
        got = client.request("GET", f"/runs/{run_id}/job")
        assert got.status == 200 and {**got.json, "pid": None} == {**record, "pid": None}
        assert client.request("POST", f"/runs/{run_id}/cancel").status == 202


def test_a_second_start_while_a_job_runs_gets_409_and_starts_nothing(home: Path, fake) -> None:
    fake("sleep")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        for phase in ("inspect", "apply"):
            assert_error(client.request("POST", f"/runs/{run_id}/{phase}"), 409, "HTTP_CONFLICT")
        record = client.request("GET", f"/runs/{run_id}/job").json
        assert record["job"] == "inspect" and record["state"] == "running"
        # Another run may run at the same time.
        other = new_run(home, CANARY_FIXTURE)
        assert client.request("POST", f"/runs/{other}/inspect").status == 202
        for each in (run_id, other):
            assert client.request("POST", f"/runs/{each}/cancel").status == 202
            assert client.wait_for_job(each)["state"] == "cancelled"


def test_a_double_click_makes_one_job(home: Path, fake) -> None:
    """Many starts at once, as a double click sends them: one 202, the rest 409."""
    from concurrent.futures import ThreadPoolExecutor

    fake("sleep")
    with in_process(home, command=FAKE) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE)
        with ThreadPoolExecutor(8) as pool:
            statuses = list(
                pool.map(lambda _: client.request("POST", f"/runs/{run_id}/inspect").status,
                         range(8))
            )  # fmt: skip
        assert sorted(statuses) == [202] + [409] * 7
        assert runner.running() == {run_id}
        assert client.request("POST", f"/runs/{run_id}/cancel").status == 202
        client.wait_for_job(run_id)


def test_a_finished_job_is_reported_done_with_its_times(home: Path, fake) -> None:
    fake("record")
    with in_process(home, command=FAKE) as (client, runner):
        run_id = new_run(home, CANARY_FIXTURE)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        record = client.wait_for_job(run_id)
        assert record["state"] == "done" and record["error_code"] is None
        assert record["finished_at"] >= record["started_at"]
        assert runner.running() == set()
        # The run is free again: the next phase may start.
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        assert client.wait_for_job(run_id)["job"] == "apply"


def test_a_real_inspect_and_apply_through_the_api(home: Path, key_env: None) -> None:
    with in_process(home) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        assert client.wait_for_job(run_id)["state"] == "done"
        bundle = run_folder(home, run_id) / "bundle"
        assert (bundle / "profile.json").is_file() and (bundle / "manifest.json").is_file()
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        record = client.wait_for_job(run_id)
        assert (record["job"], record["state"], record["error_code"]) == ("apply", "done", None)
        assert (bundle / "evidence_pack.pdf").is_file() and (bundle / "masked.csv").is_file()
        # Apply always deletes the web app's copy of the upload, and lineage says so.
        assert list((run_folder(home, run_id) / "raw").iterdir()) == []
        deleted = [e for e in lineage(bundle) if e["operation"] == "raw_file_deleted"]
        assert deleted and deleted[0]["parameters"]["when"] == "end_of_apply"


def ids_in(bundle: Path) -> set[str]:
    return {event["run_id"] for event in lineage(bundle)}


def test_one_run_id_on_the_screen_in_the_lineage_in_the_log_and_on_the_pack(
    home: Path, key_env: None
) -> None:
    """Slice 6, fix round 1, item 4. The store's id is what the web app shows."""
    with in_process(home) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        for phase in ("inspect", "apply"):
            assert client.request("POST", f"/runs/{run_id}/{phase}").status == 202
            assert client.wait_for_job(run_id)["state"] == "done"
        bundle = run_folder(home, run_id) / "bundle"
        assert ids_in(bundle) == {run_id}
        cover = pypdf.PdfReader(bundle / "evidence_pack.pdf").pages[0].extract_text()
        assert run_id in cover.replace("\n", "")


def test_an_older_run_whose_bundle_has_its_own_id_still_works(home: Path, key_env: None) -> None:
    """Runs made before the item above. The bundle keeps the id its lineage started with."""
    with in_process(home) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        folder = run_folder(home, run_id)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        assert client.wait_for_job(run_id)["state"] == "done"
        # The bundle as the older engine wrote it: the same Inspect with an id of its own.
        shutil.rmtree(folder / "bundle")
        raw = next((folder / "raw").iterdir())
        older = [
            *("run", "--input", str(raw), "--out", str(folder / "bundle")),
            *("--config", str(REPO_CONFIG), "--phase", "inspect", "--workspace", "local"),
            *("--inputs", str(folder / "inputs.json")),
        ]
        assert cli.main(older) == 0
        (own,) = ids_in(folder / "bundle")
        assert own != run_id and re.fullmatch("[0-9a-f]{32}", own)
        assert client.request("GET", f"/runs/{run_id}/review").status == 200
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        assert client.wait_for_job(run_id)["state"] == "done"
        assert ids_in(folder / "bundle") == {own}
        assert cli.main(["verify-lineage", str(folder / "bundle" / "lineage.jsonl")]) == 0
        assert client.request("DELETE", f"/runs/{run_id}").status == 200
        assert not folder.exists()


@pytest.mark.parametrize("bad", ["", "../../etc", "A" * 32, "a" * 31, "a" * 33, "a" * 32 + "\n"])
def test_a_run_id_of_any_other_shape_is_refused_and_never_echoed(
    bad: str, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    arguments = [
        *("run", "--input", str(CANARY_FIXTURE), "--out", str(tmp_path / "out")),
        *("--config", str(REPO_CONFIG), "--phase", "inspect", "--workspace", "local"),
        *("--as-of", "2026-10-31"),
    ]
    assert cli.main([*arguments, "--run-id", bad]) == 1
    said = "".join(capfd.readouterr())
    assert "[USAGE]" in said and (not bad.strip() or bad not in said)
    assert not (tmp_path / "out").exists()


def test_apply_takes_no_run_id(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    common = [
        *("run", "--input", str(CANARY_FIXTURE), "--out", str(tmp_path / "out")),
        *("--config", str(REPO_CONFIG), "--workspace", "local"),
    ]
    assert cli.main([*common, "--phase", "inspect", "--as-of", "2026-10-31"]) == 0
    assert cli.main([*common, "--phase", "apply", "--run-id", "a" * 32]) == 1
    assert "[RUN_INPUT_INVALID]" in capfd.readouterr().err


def lineage(bundle: Path) -> list[dict]:
    lines = (bundle / "lineage.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def test_a_second_inspect_after_one_finished_is_refused_and_job_json_is_kept(
    home: Path, key_env: None
) -> None:
    """Fix round 1, S2: a run takes one Inspect. The finished run's record stays as it is."""
    with in_process(home) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        assert client.wait_for_job(run_id)["state"] == "done"
        before = (run_folder(home, run_id) / "job.json").read_bytes()
        assert_error(client.request("POST", f"/runs/{run_id}/inspect"), 409, "HTTP_CONFLICT")
        assert (run_folder(home, run_id) / "job.json").read_bytes() == before


# --- Criterion 5: the CLI as a child process, its output never reaches a response ---


def test_the_job_runs_the_cli_with_fixed_paths_and_apply_deletes_the_raw_file(
    home: Path, fake
) -> None:
    marks = fake("record")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        folder = run_folder(home, run_id).resolve()
        client.request("POST", f"/runs/{run_id}/inspect")
        client.wait_for_job(run_id)
        inspect = json.loads((marks / "argv.json").read_text())
        # The fake child writes no bundle. A real Inspect does, and from slice 3b-1 the
        # engine writes the reviewed file from a saved review and checks it before Apply.
        real_inspect = [
            *("run", "--input", inspect[2], "--out", inspect[4], "--config", inspect[6]),
            *("--phase", "inspect", "--workspace", "local", "--inputs", inspect[12]),
        ]
        assert inspect[1:12:2] == real_inspect[1::2], "the flags read above"
        assert cli.main(real_inspect) == 0
        saved = client.request(
            "PUT", f"/runs/{run_id}/review", body=b'{"schema": 1, "columns": []}'
        )
        assert saved.status == 200, saved.body
        client.request("POST", f"/runs/{run_id}/apply")
        client.wait_for_job(run_id)
        apply = json.loads((marks / "argv.json").read_text())

    def flags(argv: list[str]) -> dict[str, str]:
        assert argv[0] == "run"
        pairs = argv[1:]
        return dict(zip(pairs[::2], pairs[1::2], strict=True))

    common = {
        "--input": str(folder / "raw" / CANARY_FIXTURE.name),
        "--out": str(folder / "bundle"),
        "--config": str(REPO_CONFIG.resolve()),
        "--workspace": "local",
    }
    assert flags(inspect) == {
        **common,
        "--phase": "inspect",
        "--inputs": str(folder / "inputs.json"),
        "--run-id": run_id,
    }
    assert flags(apply) == {
        **common,
        "--phase": "apply",
        "--raw-retention": "delete",
        "--columns": str(folder / "reviewed_columns.json"),
    }


def test_apply_without_a_reviewed_file_passes_no_columns_flag(home: Path, fake) -> None:
    marks = fake("record")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        client.wait_for_job(run_id)
        client.request("POST", f"/runs/{run_id}/apply")
        client.wait_for_job(run_id)
    apply = json.loads((marks / "argv.json").read_text())
    assert "--columns" not in apply and apply[apply.index("--raw-retention") + 1] == "delete"


def test_the_default_command_runs_the_engine_module_isolated() -> None:
    """`-I`: no PYTHON* variable, no user site, no working folder on the import path."""
    assert list(serve.ENGINE_COMMAND) == [sys.executable, "-I", "-m", "prepgate_engine"]


@pytest.mark.parametrize(
    ("layout", "why"),
    [
        ([], "no file"),
        (["a.csv", "b.csv"], "two files"),
        (["folder/"], "a folder"),
        (["link"], "a link"),
    ],
)
def test_a_raw_folder_without_exactly_one_file_fails_the_job_without_a_child(
    home: Path, fake, layout: list[str], why: str
) -> None:
    marks = fake("record")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home)
        raw = run_folder(home, run_id) / "raw"
        for name in layout:
            if name.endswith("/"):
                (raw / name).mkdir()
            elif name == "link":
                (raw / "link").symlink_to(CANARY_FIXTURE)
            else:
                (raw / name).write_text("loan_id\nL-1\n")
        reply = client.request("POST", f"/runs/{run_id}/inspect")
        assert reply.status == 202, why
        record = client.wait_for_job(run_id)
    assert (record["state"], record["error_code"]) == ("failed", "RAW_FILE_MISSING"), why
    assert not (marks / "argv.json").exists(), "no child was started"


def test_a_child_that_crashes_fails_the_job_and_the_server_lives_on(home: Path, fake) -> None:
    fake("crash")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        record = client.wait_for_job(run_id)
        assert (record["state"], record["error_code"]) == ("failed", "UNEXPECTED_ERROR")
        assert client.request("GET", "/health").status == 200


def test_the_childs_own_failure_code_is_the_jobs_error_code(home: Path, fake) -> None:
    fake("noisy_fail")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        record = client.wait_for_job(run_id)
    assert (record["state"], record["error_code"]) == ("failed", ErrorCode.RAW_FILE_CHANGED.value)


def test_a_code_the_engine_does_not_have_becomes_unexpected_error(home: Path, fake) -> None:
    fake("bad_code")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        record = client.wait_for_job(run_id)
    assert (record["state"], record["error_code"]) == ("failed", "UNEXPECTED_ERROR")


def test_a_command_that_cannot_start_fails_the_job(home: Path) -> None:
    missing = home.parent / "no-such-interpreter"
    with in_process(home, command=[str(missing)]) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        record = client.wait_for_job(run_id)
        assert (record["state"], record["error_code"]) == ("failed", "UNEXPECTED_ERROR")
        assert client.request("GET", "/health").status == 200


# --- Criterion 6: cancel, and the raw file after cancel or failure in Apply ---


def test_cancel_with_no_job_running_gets_409(home: Path) -> None:
    with in_process(home) as (client, _):
        run_id = new_run(home)
        assert_error(client.request("POST", f"/runs/{run_id}/cancel"), 409, "HTTP_CONFLICT")


def test_cancel_waits_until_the_cli_can_take_sigterm(home: Path, fake) -> None:
    """The CLI turns SIGTERM into its cancel path only once a step has started. A signal
    sent before that would kill it with nothing deleted, so the server holds it back."""
    marks = fake("slow_ready")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        reply = client.request("POST", f"/runs/{run_id}/cancel")
        assert reply.status == 202 and reply.json["state"] == "running"
        record = client.wait_for_job(run_id)
    assert (record["state"], record["error_code"]) == ("cancelled", "INTERRUPTED")
    assert (marks / "ready").exists(), "the signal came only after the first step started"


def test_cancel_during_apply_deletes_the_raw_file_and_lineage_records_it(
    home: Path, key_env: None
) -> None:
    with in_process(home) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        assert client.wait_for_job(run_id)["state"] == "done"
        assert client.request("POST", f"/runs/{run_id}/apply").status == 202
        assert client.request("POST", f"/runs/{run_id}/cancel").status == 202
        record = client.wait_for_job(run_id)
    assert (record["job"], record["state"], record["error_code"]) == (
        "apply",
        "cancelled",
        "INTERRUPTED",
    )
    folder = run_folder(home, run_id)
    assert list((folder / "raw").iterdir()) == [], "the raw file is gone"
    events = lineage(folder / "bundle")
    deleted = [e for e in events if e["operation"] == "raw_file_deleted"]
    assert len(deleted) == 1
    assert deleted[0]["parameters"]["when"] == "after_failure"
    assert deleted[0]["parameters"]["verified_absent"] is True
    assert any(e["operation"] == "step_failed" for e in events)
    assert not (folder / "bundle" / "masked.csv").exists(), "no partial export is offered"


def test_a_failure_during_apply_deletes_the_raw_file_and_lineage_records_it(
    home: Path, key_env: None
) -> None:
    with in_process(home, command=[sys.executable, str(FAILING_CLI)]) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        assert client.wait_for_job(run_id)["state"] == "done"
        client.request("POST", f"/runs/{run_id}/apply")
        record = client.wait_for_job(run_id)
        assert client.request("GET", "/health").status == 200
    assert (record["state"], record["error_code"]) == ("failed", "UNEXPECTED_ERROR")
    folder = run_folder(home, run_id)
    assert list((folder / "raw").iterdir()) == []
    events = lineage(folder / "bundle")
    failed = [e for e in events if e["operation"] == "step_failed"]
    assert failed and failed[0]["step"] == "fails_after_mask"
    deleted = [e for e in events if e["operation"] == "raw_file_deleted"]
    assert len(deleted) == 1 and deleted[0]["parameters"]["when"] == "after_failure"
    assert_no_sentinels([json.dumps(record), folder / "job.json"])


def test_stopping_the_server_cancels_its_jobs(home: Path, fake) -> None:
    marks = fake("sleep")
    with in_process(home, command=FAKE) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        client.request("POST", f"/runs/{run_id}/inspect")
        wait_until(lambda: (marks / "ready").exists())
    record = json.loads((run_folder(home, run_id) / "job.json").read_text())
    assert (record["state"], record["error_code"]) == ("cancelled", "INTERRUPTED")


def test_a_job_left_running_by_a_server_that_died_is_marked_failed_at_start(home: Path) -> None:
    run_id = new_run(home)
    stale = {
        "schema": 1,
        "job": "apply",
        "state": "running",
        "error_code": None,
        "started_at": "2026-12-01T10:00:00+00:00",
        "finished_at": None,
    }
    (run_folder(home, run_id) / "job.json").write_text(json.dumps(stale))
    with in_process(home) as (client, _):
        record = client.request("GET", f"/runs/{run_id}/job").json
    assert (record["state"], record["error_code"]) == ("failed", "INTERRUPTED")
    assert record["started_at"] == stale["started_at"] and record["finished_at"]


# --- Criterion 7: run ids, paths, body size ---


@pytest.mark.parametrize(
    "run_id",
    [
        "ABCDEF0123456789ABCDEF0123456789",  # upper case
        "abcdef0123456789abcdef012345678",  # 31
        "abcdef0123456789abcdef01234567890",  # 33
        "abcdef0123456789abcdef012345678g",
        "..",
        "%2e%2e",
        "not-hex",
        "abcdef0123456789abcdef0123456789/../x",
    ],
)
def test_a_run_id_that_is_not_32_lowercase_hex_is_404_before_any_path(
    home: Path, run_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[str] = []
    with in_process(home) as (client, runner):
        original = runner.run_folder
        monkeypatch.setattr(runner, "run_folder", lambda rid: built.append(rid) or original(rid))
        for method, route in (("GET", "job"), ("POST", "inspect"), ("POST", "cancel")):
            assert_error(client.request(method, f"/runs/{run_id}/{route}"), 404, "HTTP_NOT_FOUND")
    assert built == []


def test_a_folder_named_like_a_bad_run_id_is_never_read(home: Path) -> None:
    (home / "runs" / "not-hex").mkdir(parents=True)
    (home / "runs" / "not-hex" / "job.json").write_text('{"state": "running"}')
    with in_process(home) as (client, _):
        assert_error(client.request("GET", "/runs/not-hex/job"), 404, "HTTP_NOT_FOUND")


def test_an_unknown_run_folder_is_404(home: Path) -> None:
    with in_process(home) as (client, _):
        run_id = "0123456789abcdef0123456789abcdef"
        for method, route in (("GET", "job"), ("POST", "inspect"), ("POST", "apply"),
                              ("POST", "cancel")):  # fmt: skip
            assert_error(client.request(method, f"/runs/{run_id}/{route}"), 404, "HTTP_NOT_FOUND")
        assert not (home / "runs" / run_id).exists()


def test_a_run_folder_that_is_a_link_is_404(home: Path, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir()
    run_id = "0123456789abcdef0123456789abcdef"
    (home / "runs").mkdir(parents=True, exist_ok=True)
    (home / "runs" / run_id).symlink_to(target, target_is_directory=True)
    with in_process(home) as (client, _):
        assert_error(client.request("POST", f"/runs/{run_id}/inspect"), 404, "HTTP_NOT_FOUND")
    assert not (target / "job.json").exists()


def test_no_job_yet_is_404(home: Path) -> None:
    with in_process(home) as (client, _):
        run_id = new_run(home)
        assert_error(client.request("GET", f"/runs/{run_id}/job"), 404, "HTTP_NOT_FOUND")


def test_a_body_over_the_cap_is_413(home: Path) -> None:
    with in_process(home) as (client, _):
        run_id = new_run(home)
        body = b"x" * (serve.MAX_BODY_BYTES + 1)
        assert_error(client.request("POST", f"/runs/{run_id}/inspect", body=body), 413,
                     "HTTP_PAYLOAD_TOO_LARGE")  # fmt: skip
        assert not (run_folder(home, run_id) / "job.json").exists()
        small = client.request("POST", f"/runs/{run_id}/cancel", body=b"{}")
        assert_error(small, 409, "HTTP_CONFLICT")


def test_the_cap_is_no_larger_than_the_inputs_file_cap() -> None:
    assert serve.MAX_BODY_BYTES <= cli.MAX_INPUTS_FILE_BYTES


@pytest.mark.parametrize(
    "headers",
    [{"Content-Length": "abc"}, {"Content-Length": "-1"}, {"Transfer-Encoding": "chunked"}],
)
def test_a_body_of_unknown_size_is_refused(home: Path, headers: dict[str, str]) -> None:
    with in_process(home) as (client, _):
        reply = client.request("POST", "/health", headers=headers)
        assert reply.status in (400, 413)
        assert set(reply.json) == {"error_code", "message"}


def test_paths_come_only_from_home_the_run_id_and_fixed_names() -> None:
    """A static check: the server module builds no path from anything a request carries."""
    source = Path(serve.__file__).read_text(encoding="utf-8")
    for banned in ("unquote", "urlparse", "parse_qs", "os.path.join", "self.rfile.read()"):
        assert banned not in source, banned


# --- Criterion 8: every error is {"error_code", "message"} with a fixed sentence ---


def test_unknown_routes_and_methods_get_fixed_json(home: Path) -> None:
    with in_process(home) as (client, _):
        assert_error(client.request("GET", "/nowhere"), 404, "HTTP_NOT_FOUND")
        assert_error(client.request("GET", "/health?x=1"), 404, "HTTP_NOT_FOUND")
        assert_error(client.request("POST", "/health"), 405, "HTTP_METHOD_NOT_ALLOWED")
        run_id = new_run(home)
        assert_error(client.request("GET", f"/runs/{run_id}/inspect"), 405,
                     "HTTP_METHOD_NOT_ALLOWED")  # fmt: skip
        assert_error(client.request("DELETE", f"/runs/{run_id}/job"), 405,
                     "HTTP_METHOD_NOT_ALLOWED")  # fmt: skip


def test_a_path_holding_a_sentinel_is_not_echoed(home: Path) -> None:
    with in_process(home) as (client, _):
        for value in SENTINELS.values():
            path = "/runs/" + value.replace(" ", "_") + "/job"
            reply = client.request("GET", path)
            assert_error(reply, 404, "HTTP_NOT_FOUND")
        assert_no_sentinels(client.seen)


@pytest.mark.parametrize(
    "request_bytes",
    [
        b"GARBAGE " + SENTINELS["pan"].encode() + b"\r\n\r\n",
        b"GET /health HTTP/9.9." + SENTINELS["mobile"].encode() + b"\r\n\r\n",
        b"BREW /" + SENTINELS["email"].encode() + b" HTTP/1.1\r\nHost: x\r\n\r\n",
    ],
)
def test_a_malformed_request_gets_fixed_json_and_no_echo(home: Path, request_bytes: bytes) -> None:
    with in_process(home) as (client, _):
        reply = client.raw(request_bytes)
        head, _, body = reply.partition(b"\r\n\r\n")
        assert head.startswith(b"HTTP/1.0 4") or head.startswith(b"HTTP/1.0 5"), head[:40]
        parsed = json.loads(body)
        assert set(parsed) == {"error_code", "message"}
        assert serve.MESSAGES.get(parsed["message"]) == parsed["error_code"]
        assert b"text/html" not in head
        assert_no_sentinels([reply])
        assert client.request("GET", "/health").status == 200


def test_every_message_is_a_fixed_plain_sentence() -> None:
    assert all(code.startswith("HTTP_") for code in serve.MESSAGES.values())
    for message in serve.MESSAGES:
        assert message.endswith(".") and "{" not in message and chr(0x2014) not in message


def test_a_handler_that_raises_gets_500_and_the_server_lives_on(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with in_process(home) as (client, runner):

        def boom(run_id: str) -> None:
            raise ValueError(SENTINELS["pan"])

        run_id = new_run(home)
        monkeypatch.setattr(runner, "job", boom)
        reply = client.request("GET", f"/runs/{run_id}/job")
        assert_error(reply, 500, "HTTP_INTERNAL_ERROR")
        assert_no_sentinels([reply.body])
        assert client.request("GET", "/health").status == 200


def test_a_job_json_that_is_not_the_contracts_shape_is_not_served(home: Path) -> None:
    run_id = new_run(home)
    record = {"schema": 1, "job": "inspect", "state": "done", "error_code": None,
              "started_at": "2026-12-01T10:00:00+00:00", "finished_at": "2026-12-01T10:00:01+00:00",
              "extra": SENTINELS["pan"]}  # fmt: skip
    (run_folder(home, run_id) / "job.json").write_text(json.dumps(record))
    with in_process(home) as (client, _):
        reply = client.request("GET", f"/runs/{run_id}/job")
    assert_error(reply, 500, "HTTP_INTERNAL_ERROR")
    assert_no_sentinels([reply.body])


# --- The server's own log: events and numbers only ---


def test_the_server_log_names_no_path_header_or_column(home: Path, key_env: None) -> None:
    with server_process(home) as running:
        client = running.client
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("GET", "/health", host="evil.example")
        client.request("GET", "/runs/" + SENTINELS["pan"] + "/job")
        client.request("POST", f"/runs/{run_id}/inspect")
        client.wait_for_job(run_id)
        _, err, _ = running.stop()
    for line in err.splitlines():
        event = json.loads(line)
        assert set(event) <= {
            "event",
            "level",
            "ts",
            "status",
            "code",
            "phase",
            "run_id",
            "port",
            "record_written",
        }
    assert "evil.example" not in err and str(home) not in err and "loan_amount" not in err
    assert_no_sentinels([err])


def test_the_console_script_has_the_serve_command(home: Path) -> None:
    done = subprocess.run(
        [str(CONSOLE_SCRIPT), "serve", "--help"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0 and "--web-origin" in done.stdout


def test_home_runs_folder_is_made_when_missing(tmp_path: Path) -> None:
    home = tmp_path / "fresh" / "home"
    with in_process(home) as (client, _):
        assert client.request("GET", "/health").status == 200
    assert (home / "runs").is_dir()


def test_a_bad_config_stops_the_server_from_starting(
    home: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    broken = tmp_path / "config"
    shutil.copytree(REPO_CONFIG, broken)
    (broken / "retention" / "raw_file.yaml").write_text("version: 1\nraw_file: {}\n")
    code = cli.main(["serve", "--home", str(home), "--config", str(broken), "--port", "0"])
    assert code == 1
    assert "[CONFIG_VALUE_INVALID]" in capfd.readouterr().err


def test_serve_with_no_flags_uses_the_repo_folders_from_the_engine_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The web shell starts the engine with `cd engine && uv run prepgate-engine serve`."""
    monkeypatch.delenv("PREPGATE_HOME", raising=False)
    engine = Path(__file__).parents[1]
    monkeypatch.chdir(engine)
    args = cli._parser().parse_args(["serve"])
    assert (engine / args.config).resolve() == (engine.parent / "config").resolve()
    assert args.home is None
    assert serve.resolve_home(args.home) == (engine.parent / ".local" / "prepgate").resolve()
    assert (args.port, args.web_origin) == (8787, "http://127.0.0.1:3000")
    monkeypatch.setenv("PREPGATE_HOME", "/somewhere/else")
    assert serve.resolve_home(None) == Path("/somewhere/else")
