# SPDX-License-Identifier: Apache-2.0
"""Fixture sets are built once per test session, through the generator's public entry."""

import time
from pathlib import Path

import pytest

SEED = 20261127
CI_FILES = (
    "defects_2k.csv",
    "clean_small_utf8.csv",
    "clean_small_utf8_bom.csv",
    "clean_small_cp1252.csv",
    "clean_small_semicolon.csv",
    "messy_layout.xlsx",
    *(f"corpus_{k:02d}.csv" for k in range(1, 11)),
)
DEMO_FILES = ("nbfc_retail_100k.csv", "psb_mis_extract.xlsx")
TIMES: dict[str, float] = {}


@pytest.fixture(scope="session")
def ci_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from prepgate_synth.fixtures import build_set

    out = tmp_path_factory.mktemp("ci")
    start = time.perf_counter()
    build_set("ci", out, SEED)
    TIMES["ci"] = time.perf_counter() - start
    return out


@pytest.fixture(scope="session")
def demo_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from prepgate_synth.fixtures import build_fixture

    out = tmp_path_factory.mktemp("demo")
    for name in ("nbfc_retail_100k", "psb_mis_extract"):
        start = time.perf_counter()
        build_fixture(name, out, SEED)
        TIMES[name] = time.perf_counter() - start
    return out
