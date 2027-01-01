# SPDX-License-Identifier: Apache-2.0
"""`prepgate-engine serve` whose jobs load the network guard too. Not a test file.

Run with this folder on PYTHONPATH, so the guard is loaded in the server itself. The jobs
still run Python with `-I`. Their command is `guarded_engine.py`, which loads the guard
by its path before the CLI starts. The arguments are those of `prepgate-engine`.
"""

import sys
from pathlib import Path

from prepgate_engine import cli, serve

serve.ENGINE_COMMAND = (sys.executable, "-I", str(Path(__file__).with_name("guarded_engine.py")))
cli.entry(sys.argv[1:])
