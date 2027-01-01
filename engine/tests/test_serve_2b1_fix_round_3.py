# SPDX-License-Identifier: Apache-2.0
"""Slice 2b-1 fix round 3. Synthetic data only."""

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from canary.sentinels import CANARY_FIXTURE
from prepgate_engine import serve
from serve_helpers import child_env, in_process, new_run, run_folder
from test_serve_2b1 import raw_files, read_json, record, verify, write_job
from test_serve_2b1_fix_round_1 import (
    APPLY_STARTED,
    append,
    copy_bundle,
    disposal,
    done_inspect_long_ago,
    inspected,
)
from test_serve_2b1_fix_round_2 import late


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


@pytest.fixture
def key_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in child_env().items():
        monkeypatch.setenv(name, value)


# --- R1. A raw/ that cannot be read is never taken for an empty one ---


def test_r1_an_unreadable_raw_folder_is_left_until_it_can_be_read(home: Path) -> None:
    run_id = new_run(home, CANARY_FIXTURE)
    now = datetime.now(UTC)
    write_job(home, run_id, record("inspect", "done", started=now, finished=now))
    folder = run_folder(home, run_id)
    raw = folder / "raw"
    with in_process(home) as (_, runner):
        os.chmod(raw, 0)
        try:
            runner.sweep()
        finally:
            os.chmod(raw, 0o700)
        assert not (folder / "expired.json").exists(), "nothing happens early"
        assert not (folder / "raw_deletion.json").exists()
        assert len(raw_files(home, run_id)) == 1
    with in_process(home, clock=late()):
        pass
    assert raw_files(home, run_id) == []
    assert read_json(folder / "expired.json")["raw_deleted"] is True
    assert read_json(folder / "raw_deletion.json")["verified_absent"] is True


def test_r1_a_raw_folder_unreadable_after_the_delete_is_not_called_gone(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = new_run(home, CANARY_FIXTURE)
    done_inspect_long_ago(home, run_id)
    raw = run_folder(home, run_id) / "raw"
    original = serve._delete_raw

    def then_unreadable(folder: Path, names: list[str]):
        (raw / "left.csv").write_bytes(b"a\n1\n")  # a file the next check cannot see
        result = original(folder, names)
        os.chmod(raw, 0)
        return result

    monkeypatch.setattr(serve, "_delete_raw", then_unreadable)
    try:
        with in_process(home):
            pass
    finally:
        os.chmod(raw, 0o700)
    assert read_json(run_folder(home, run_id) / "expired.json")["raw_deleted"] is not True


# --- N1. A failed Apply's tail ends in a real disposal shape ---


def _forged_raw_file(**changes: object) -> dict:
    return {"step": "raw_file", "operation": "raw_file_deleted", **changes}


@pytest.mark.parametrize(
    "tail",
    [
        pytest.param(
            [APPLY_STARTED, {"step": "detect_pii", "operation": "x", "column": "c"},
             _forged_raw_file(column="c", parameters={"anything": "x"})],
            id="kill_between_steps_forged",
        ),
        pytest.param(
            [APPLY_STARTED, {"step": "raw_file", "operation": "OK fake", "parameters": {}}],
            id="weird_op",
        ),
        pytest.param([APPLY_STARTED, _forged_raw_file(parameters={})], id="junk_parameters"),
    ],
)  # fmt: skip
def test_n1_a_failed_apply_ending_in_no_real_disposal_is_broken(
    home: Path, key_env: None, capfd: pytest.CaptureFixture[str], tmp_path: Path, tail: list
) -> None:
    _, original = inspected(home)
    path = copy_bundle(original, tmp_path)
    append(path, tail)
    code, out = verify(path, capfd)
    assert code == 1 and out.startswith("BROKEN"), out


def test_n1_an_apply_killed_between_steps_then_the_server_s_disposal_verifies(
    home: Path, key_env: None, capfd: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _, original = inspected(home)
    path = copy_bundle(original, tmp_path)
    append(
        path,
        [APPLY_STARTED, {"step": "review", "operation": "x"}, disposal("after_job")],
    )
    code, out = verify(path, capfd)
    assert code == 3 and "a failed Apply" in out, out


# --- N2. An empty raw/ is verified absent in raw_deletion.json too ---


def test_n2_already_absent_is_verified_in_raw_deletion_json(home: Path) -> None:
    run_id = new_run(home)
    done_inspect_long_ago(home, run_id)
    with in_process(home):
        pass
    folder = run_folder(home, run_id)
    deletion = read_json(folder / "raw_deletion.json")
    assert (deletion["reason"], deletion["verified_absent"]) == ("already_absent", True)
    assert read_json(folder / "expired.json")["raw_deleted"] is True
