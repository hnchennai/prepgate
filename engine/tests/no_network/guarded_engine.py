# SPDX-License-Identifier: Apache-2.0
"""The CLI with the network guard loaded first. Not a test file.

A job runs Python with `-I`, which ignores PYTHONPATH, so the guard in `sitecustomize.py`
cannot reach it that way. `serve_guarded.py` makes this file the job command instead: it
loads the guard by its path, then runs the CLI with the arguments the server gave.
"""

import runpy
import sys
from pathlib import Path

runpy.run_path(str(Path(__file__).with_name("sitecustomize.py")))

from prepgate_engine.cli import entry  # noqa: E402

entry(sys.argv[1:])
