# SPDX-License-Identifier: Apache-2.0
"""S5. Pinned bytes for the default seed.

A change in Python or in the generator that shifts the bytes fails here. The fix is then a
deliberate one: bump the generator version and pin the new hashes in the same commit.
"""

import hashlib
import sys
from pathlib import Path

from conftest import SEED
from prepgate_synth import __version__

PINNED_FOR = ("0.1.2", 20261127, (3, 12))  # generator version, seed, Python minor version
GOLDEN = {
    "defects_2k.csv": "963cae351ae1c22bdd93dc30f80aad80b2abce99555954227f406158f68e5bdf",
    "clean_small_utf8.csv": "b7626b218e8d45a2ad45abdb4e282ed9dbafd60703f9f794c3753e73d2550420",
    "corpus_01.csv": "549aef5c882eb181ad752f9c6753aa6164e03a25ee872434a9ed8875bca60c4d",
}


def test_default_seed_bytes_are_the_pinned_bytes(ci_dir: Path) -> None:
    assert (__version__, SEED, sys.version_info[:2]) == PINNED_FOR
    got = {name: hashlib.sha256((ci_dir / name).read_bytes()).hexdigest() for name in GOLDEN}
    assert got == GOLDEN
