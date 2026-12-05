# SPDX-License-Identifier: Apache-2.0
"""Command line: build a fixture set, or verify a file against its manifest."""

import argparse
import sys
from pathlib import Path

from prepgate_synth import __version__
from prepgate_synth.fixtures import DEFAULT_SEED, SETS, build_set
from prepgate_synth.manifest import verify
from prepgate_synth.tape import GeneratorError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="prepgate-synth",
        description="Synthetic loan tapes for PrepGate tests and the demo. All data is invented.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="write a fixture set and its manifests")
    build.add_argument("--set", dest="set_name", choices=sorted(SETS), required=True)
    build.add_argument("--out", type=Path, required=True)
    build.add_argument("--seed", type=int, default=DEFAULT_SEED)
    check = commands.add_parser("verify", help="check a data file against its manifest")
    check.add_argument("file", type=Path)
    args = parser.parse_args(argv)

    if args.command == "build":
        if args.out.is_file() or any(parent.is_file() for parent in args.out.parents):
            sys.stdout.write("FAIL: --out must be a folder, not a file\n")
            return 2
        args.out.mkdir(parents=True, exist_ok=True)
        try:
            written = build_set(args.set_name, args.out, args.seed)
        except GeneratorError:
            # The reason is a broken promise of the manifest. No partial set is usable.
            sys.stdout.write("FAIL: the generator stopped. Do not use any file from this build.\n")
            return 3
        for path in written:
            sys.stdout.write(f"wrote {path.name}\n")
        return 0
    if not args.file.exists():
        sys.stdout.write("FAIL: data file is missing\n")
        return 1
    problems = verify(args.file)
    for line in problems:
        sys.stdout.write(f"FAIL: {line}\n")
    if not problems:
        sys.stdout.write(f"OK: {args.file.name} matches its manifest\n")
    return 1 if problems else 0


def entry() -> None:
    raise SystemExit(main())
