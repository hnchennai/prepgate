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
    # Slice 3b-1: Inspect's residual preview adds an event per column and a summary.
    assert verify.stdout.startswith("OK 12 events, head ")


# --- Slice 0b-1: the local server, criterion 10 ---


def listen_only_env(marker: Path) -> dict[str, str]:
    from serve_helpers import child_env

    env = child_env(
        {
            "PYTHONPATH": str(GUARD_DIR),
            "PREPGATE_NETWORK_GUARD_MARKER": str(marker),
            "PREPGATE_NETWORK_GUARD_LISTEN_ONLY": "1",
        }
    )
    return env


def test_the_listen_only_guard_blocks_every_way_out(tmp_path: Path) -> None:
    """Control. The server's guard allows a socket bound to 127.0.0.1, nothing else."""
    env = listen_only_env(tmp_path / "marker")
    allowed = "import socket; s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen()"
    done = subprocess.run(
        [sys.executable, "-c", allowed], env=env, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    probes = [
        "import socket; socket.socket().bind(('0.0.0.0', 0))",
        "import socket; socket.socket().bind(('', 0))",
        "import socket; socket.socket().connect(('127.0.0.1', 9))",
        "import socket; socket.socket().connect_ex(('127.0.0.1', 9))",
        "import socket; socket.socket(type=socket.SOCK_DGRAM).sendto(b'x', ('127.0.0.1', 9))",
        "import socket; socket.socket(type=socket.SOCK_DGRAM).sendmsg([b'x'], [], 0, "
        "('127.0.0.1', 9))",
        "import socket; socket.create_connection(('127.0.0.1', 9))",
        "import socket; socket.getaddrinfo('example.invalid', 80)",
        "import socket; socket.gethostbyaddr('127.0.0.1')",
        "import socket; socket.getfqdn('127.0.0.1')",
        "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9/')",
    ]
    for probe in probes:
        done = subprocess.run(
            [sys.executable, "-c", probe], env=env, capture_output=True, text=True, check=False
        )
        assert done.returncode != 0, probe
        assert "NetworkBlocked" in done.stderr, probe


GUARDED_SERVER = (sys.executable, str(GUARD_DIR / "serve_guarded.py"))


def test_the_server_and_its_jobs_run_inspect_and_apply_with_the_network_off(
    tmp_path: Path,
) -> None:
    """Apply runs every step, the evidence pack included. Jobs run Python with `-I`, so
    the guard reaches them through `guarded_engine.py`, and its marker proves it did."""
    from serve_helpers import new_run, run_folder, server_process

    home = tmp_path / "home"
    home.mkdir()
    marker = tmp_path / "guard-was-loaded"
    tape = tmp_path / "tape.csv"
    tape.write_bytes(b"loan_id,amount\nL-1,100\nL-2,250\n")
    with server_process(home, env=listen_only_env(marker), launcher=GUARDED_SERVER) as running:
        assert marker.exists(), "the guard was loaded in the server process"
        client = running.client
        run_id = new_run(home, tape, {"as_of_date": "2026-10-31"})
        for phase in ("inspect", "apply"):
            marker.unlink()
            assert client.request("POST", f"/runs/{run_id}/{phase}").status == 202
            record = client.wait_for_job(run_id)
            assert (record["job"], record["state"]) == (phase, "done"), record
            assert marker.exists(), "the guard was loaded in the job's process too"
        _, err, code = running.stop()
    assert code == 0, err[-300:]
    bundle = run_folder(home, run_id) / "bundle"
    assert (bundle / "profile.json").is_file() and (bundle / "evidence_pack.pdf").is_file()
    assert list((run_folder(home, run_id) / "raw").iterdir()) == []
