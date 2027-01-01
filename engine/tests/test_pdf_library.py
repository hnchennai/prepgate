# SPDX-License-Identifier: Apache-2.0
"""Slice 6, fix round 3: the engine finds Homebrew's Pango with the Python uv brings, and says
truly what is wrong when it does not load. `ctypes` is what looks a library up."""

import ctypes.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from prepgate_engine.pack import library

NAME = "DYLD_FALLBACK_LIBRARY_PATH"


@pytest.mark.parametrize("own", [None, "/the/persons/own"])
def test_on_a_mac_the_search_is_homebrews_and_only_while_it_loads(
    own: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv(NAME, raising=False)
    if own:
        monkeypatch.setenv(NAME, own)
    with pytest.raises(RuntimeError), library._homebrew_too():
        assert os.environ[NAME] == "/opt/homebrew/lib:/usr/local/lib:/usr/lib"
        raise RuntimeError
    assert os.environ.get(NAME) == own


def test_on_linux_nothing_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    before = dict(os.environ)
    with library._homebrew_too():
        assert dict(os.environ) == before


@pytest.mark.parametrize(
    ("fault", "found", "code"),
    [
        (None, None, 0),
        (OSError("x"), None, library.NOT_FOUND),
        (OSError("x"), "/opt/homebrew/lib/libpango-1.0.dylib", library.FOUND_NOT_LOADED),
    ],
)
def test_the_check_tells_a_missing_pango_from_one_that_does_not_load(
    fault: OSError | None, found: str | None, code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    def load() -> None:
        if fault:
            raise fault

    monkeypatch.setattr(library, "load_weasyprint", load)
    monkeypatch.setattr(ctypes.util, "find_library", lambda name: found)
    assert library.check() == code


def test_another_fault_is_not_called_pangos(monkeypatch: pytest.MonkeyPatch) -> None:
    def load() -> None:
        raise ModuleNotFoundError

    monkeypatch.setattr(library, "load_weasyprint", load)
    with pytest.raises(ModuleNotFoundError):
        library.check()


@pytest.mark.skipif(
    not Path("/opt/homebrew/lib/libpango-1.0.dylib").exists(), reason="needs Homebrew's Pango"
)
def test_a_python_that_does_not_know_homebrew_loads_it_and_draws() -> None:
    """Homebrew's Python has the folder in this list, uv's does not. So the list is cut to
    what uv's has, in a process of its own, and a page is drawn."""
    code = (
        "import ctypes.macholib.dyld as d, ctypes.util as u\n"
        "d.DEFAULT_LIBRARY_FALLBACK = ['/usr/local/lib', '/usr/lib']\n"
        "assert u.find_library('pango-1.0') is None\n"
        "from prepgate_engine.pack.library import load_weasyprint\n"
        "print(load_weasyprint().HTML(string='<p>x').write_pdf()[:5])"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.stdout.strip() == "b'%PDF-'", done.stderr[-500:]
