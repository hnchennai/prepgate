# SPDX-License-Identifier: Apache-2.0
"""The delete records the web's tests read (slice 5b fix round 1, item 20) are the ones the
engine writes. Run it with `PREPGATE_WRITE_FIXTURE=1` to write the fixture again.
"""

import json
import os
from pathlib import Path

import pytest

from prepgate_engine import run_delete, serve
from serve_helpers import in_process, run_folder
from test_serve_delete import a_run

FIXTURE = Path(__file__).parents[2] / "web/tests/fixtures/delete-records/engine.json"
AT = "2026-12-26T10:00:00+00:00"


def engine_records(home: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """One record of each kind, from `DELETE /runs/{id}` itself. Ids and times are fixed."""
    (home / "runs").mkdir(parents=True)
    monkeypatch.setattr(serve, "_now", lambda: AT)
    ids = {"deleted": "d" * 32, "not_confirmed": "e" * 32, "not_finished": "f" * 32}
    records: dict[str, object] = {}
    with in_process(home) as (client, _):
        for kind, run_id in ids.items():
            run_folder(home, a_run(home)).rename(run_folder(home, run_id))
            if kind == "not_confirmed":
                raw = next((run_folder(home, run_id) / "raw").iterdir())
                os.link(raw, home / "second-name.csv")

            def refuse(*args: object) -> None:
                raise OSError

            with monkeypatch.context() as patch:
                if kind == "not_finished":
                    patch.setattr(run_delete, "set_aside", refuse)
                client.request("DELETE", f"/runs/{run_id}")
                path = home / "deleted-runs" / f"{run_id}.json"
                records[kind] = json.loads(path.read_bytes())
    return records


def test_the_webs_fixture_is_what_the_engine_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = engine_records(tmp_path / "home", monkeypatch)
    assert {kind: record["state"] for kind, record in records.items()} == {
        "deleted": "deleted",
        "not_confirmed": "deleted",
        "not_finished": "not_finished",
    }
    if os.environ.get("PREPGATE_WRITE_FIXTURE") == "1":
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(records, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    assert json.loads(FIXTURE.read_bytes()) == records
