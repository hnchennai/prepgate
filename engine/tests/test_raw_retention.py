# SPDX-License-Identifier: Apache-2.0
"""Slice 5a, decision 3: what Apply does with the raw input file it was given.

Spec "raw file life", AC 13, scenarios 7, 8 and 10, decisions D22 and D30. `keep` is the
command-line default: the local input is never deleted, and lineage says "not deleted,
local run". `delete` removes the input at the end of Apply, and also when Apply fails or
is cancelled, through the storage adapter, verifies it is gone and records the deletion
in lineage. Made-up data only.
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

from apply_helpers import WORKSPACE, inspect, set_key, write_tape
from canary.sentinels import CANARY_FIXTURE, SENTINELS, find_sentinels
from helpers import REPO_CONFIG, config_with
from prepgate_engine import cli
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.lineage import read_events, verify_chain
from prepgate_engine.steps import default_pipeline


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    set_key(monkeypatch)


def upload(tmp_path: Path) -> Path:
    return write_tape(tmp_path / "in", CANARY_FIXTURE.read_text(encoding="utf-8"), "canary.csv")


def apply_args(source: Path, out: Path, *extra: str, config: Path = REPO_CONFIG) -> list[str]:
    return [
        "run",
        *("--input", str(source), "--out", str(out), "--config", str(config)),
        *("--phase", "apply", "--workspace", WORKSPACE),
        *extra,
    ]


def raw_events(out: Path) -> list[dict]:
    return [e for e in read_events(out / "lineage.jsonl") if e["operation"].startswith("raw_file")]


def run_apply(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], *extra: str, pipeline=None, config=None
) -> tuple[int, Path, Path, str]:
    source, out = upload(tmp_path), tmp_path / "out"
    inspect(source, out, config=config or REPO_CONFIG)
    capfd.readouterr()
    code = cli.main(
        apply_args(source, out, *extra, config=config or REPO_CONFIG), pipeline=pipeline
    )
    return code, source, out, capfd.readouterr().err


class Boom:
    """A step that fails with a cell value in its message, after the mask step."""

    name, phase = "boom", Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        raise RuntimeError("cannot handle " + SENTINELS["mobile"])


class Cancel:
    name, phase = "cancel", Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        raise KeyboardInterrupt


def test_keep_is_the_default_the_input_is_untouched_and_lineage_says_so(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    code, source, out, _ = run_apply(tmp_path, capfd)
    assert code == 0
    assert source.read_bytes() == CANARY_FIXTURE.read_bytes()
    (event,) = raw_events(out)
    assert (event["step"], event["operation"]) == ("raw_file", "raw_file_not_deleted")
    assert event["parameters"] == {"reason": "local_run", "retention": "keep"}


def test_keep_given_as_a_flag_is_the_same(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    code, source, out, _ = run_apply(tmp_path, capfd, "--raw-retention", "keep")
    assert code == 0 and source.exists()
    assert [e["operation"] for e in raw_events(out)] == ["raw_file_not_deleted"]


def test_delete_removes_the_input_after_apply_verifies_it_and_records_it(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    data = CANARY_FIXTURE.read_bytes()
    neighbour = write_tape(tmp_path / "in", "keep me\n", "other.csv")
    code, source, out, _ = run_apply(tmp_path, capfd, "--raw-retention", "delete")
    assert code == 0
    assert not source.exists(), "spec scenario 7: the raw file is gone"
    assert neighbour.read_text() == "keep me\n", "nothing else is deleted"
    assert sorted(p.name for p in (tmp_path / "in").iterdir()) == ["other.csv"]
    (event,) = raw_events(out)
    assert (event["step"], event["operation"]) == ("raw_file", "raw_file_deleted")
    params = event["parameters"]
    assert params["sha256"] == hashlib.sha256(data).hexdigest()
    assert params["size_bytes"] == len(data)
    assert params["verified_absent"] is True and params["when"] == "end_of_apply"
    assert params["deleted_at"].endswith("+00:00")
    # The deletion is part of the finished run: the chain and the manifest hold it.
    assert cli.main(["verify-lineage", str(out / "lineage.jsonl")]) == 0
    assert (out / "manifest.json").exists()


def test_delete_also_removes_the_input_when_apply_fails_and_leaks_nothing(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    pipeline = default_pipeline()
    pipeline.insert_after("mask", Boom())
    code, source, out, err = run_apply(
        tmp_path, capfd, "--raw-retention", "delete", pipeline=pipeline
    )
    assert code == 1
    assert not source.exists(), "spec scenario 10: the raw file is still deleted"
    manifest = json.loads((out / "manifest.json").read_text())
    assert "scores.json" not in manifest["files"], "the manifest is still Inspect's own"
    events = read_events(out / "lineage.jsonl")
    operations = [e["operation"] for e in events]
    assert operations[-2:] == ["step_failed", "raw_file_deleted"]
    assert events[-1]["parameters"]["when"] == "after_failure"
    assert events[-1]["parameters"]["verified_absent"] is True
    assert verify_chain(out / "lineage.jsonl").ok
    assert not find_sentinels([err, out])


def test_delete_also_removes_the_input_when_apply_is_cancelled(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    pipeline = default_pipeline()
    pipeline.insert_after("standardise", Cancel())
    code, source, out, _ = run_apply(
        tmp_path, capfd, "--raw-retention", "delete", pipeline=pipeline
    )
    assert code == 130
    assert not source.exists()
    assert raw_events(out)[-1]["parameters"]["when"] == "after_failure"


def test_keep_leaves_the_input_when_apply_fails(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    pipeline = default_pipeline()
    pipeline.insert_after("mask", Boom())
    code, source, out, _ = run_apply(tmp_path, capfd, pipeline=pipeline)
    assert code == 1 and source.exists()
    assert raw_events(out) == []


def test_the_config_can_set_delete_and_the_flag_wins_over_it(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    edited = config_with(
        tmp_path, {"retention/raw_file.yaml": [("retention: keep", "retention: delete")]}
    )
    code, source, out, _ = run_apply(tmp_path / "a", capfd, config=edited)
    assert code == 0 and not source.exists()
    assert raw_events(out)[0]["parameters"]["retention"] == "delete"
    code, source, out, _ = run_apply(
        tmp_path / "b", capfd, "--raw-retention", "keep", config=edited
    )
    assert code == 0 and source.exists()


def test_an_input_changed_after_apply_read_it_is_not_deleted_and_the_run_fails(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    class Swap:
        name, phase = "swap", Phase.APPLY

        def run(self, ctx: RunContext) -> RunContext:
            assert ctx.raw is not None
            path = Path(ctx.raw.storage.root) / ctx.raw.key  # type: ignore[attr-defined]
            path.write_text("another file now\n", encoding="utf-8")
            return ctx

    pipeline = default_pipeline()
    pipeline.insert_after("score", Swap())
    code, source, out, err = run_apply(
        tmp_path, capfd, "--raw-retention", "delete", pipeline=pipeline
    )
    assert code == 1 and "[RAW_FILE_CHANGED]" in err
    assert source.read_text() == "another file now\n", "a file that is not the upload stays"
    reasons = [e["parameters"].get("reason") for e in raw_events(out)]
    assert reasons and set(reasons) == {"changed_since_read"}


def test_an_apply_refused_before_it_starts_deletes_nothing(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """A refused review writes nothing, and the same folder takes the corrected file. So
    the input stays for that second try."""
    source, out = upload(tmp_path), tmp_path / "out"
    inspect(source, out)
    columns = json.loads((out / "columns.json").read_text())
    columns["customer_name"]["masking_action"] = "keep"
    reviewed = tmp_path / "reviewed.json"
    reviewed.write_text(json.dumps(columns), encoding="utf-8")
    capfd.readouterr()
    code = cli.main(
        apply_args(source, out, "--raw-retention", "delete", "--columns", str(reviewed))
    )
    assert code == 1 and "[KEEP_NEEDS_REASON]" in capfd.readouterr().err
    assert source.exists()


def test_delete_refuses_an_input_given_as_a_link_and_deletes_nothing(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source, out = upload(tmp_path), tmp_path / "out"
    inspect(source, out)
    link = tmp_path / "link.csv"
    link.symlink_to(source)
    capfd.readouterr()
    code = cli.main(apply_args(link, out, "--raw-retention", "delete"))
    assert code == 1 and "[RAW_DELETE_REFUSED]" in capfd.readouterr().err
    assert source.exists() and link.is_symlink()
    assert raw_events(out) == []


def test_raw_retention_is_an_apply_setting_only(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source = upload(tmp_path)
    arguments = [
        "run",
        *("--input", str(source), "--out", str(tmp_path / "out"), "--config", str(REPO_CONFIG)),
        *("--phase", "inspect", "--workspace", WORKSPACE, "--as-of", "2026-10-31"),
        *("--raw-retention", "delete"),
    ]
    assert cli.main(arguments) == 1
    assert "[USAGE]" in capfd.readouterr().err
    assert source.exists() and not (tmp_path / "out").exists()
    assert cli.main([*arguments[:-1], "sometimes"]) == 2


# --- fix round 1, S1: delete never follows a link and never removes a second name ---


class SwapForLink:
    """After `score`, the input is replaced by a link to an identical sibling."""

    name, phase = "swap_link", Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        assert ctx.raw is not None
        path = Path(ctx.raw.storage.root) / ctx.raw.key  # type: ignore[attr-defined]
        backup = path.with_name("backup.csv")
        backup.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(backup)
        return ctx


class LinkAgain:
    """After `score`, a second hard link to the input is made."""

    name, phase = "link_again", Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        assert ctx.raw is not None
        path = Path(ctx.raw.storage.root) / ctx.raw.key  # type: ignore[attr-defined]
        os.link(path, path.with_name("second-name.csv"))
        return ctx


def test_s1_a_link_swapped_in_after_the_start_is_not_followed(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    pipeline = default_pipeline()
    pipeline.insert_after("score", SwapForLink())
    code, source, out, err = run_apply(
        tmp_path, capfd, "--raw-retention", "delete", pipeline=pipeline
    )
    assert code == 1 and "[RAW_FILE_CHANGED]" in err
    backup = source.with_name("backup.csv")
    assert backup.read_bytes() == CANARY_FIXTURE.read_bytes(), "the link's target stays"
    assert source.is_symlink(), "the link itself is left as the swap made it"
    records = raw_events(out)
    assert [e["operation"] for e in records] == ["raw_file_not_deleted"] * len(records)
    assert {e["parameters"]["reason"] for e in records} == {"changed_since_read"}


def test_s1_an_input_with_a_second_hard_link_is_refused_before_apply(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source, out = upload(tmp_path), tmp_path / "out"
    inspect(source, out)
    second = source.with_name("second-name.csv")
    os.link(source, second)
    capfd.readouterr()
    assert cli.main(apply_args(source, out, "--raw-retention", "delete")) == 1
    assert "[RAW_FILE_HAS_LINKS]" in capfd.readouterr().err
    assert source.exists() and second.exists()
    assert raw_events(out) == []


def test_s1_a_hard_link_made_during_apply_stops_the_delete_and_says_so(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    pipeline = default_pipeline()
    pipeline.insert_after("score", LinkAgain())
    code, source, out, err = run_apply(
        tmp_path, capfd, "--raw-retention", "delete", pipeline=pipeline
    )
    assert code == 1 and "[RAW_FILE_HAS_LINKS]" in err
    assert source.exists() and source.with_name("second-name.csv").exists()
    assert {e["parameters"]["reason"] for e in raw_events(out)} == {"other_links"}
    assert not [e for e in raw_events(out) if e["operation"] == "raw_file_deleted"]


# --- fix round 1, S2: SIGTERM cancels like Ctrl-C, so `delete` still deletes ---

CHILD = """
import sys
import time
from pathlib import Path

from prepgate_engine import cli
from prepgate_engine.context import Phase
from prepgate_engine.steps import default_pipeline


class Wait:
    name, phase = "wait", Phase.APPLY

    def run(self, ctx):
        Path(sys.argv[1]).write_text("in the step", encoding="utf-8")
        time.sleep(60)
        return ctx


pipeline = default_pipeline()
pipeline.insert_after("mask", Wait())
cli.entry(sys.argv[2:], pipeline=pipeline)
"""


def test_s2_sigterm_during_apply_deletes_the_raw_file_and_records_it(tmp_path: Path) -> None:
    """`docker stop` and a web app's cancel send SIGTERM. The run takes the cancel path."""
    source, out = upload(tmp_path), tmp_path / "out"
    inspect(source, out)
    marker, script = tmp_path / "waiting", tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    command = [sys.executable, str(script), str(marker)]
    command += apply_args(source, out, "--raw-retention", "delete")
    child = subprocess.Popen(
        command, env=os.environ.copy(), stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    deadline = time.monotonic() + 60
    while not marker.exists() and child.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert marker.exists(), "the child reached the waiting step"
    child.send_signal(signal.SIGTERM)
    _, err = child.communicate(timeout=60)
    assert child.returncode == 130, err.decode()[-300:]
    assert b"[INTERRUPTED]" in err
    assert not source.exists(), "the cancel path deleted the raw file"
    last = raw_events(out)[-1]
    assert last["operation"] == "raw_file_deleted"
    assert last["parameters"]["when"] == "after_failure"
    assert verify_chain(out / "lineage.jsonl").ok


# --- fix round 2, R2: a file renamed over the input while it is hashed is not deleted ---


def test_r2_a_file_renamed_over_the_input_during_the_hash_is_not_deleted(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from prepgate_engine.storage import LocalFolderStorage

    armed: list[bool] = []

    class Arm:
        name, phase = "arm", Phase.APPLY

        def run(self, ctx: RunContext) -> RunContext:
            armed.append(True)
            return ctx

    def racing(original):
        def hashed(self, key, *args):
            digest = original(self, key, *args)
            if armed and key.endswith(".csv"):
                # Another file, same bytes, takes the input's name while it is hashed.
                path = self.root / key
                other = path.with_name("other.csv")
                other.write_bytes(path.read_bytes())
                os.replace(other, path)
                armed.clear()
            return digest

        return hashed

    monkeypatch.setattr(LocalFolderStorage, "sha256", racing(LocalFolderStorage.sha256))
    if hasattr(LocalFolderStorage, "sha256_open"):
        monkeypatch.setattr(
            LocalFolderStorage, "sha256_open", racing(LocalFolderStorage.sha256_open)
        )
    pipeline = default_pipeline()
    pipeline.insert_after("score", Arm())
    code, source, out, err = run_apply(
        tmp_path, capfd, "--raw-retention", "delete", pipeline=pipeline
    )
    assert code == 1 and "[RAW_FILE_CHANGED]" in err
    assert source.read_bytes() == CANARY_FIXTURE.read_bytes(), "the renamed-in file stays"
    assert not [e for e in raw_events(out) if e["operation"] == "raw_file_deleted"]
    assert {e["parameters"]["reason"] for e in raw_events(out)} == {"changed_since_read"}
