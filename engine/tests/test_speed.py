# SPDX-License-Identifier: Apache-2.0
"""A speed tripwire, not a benchmark. Spec AC 27 gives Inspect and Apply three minutes
together on the demo engine for the 100,000-row tape. Inspect alone takes a few seconds
on a laptop, so a bound of 30 seconds fails only on a regression of about sevenfold.
On a CI runner the bound is tripled, as for the other speed tests.

Slice 2a-ii: Inspect now runs every check of the catalogue, and the bound is the same.

Slice 3a-1, decision 13: Inspect also detects PII. On two threads the 100,000-row tape
must stay under 15 seconds in all, and detection itself (which now also does the type
inference the profile used to do) under 8. Both bounds are tripled on a CI runner.
"""

import json
import time
from pathlib import Path

import pytest

from helpers import REPO_CONFIG, read_manifest
from prepgate_engine import cli

BOUND_SECONDS = 30.0


def timed_inspect(source: Path, work: Path) -> tuple[float, dict]:
    facts = read_manifest(source)["file"]
    (work / "in").mkdir(parents=True)
    (work / "in" / source.name).write_bytes(source.read_bytes())
    arguments = [
        "run",
        *("--input", str(work / "in" / source.name)),
        *("--out", str(work / "out")),
        *("--config", str(REPO_CONFIG)),
        *("--phase", "inspect"),
        *("--workspace", "ws-speed"),
        *("--as-of", facts["as_of_date"]),
        *("--outcome", facts["outcome"]["column"]),
        *("--outcome-meaning", facts["outcome"]["meaning"]),
    ]
    started = time.perf_counter()
    assert cli.main(arguments) == 0
    seconds = time.perf_counter() - started
    findings = json.loads((work / "out" / "findings.json").read_text())
    # The time below includes the checks. With no reviewed columns file, a role-based
    # check runs only where a header gives a high-band suggestion: all 42 on the CSV,
    # fewer on the workbook, whose headers leave some roles unmapped.
    summary = findings["summary"]
    assert summary["checks_ran"] + summary["checks_not_run"] == 42
    assert summary["checks_ran"] >= 28 and summary["findings_ok"] > 150
    return seconds, json.loads((work / "out" / "profile.json").read_text())


@pytest.mark.slow
@pytest.mark.parametrize(
    ("name", "rows", "columns"),
    [("nbfc_retail_100k.csv", 100000, 42), ("psb_mis_extract.xlsx", 20000, 43)],
)
def test_inspect_speed_tripwire(
    demo_dir: Path, tmp_path: Path, name: str, rows: int, columns: int
) -> None:
    seconds, profile = timed_inspect(demo_dir / name, tmp_path)
    print(f"MEASURED Inspect of {name}, all checks: {seconds:.2f} s")
    assert (profile["file"]["data_rows"], profile["file"]["columns"]) == (rows, columns)
    # Tripled on CI, as for the two-thread test below (N1). On 10 Dec 2026 this took
    # 4.3 s on a laptop and 30.6 s on a shared runner, so 30 s on CI was no margin.
    import os

    slack = 3.0 if os.environ.get("CI") else 1.0
    assert seconds < BOUND_SECONDS * slack


TWO_THREAD_BOUND_SECONDS = 15.0
DETECT_BOUND_SECONDS = 8.0


@pytest.mark.slow
def test_inspect_with_detection_holds_the_budget_on_two_threads(
    demo_dir: Path, tmp_path: Path
) -> None:
    """Criterion J. A subprocess, because the thread count is read when Polars loads."""
    import os
    import subprocess
    import sys
    from datetime import datetime

    source = demo_dir / "nbfc_retail_100k.csv"
    facts = read_manifest(source)["file"]
    arguments = [
        str(Path(sys.executable).parent / "prepgate-engine"),
        "run",
        *("--input", str(source), "--out", str(tmp_path / "out"), "--config", str(REPO_CONFIG)),
        *("--phase", "inspect", "--workspace", "ws-speed", "--as-of", facts["as_of_date"]),
        *("--outcome", facts["outcome"]["column"]),
        *("--outcome-meaning", facts["outcome"]["meaning"]),
    ]
    started = time.perf_counter()
    done = subprocess.run(
        arguments,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "POLARS_MAX_THREADS": "2"},
    )
    seconds = time.perf_counter() - started
    assert done.returncode == 0
    stamps: dict[tuple[str, str], datetime] = {}
    for line in done.stderr.splitlines():
        event = json.loads(line)
        if event["event"] in ("step_started", "step_completed"):
            stamps[(event["step"], event["event"])] = datetime.fromisoformat(event["ts"])
    detect = (
        stamps[("detect_pii", "step_completed")] - stamps[("detect_pii", "step_started")]
    ).total_seconds()
    print(f"MEASURED Inspect on two threads: {seconds:.2f} s in all, detect_pii {detect:.2f} s")
    # Tripled on CI on purpose (N1). A shared runner has two slow cores and noisy
    # neighbours, and this is a tripwire for a regression of several times over, not a
    # benchmark. The step time is read from log time stamps, which are wall-clock.
    slack = 3.0 if os.environ.get("CI") else 1.0
    assert seconds < TWO_THREAD_BOUND_SECONDS * slack
    assert detect < DETECT_BOUND_SECONDS * slack
