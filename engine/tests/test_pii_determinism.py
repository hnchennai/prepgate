# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-1, criterion K: `columns.json`, `profile.json` and the gate report are byte
for byte the same on two runs and on any number of threads.

Detection counts in parallel. A count that depended on the order rows were read in, or
a top value picked among ties by chance, would show here.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import REPO_CONFIG, read_manifest

CONSOLE_SCRIPT = Path(sys.executable).parent / "prepgate-engine"
FILES = ("corpus_06.csv", "defects_2k.csv", "messy_layout.xlsx")


def run(arguments: list[str], threads: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(CONSOLE_SCRIPT), *arguments],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "POLARS_MAX_THREADS": threads},
    )


@pytest.mark.parametrize("name", FILES)
def test_columns_profile_and_gate_report_are_byte_identical_across_runs_and_threads(
    ci_dir: Path, ci_bundles: dict[str, Path], tmp_path: Path, name: str
) -> None:
    source = ci_dir / name
    manifest = source.with_suffix(".manifest.json")
    facts = read_manifest(source)["file"]
    reports: list[bytes] = []
    for threads in ("1", "4"):
        out = tmp_path / f"threads-{threads}"
        arguments = [
            "run",
            *("--input", str(source), "--out", str(out), "--config", str(REPO_CONFIG)),
            *("--phase", "inspect", "--workspace", "ws-gate", "--as-of", facts["as_of_date"]),
        ]
        if facts["sheet"]:
            arguments += ["--sheet", facts["sheet"]]
        if facts["outcome"]:
            arguments += ["--outcome", facts["outcome"]["column"]]
            arguments += ["--outcome-meaning", facts["outcome"]["meaning"]]
        done = run(arguments, threads)
        assert done.returncode == 0, done.stderr[-300:]
        for written in ("columns.json", "profile.json", "findings.json"):
            assert (out / written).read_bytes() == (ci_bundles[name] / written).read_bytes(), (
                written,
                threads,
            )
        gate = ["gate", "--bundle", str(out), "--manifest", str(manifest)]
        gated = run([*gate, "--config", str(REPO_CONFIG)], threads)
        assert gated.returncode == 0, gated.stdout
        reports.append((out / "pii_gate_report.json").read_bytes())
    assert reports[0] == reports[1]
    assert b'"pii_stats"' in (ci_bundles[name] / "columns.json").read_bytes()
