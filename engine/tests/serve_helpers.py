# SPDX-License-Identifier: Apache-2.0
"""Shared pieces of the local server tests (slice 0b-1). Synthetic data only.

Two ways to run the server:
- `in_process`: the server object in a thread of the test process. Jobs still run the
  CLI, or a fake of it, as a child process.
- `ServerProcess`: `prepgate-engine serve` as its own process, so its log output can be
  read whole. The canary, leak and no-network tests use this one.
"""

import contextlib
import http.client
import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from apply_helpers import KEY_HEX
from helpers import REPO_CONFIG
from prepgate_engine import serve

TESTS = Path(__file__).parent
FAKE_CHILD = TESTS / "serve_fake_child.py"
FAILING_CLI = TESTS / "serve_failing_cli.py"
CONSOLE_SCRIPT = Path(sys.executable).parent / "prepgate-engine"
WEB_ORIGIN = "http://127.0.0.1:3000"
JOB_KEYS = {
    "schema",
    "job",
    "state",
    "error_code",
    "started_at",
    "finished_at",
    "step",
    "rows",
    "pid",
}
WAIT_SECONDS = 120.0


@dataclass
class Reply:
    status: int
    body: bytes
    headers: dict[str, str]

    @property
    def json(self) -> dict:
        return json.loads(self.body)


@dataclass
class Client:
    port: int
    seen: list[bytes] = field(default_factory=list)

    def request(
        self,
        method: str,
        path: str,
        *,
        host: str | None = None,
        origin: str | None = None,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Reply:
        """One request. Host is `127.0.0.1:<port>` unless given. Every body is kept in
        `seen`, so a test can search all of them at the end."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", host if host is not None else f"127.0.0.1:{self.port}")
            if origin is not None:
                conn.putheader("Origin", origin)
            for key, value in (headers or {}).items():
                conn.putheader(key, value)
            if body is not None:
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
            response = conn.getresponse()
            reply = Reply(response.status, response.read(), dict(response.getheaders()))
        finally:
            conn.close()
        self.seen.append(reply.body)
        return reply

    def raw(self, data: bytes) -> bytes:
        """Send bytes as they are and return what came back. For malformed requests."""
        import socket

        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as sock:
            sock.sendall(data)
            chunks = []
            while chunk := sock.recv(65536):
                chunks.append(chunk)
        reply = b"".join(chunks)
        self.seen.append(reply)
        return reply

    def wait_for_job(self, run_id: str, timeout: float = WAIT_SECONDS) -> dict:
        """Poll the job until it is no longer running."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            reply = self.request("GET", f"/runs/{run_id}/job")
            assert reply.status == 200, reply.body
            if reply.json["state"] != "running":
                return reply.json
            time.sleep(0.05)
        raise AssertionError("the job did not finish in time")


def new_run(home: Path, raw: Path | None = None, inputs: dict | None = None) -> str:
    """A run folder as the web app would make it: raw/ with one file and inputs.json."""
    run_id = uuid.uuid4().hex
    folder = home / "runs" / run_id
    (folder / "raw").mkdir(parents=True)
    if raw is not None:
        (folder / "raw" / raw.name).write_bytes(raw.read_bytes())
    if inputs is not None:
        (folder / "inputs.json").write_text(json.dumps(inputs), encoding="utf-8")
    return run_id


def run_folder(home: Path, run_id: str) -> Path:
    return home / "runs" / run_id


@contextlib.contextmanager
def in_process(
    home: Path,
    *,
    command: Sequence[str] | None = None,
    config: Path = REPO_CONFIG,
    web_origin: str = WEB_ORIGIN,
    **runner_options: object,
) -> Iterator[tuple[Client, "serve.JobRunner"]]:
    """The server in a thread of this process, on a port the system picks. As `serve`
    does it: the port is bound, then the runner takes the home folder's lock.
    `runner_options` go to the runner: a `clock`, or `sweep_seconds` (slice 2b-1)."""
    if command is not None:
        runner_options["command"] = command
    runner = serve.JobRunner(home, config, **runner_options)  # type: ignore[arg-type]
    server = serve.make_server(runner, port=0, web_origin=web_origin)
    runner.open()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Client(server.server_address[1]), runner
    finally:
        server.shutdown()
        server.server_close()
        runner.shutdown(timeout=WAIT_SECONDS)
        thread.join(5)


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The workspace key of the local workspace comes from the environment, so no test
    writes a key file into the home folder of the person running it."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("PREPGATE_")}
    env["PREPGATE_WORKSPACE_KEY_LOCAL"] = KEY_HEX
    env.update(extra or {})
    return env


@dataclass
class ServerProcess:
    process: subprocess.Popen
    client: Client
    stdout_first: str
    log_path: Path

    def stop(self) -> tuple[str, str, int]:
        """SIGTERM, then everything the server printed, and its exit code."""
        self.process.send_signal(signal.SIGTERM)
        out, _ = self.process.communicate(timeout=WAIT_SECONDS)
        err = self.log_path.read_text(encoding="utf-8")
        return self.stdout_first + out, err, self.process.returncode


@contextlib.contextmanager
def server_process(
    home: Path,
    *,
    config: Path = REPO_CONFIG,
    env: dict[str, str] | None = None,
    extra_args: Sequence[str] = (),
    launcher: Sequence[str] = (str(CONSOLE_SCRIPT),),
) -> Iterator[ServerProcess]:
    """`prepgate-engine serve` as its own process on a port the system picks. Its log
    goes to a file beside the home folder, so a long run never fills a pipe. `launcher`
    is the command that takes the `prepgate-engine` arguments."""
    log_path = home.parent / f"{home.name}-server.log"
    log = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        [
            *launcher,
            "serve",
            *("--home", str(home)),
            *("--config", str(config)),
            *("--port", "0"),
            *extra_args,
        ],
        env=env if env is not None else child_env(),
        stdout=subprocess.PIPE,
        stderr=log,
        text=True,
    )
    log.close()
    assert process.stdout is not None
    first = process.stdout.readline()
    try:
        assert first, log_path.read_text(encoding="utf-8")
        listening = json.loads(first)
        assert listening["status"] == "listening", first
        yield ServerProcess(process, Client(int(listening["port"])), first, log_path)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=30)
