# SPDX-License-Identifier: Apache-2.0
"""The real CLI, its stderr lingering inside the first `step_started` write
(`serve_lingering_stderr`). Not a test file.
Usage: python serve_lingering_cli.py <cli arguments...>
"""

import sys

import serve_lingering_stderr
from prepgate_engine import cli

if __name__ == "__main__":
    serve_lingering_stderr.install()
    cli.entry(sys.argv[1:])
