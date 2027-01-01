# SPDX-License-Identifier: Apache-2.0
"""Slice 2b-1 fix round 2.

Each lineage case runs a real Inspect with a bundle (or a real failed Apply), then the
real sweep, then the real `verify-lineage`, and asserts the exit code. Synthetic data only.
"""

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from canary.sentinels import CANARY_FIXTURE
from helpers import REPO_CONFIG
from prepgate_engine import serve
from prepgate_engine.lineage import read_events
from serve_helpers import child_env, in_process, new_run, run_folder
from test_serve_2b1 import INPUTS, LIMIT, Clock, raw_files, read_json, upload, verify
from test_serve_2b1_fix_round_1 import (
    APPLY_STARTED,
    append,
    copy_bundle,
    disposal,
    done_inspect_long_ago,
    inspected,
)

TESTS = Path(__file__).parent


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


@pytest.fixture
def key_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in child_env().items():
        monkeypatch.setenv(name, value)


def late() -> Clock:
    clock = Clock()
    clock.offset = LIMIT * 2
    return clock


def tail(path: Path) -> list[dict]:
    """The events after the manifest, as (operation, when, reason)."""
    count = read_json(path.parent / "manifest.json")["lineage_event_count"]
    return [
        (e["operation"], e["parameters"].get("when"), e["parameters"].get("reason"))
        for e in read_events(path)[count:]
    ]


def expired(home: Path, run_id: str) -> object:
    return read_json(run_folder(home, run_id) / "expired.json")["raw_deleted"]


# --- R1. Honest server output reads as an unanchored tail (exit 3), never BROKEN ---


@pytest.mark.parametrize("extra", ["second_file", "folder", "symlink"])
def test_r1_a_sweep_of_a_raw_folder_holding_more_than_the_upload_verifies(
    home: Path,
    key_env: None,
    capfd: pytest.CaptureFixture[str],
    tmp_path: Path,
    extra: str,
) -> None:
    run_id, path = inspected(home)
    raw = run_folder(home, run_id) / "raw"
    target = tmp_path / "target.csv"
    target.write_bytes(b"a\n1\n")
    if extra == "second_file":
        (raw / "aa.csv").write_bytes(b"b\n2\n")
    elif extra == "folder":
        (raw / "dir").mkdir()
    else:
        (raw / "lnk").symlink_to(target)
    with in_process(home, clock=late()) as (_, runner):
        runner.sweep()  # a second pass adds nothing
    left = sorted(p.name for p in raw.iterdir())
    events = tail(path)
    if extra == "second_file":
        assert left == []
        assert events == [("raw_file_deleted", "idle_limit", None)] * 2
    else:
        assert left == (["dir"] if extra == "folder" else ["lnk"])
        assert sorted(events) == [
            ("raw_file_deleted", "idle_limit", None),
            ("raw_file_not_deleted", "idle_limit", "not_a_regular_file"),
        ]
        assert target.exists(), "a link is never followed"
    assert expired(home, run_id) is True, "every regular file is gone"
    code, out = verify(path, capfd)
    assert code == 3, out
    assert f"{len(events)} events after the manifest" in out


def test_r1_a_done_inspect_whose_raw_folder_is_already_empty_is_recorded(
    home: Path, key_env: None, capfd: pytest.CaptureFixture[str]
) -> None:
    run_id, path = inspected(home)
    for file in raw_files(home, run_id):
        file.unlink()
    with in_process(home):
        pass
    assert expired(home, run_id) is True
    assert tail(path) == [("raw_file_not_deleted", "idle_limit", "already_absent")]
    assert not (run_folder(home, run_id) / "raw_deletion.json").exists()
    code, out = verify(path, capfd)
    assert code == 3, out


def test_r1_a_retry_that_keeps_failing_after_a_crash_is_recorded_once(
    home: Path, key_env: None, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, path = inspected(home)
    (upload_path,) = raw_files(home, run_id)
    original = serve._delete_raw

    def crash(raw: Path, names: list[str]):
        raise RuntimeError

    monkeypatch.setattr(serve, "_delete_raw", crash)
    with in_process(home, clock=late()):
        pass
    assert expired(home, run_id) is None, "marked in progress, then the crash"
    assert tail(path) == []
    monkeypatch.setattr(serve, "_delete_raw", original)
    keeper = home.parent / "keeper"
    os.link(upload_path, keeper)  # a second name: the delete is refused
    with in_process(home, clock=late()) as (_, runner):
        runner.sweep()
        runner.sweep()
    assert tail(path) == [("raw_file_not_deleted", "idle_limit", "other_links")], "once"
    assert expired(home, run_id) is False
    assert verify(path, capfd)[0] == 3
    keeper.unlink()
    with in_process(home, clock=late()):
        pass
    assert tail(path) == [
        ("raw_file_not_deleted", "idle_limit", "other_links"),
        ("raw_file_deleted", "idle_limit", None),
    ]
    assert expired(home, run_id) is True and raw_files(home, run_id) == []
    assert verify(path, capfd)[0] == 3


# The real CLI with an Apply step that gives the upload a second name, then fails. The
# CLI's own delete after the failure is then refused and recorded with no `when`.
LINKS_THEN_FAILS = """
import os, sys
from prepgate_engine import cli
from prepgate_engine.context import Phase
from prepgate_engine.steps import default_pipeline
args = sys.argv[1:]

class LinksThenFails:
    name = "links_then_fails"
    phase = Phase.APPLY

    def run(self, ctx):
        os.link(args[args.index("--input") + 1], os.environ["KEEPER"])
        raise ValueError

pipeline = default_pipeline()
pipeline.insert_after("mask", LinksThenFails())
cli.entry(args, pipeline=pipeline)
"""


def test_r1_a_failed_apply_whose_own_delete_failed_then_the_server_retries_verifies(
    home: Path, key_env: None, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI's own `raw_file_not_deleted` has no `when`. It is honest output too."""
    keeper = home.parent / "keeper"
    monkeypatch.setenv("KEEPER", str(keeper))
    with in_process(home, command=[sys.executable, "-c", LINKS_THEN_FAILS]) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE, INPUTS)
        client.request("POST", f"/runs/{run_id}/inspect")
        assert client.wait_for_job(run_id)["state"] == "done"
        client.request("POST", f"/runs/{run_id}/apply")
        assert client.wait_for_job(run_id)["state"] == "failed"
    path = run_folder(home, run_id) / "bundle" / "lineage.jsonl"
    assert tail(path)[0] == ("phase_started", None, None)
    assert tail(path)[-2:] == [
        ("raw_file_not_deleted", None, "other_links"),
        ("raw_file_not_deleted", "after_job", "other_links"),
    ]
    code, out = verify(path, capfd)
    assert code == 3, out
    keeper.unlink()
    with in_process(home) as (_, runner):
        runner.sweep()
    assert tail(path)[-1] == ("raw_file_deleted", "after_job", None)
    assert raw_files(home, run_id) == []
    code, out = verify(path, capfd)
    assert code == 3 and "a failed Apply" in out, out


# --- R2. expired.json says null while the deletion is in progress ---


def test_r2_raw_deleted_is_null_while_the_file_is_being_deleted(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = new_run(home, CANARY_FIXTURE)
    done_inspect_long_ago(home, run_id)
    seen: list[object] = []
    original = serve._delete_raw

    def watched(raw: Path, names: list[str]):
        seen.append(expired(home, run_id))
        return original(raw, names)

    monkeypatch.setattr(serve, "_delete_raw", watched)
    with in_process(home):
        pass
    assert seen == [None]
    assert expired(home, run_id) is True


# --- N1. A retry keeps the job that left the file ---


def test_n1_a_retry_on_a_run_the_sheets_route_refused_keeps_job_sheets(home: Path) -> None:
    run_id = upload(home, "empty.csv", b"")
    keeper = home.parent / "keeper"
    os.link(raw_files(home, run_id)[0], keeper)
    with in_process(home) as (client, _):
        assert client.request("POST", f"/runs/{run_id}/sheets").status == 422
    deletion = run_folder(home, run_id) / "raw_deletion.json"
    assert (read_json(deletion)["job"], read_json(deletion)["verified_absent"]) == (
        "sheets",
        False,
    )
    keeper.unlink()
    with in_process(home):
        pass
    assert raw_files(home, run_id) == []
    record = read_json(deletion)
    assert (record["job"], record["when"], record["verified_absent"]) == (
        "sheets",
        "after_job",
        True,
    )


# --- N2. A failure of the start-up work as a whole has its own event ---


def test_n2_a_failed_recovery_logs_its_own_event(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(self):
        raise RuntimeError

    monkeypatch.setattr(serve.JobRunner, "_recover_stale_jobs", broken)
    with caplog.at_level(logging.INFO, logger="prepgate_engine"), in_process(home):
        pass
    messages = [record.getMessage() for record in caplog.records]
    assert "recovery_failed" in messages
    assert "sweep_failed" not in messages


# --- N4. A step_failed in a tail is the pipeline's own shape ---


@pytest.mark.parametrize(
    "failed",
    [
        pytest.param({"column": "aadhaar"}, id="a_column"),
        pytest.param({"parameters": {"code": "X", "exc_type": "Y", "note": "Z"}}, id="a_key"),
        pytest.param({"parameters": {"code": "X"}}, id="a_missing_key"),
    ],
)
def test_n4_a_step_failed_off_its_shape_is_broken(
    home: Path,
    key_env: None,
    capfd: pytest.CaptureFixture[str],
    tmp_path: Path,
    failed: dict,
) -> None:
    _, original = inspected(home)
    path = copy_bundle(original, tmp_path)
    step_failed = {
        "step": "mask",
        "operation": "step_failed",
        "parameters": {"code": "X", "exc_type": "Y"},
        **failed,
    }
    append(path, [APPLY_STARTED, step_failed, disposal("after_failure")])
    code, out = verify(path, capfd)
    assert code == 1 and out.startswith("BROKEN"), out


# --- N5. A signal while the server starts never cuts a deletion from its record ---

SIGNAL_DURING_START = """
import os, signal, sys, threading, time
from pathlib import Path
from prepgate_engine import serve
home, config = sys.argv[1:3]
original = serve._delete_raw
def slow(raw, names):
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(0.3)
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(0.3)
    return original(raw, names)
serve._delete_raw = slow
runner = serve.JobRunner(Path(home), Path(config))
with serve._stop_signals():
    try:
        runner.open()
    except KeyboardInterrupt:
        print("stopped", flush=True)
"""


def test_n5_a_signal_while_the_first_sweep_deletes_waits_for_its_record(home: Path) -> None:
    run_id = new_run(home, CANARY_FIXTURE)
    done_inspect_long_ago(home, run_id)
    result = subprocess.run(
        [sys.executable, "-c", SIGNAL_DURING_START, str(home), str(REPO_CONFIG)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert "stopped" in result.stdout, result.returncode
    folder = run_folder(home, run_id)
    assert raw_files(home, run_id) == []
    record = json.loads((folder / "raw_deletion.json").read_bytes())
    assert (record["when"], record["verified_absent"]) == ("idle_limit", True)
    assert expired(home, run_id) is True


def test_n5_open_lets_no_route_in_before_it_returns(home: Path) -> None:
    gate = threading.Event()
    seen: list[bool] = []
    runner = serve.JobRunner(home, REPO_CONFIG)
    original = runner.sweep

    def sweep() -> None:
        seen.append(runner._closed)
        gate.set()
        original()

    runner.sweep = sweep  # type: ignore[method-assign]
    runner.open()
    try:
        assert gate.is_set() and seen[0] is True
        assert runner._closed is False
    finally:
        runner.shutdown()
