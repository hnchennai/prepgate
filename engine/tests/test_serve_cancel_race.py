# SPDX-License-Identifier: Apache-2.0
"""A cancel that lands while the child is still writing its first `step_started` line.

CI once ended such a job `failed` instead of `cancelled`. `serve_lingering_stderr`
holds the child inside that write, so the window is certain, not a matter of timing.
Synthetic data only.
"""

import sys
from pathlib import Path

import pytest

from canary.sentinels import CANARY_FIXTURE
from serve_helpers import FAKE_CHILD, TESTS, child_env, in_process, new_run, run_folder
from test_serve_2b1 import INPUTS, raw_files, read_json

LINGERING_CLI = [sys.executable, str(TESTS / "serve_lingering_cli.py")]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


@pytest.fixture
def key_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in child_env().items():
        monkeypatch.setenv(name, value)


def assert_cancelled_and_disposed(home: Path, run_id: str, job: dict) -> None:
    assert (job["state"], job["error_code"]) == ("cancelled", "INTERRUPTED"), job
    assert raw_files(home, run_id) == []


def test_a_cancel_inside_the_fake_child_s_first_write_ends_cancelled(
    home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marks = tmp_path / "marks"
    marks.mkdir()
    monkeypatch.setenv("FAKE_CHILD_DIR", str(marks))
    monkeypatch.setenv("FAKE_CHILD_MODE", "sleep")
    monkeypatch.setenv("FAKE_CHILD_LINGER", "1")
    with in_process(home, command=[sys.executable, str(FAKE_CHILD)]) as (client, _):
        run_id = new_run(home, CANARY_FIXTURE)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        assert client.request("POST", f"/runs/{run_id}/cancel").status == 202
        job = client.wait_for_job(run_id)
    assert_cancelled_and_disposed(home, run_id, job)
    deletion = read_json(run_folder(home, run_id) / "raw_deletion.json")
    assert (deletion["when"], deletion["verified_absent"]) == ("after_job", True)


@pytest.mark.parametrize("phase", ["inspect", "apply"])
def test_a_cancel_inside_the_cli_s_first_write_ends_cancelled(
    home: Path, key_env: None, phase: str
) -> None:
    """The real CLI, Inspect and Apply: a person who presses Cancel at once."""
    run_id = new_run(home, CANARY_FIXTURE, INPUTS)
    if phase == "apply":
        with in_process(home) as (client, _):
            client.request("POST", f"/runs/{run_id}/inspect")
            assert client.wait_for_job(run_id)["state"] == "done"
    with in_process(home, command=LINGERING_CLI) as (client, _):
        assert client.request("POST", f"/runs/{run_id}/{phase}").status == 202
        assert client.request("POST", f"/runs/{run_id}/cancel").status == 202
        job = client.wait_for_job(run_id)
    assert_cancelled_and_disposed(home, run_id, job)
