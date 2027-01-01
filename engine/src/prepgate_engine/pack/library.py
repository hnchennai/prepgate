# SPDX-License-Identifier: Apache-2.0
"""Loads WeasyPrint, which draws the pack with Pango from the system.

On a Mac, Homebrew's own Python looks for libraries in Homebrew's folders. The Python uv
brings does not, so it did not find a Pango that was there (slice 6, fix round 3). So while
WeasyPrint loads, and only then, `ctypes` is told to look in Homebrew's two folders. It
reads the variable at each search. So it is set here and not by the caller: macOS takes
`DYLD_*` away whenever a program of its own, such as `/bin/sh`, stands in between.

`python -I -m prepgate_engine.pack.library` is the check `./prepgate` makes before a start.
"""

import contextlib
import ctypes.util
import os
import sys
from collections.abc import Iterator
from types import ModuleType

HOMEBREW = ("/opt/homebrew/lib", "/usr/local/lib")
_SEARCH = "DYLD_FALLBACK_LIBRARY_PATH"
# What the check answers with. tools/prepare.mjs has the words for each.
NOT_FOUND = 3
FOUND_NOT_LOADED = 4


@contextlib.contextmanager
def _homebrew_too() -> Iterator[None]:
    if sys.platform != "darwin":
        yield
        return
    saved = os.environ.get(_SEARCH)
    os.environ[_SEARCH] = ":".join((*HOMEBREW, "/usr/lib"))
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop(_SEARCH, None)
        else:
            os.environ[_SEARCH] = saved


def load_weasyprint() -> ModuleType:
    with _homebrew_too():
        import weasyprint
    return weasyprint


def check() -> int:
    """0 when it loads. An `OSError` is a library of the system: Pango, or one it needs."""
    try:
        load_weasyprint()
    except OSError:
        with _homebrew_too():
            return FOUND_NOT_LOADED if ctypes.util.find_library("pango-1.0") else NOT_FOUND
    return 0


if __name__ == "__main__":
    sys.exit(check())
