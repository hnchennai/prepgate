# SPDX-License-Identifier: Apache-2.0
import tomllib
from pathlib import Path

import prepgate_engine


def test_version_is_exposed_and_matches_pyproject() -> None:
    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    assert prepgate_engine.__version__ == "0.1.0"
    assert pyproject["project"]["version"] == prepgate_engine.__version__
