# SPDX-License-Identifier: Apache-2.0
"""Spec AC 23, skeleton level: the CLI completes a run with the network off."""

import json
import os
import subprocess
import sys
from pathlib import Path

from helpers import REPO_CONFIG

GUARD_DIR = Path(__file__).parent / "no_network"
# Slice 2a-i: Inspect is real now (ingest, profile, role suggestions), so the run needs
# the engine's real config folder and an as-of date.
FIXTURE_CONFIG = REPO_CONFIG
CONSOLE_SCRIPT = Path(sys.executable).parent / "prepgate-engine"


def guarded_env(marker: Path) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("PREPGATE_")}
    env["PYTHONPATH"] = str(GUARD_DIR)
    env["PREPGATE_NETWORK_GUARD_MARKER"] = str(marker)
    return env


def test_guard_really_blocks_sockets(tmp_path: Path) -> None:
    """Control. Without it, a guard that never loaded would make the next test pass."""
    probes = [
        "import socket; socket.socket()",
        "import socket; socket.create_connection(('127.0.0.1', 9))",
        "import socket; socket.getaddrinfo('example.invalid', 80)",
        "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9/')",
    ]
    for probe in probes:
        done = subprocess.run(
            [sys.executable, "-c", probe],
            env=guarded_env(tmp_path / "marker"),
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode != 0, probe
        assert "NetworkBlocked" in done.stderr, probe


def test_inspect_cli_runs_with_network_off_and_writes_profile_and_columns(tmp_path: Path) -> None:
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "tape.csv").write_bytes(b"loan_id,amount\nL-1,100\n")
    out = tmp_path / "out"
    marker = tmp_path / "guard-was-loaded"
    env = guarded_env(marker)

    done = subprocess.run(
        [
            str(CONSOLE_SCRIPT),
            "run",
            *("--input", str(tmp_path / "in" / "tape.csv")),
            *("--out", str(out)),
            *("--config", str(FIXTURE_CONFIG)),
            *("--phase", "inspect"),
            *("--workspace", "ws-offline"),
            *("--as-of", "2026-10-31"),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert marker.exists(), "the socket guard was not loaded in the CLI process"
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["status"] == "ok"
    assert (out / "lineage.jsonl").is_file()
    assert (out / "manifest.json").is_file()
    # Spec AC 23, Inspect part: the whole Inspect bundle is written with the network off.
    profile = json.loads((out / "profile.json").read_text())
    assert [column["name"] for column in profile["columns"]] == ["loan_id", "amount"]
    assert sorted(json.loads((out / "columns.json").read_text())) == ["amount", "loan_id"]

    verify = subprocess.run(
        [
            str(CONSOLE_SCRIPT),
            "verify-lineage",
            str(out / "lineage.jsonl"),
            *("--manifest", str(out / "manifest.json")),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert verify.returncode == 0, verify.stdout
    assert verify.stdout.startswith("OK 9 events, head ")
