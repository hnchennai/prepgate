# SPDX-License-Identifier: Apache-2.0
"""Slice 5a: the fonts of the evidence pack are files in the repo, from their official
releases, with their licence beside them. The pack never fetches a font."""

import hashlib
import re
from pathlib import Path

FONTS = Path(__file__).parents[1] / "src" / "prepgate_engine" / "pack" / "fonts"
EXPECTED = {
    "Inter-Regular.ttf",
    "Inter-SemiBold.ttf",
    "IBMPlexMono-Regular.ttf",
    "Inter-LICENSE.txt",
    "IBMPlexMono-LICENSE.txt",
    "SOURCES.txt",
}


def test_the_font_folder_holds_the_fonts_their_licences_and_their_sources() -> None:
    assert {path.name for path in FONTS.iterdir()} == EXPECTED


def test_every_font_file_matches_the_sha256_its_source_record_states() -> None:
    sources = (FONTS / "SOURCES.txt").read_text(encoding="utf-8")
    recorded = dict(
        re.findall(r"(?:ttf/|saved as )([A-Za-z-]+\.(?:ttf|txt))\s+([0-9a-f]{64})", sources)
    )
    assert set(recorded) == EXPECTED - {"SOURCES.txt"}
    for name, digest in recorded.items():
        assert hashlib.sha256((FONTS / name).read_bytes()).hexdigest() == digest, name
    assert "https://github.com/rsms/inter/releases/download/v4.1/" in sources
    assert "https://github.com/IBM/plex/releases/download/" in sources


def test_each_family_is_under_the_sil_open_font_licence() -> None:
    for name in ("Inter-LICENSE.txt", "IBMPlexMono-LICENSE.txt"):
        text = (FONTS / name).read_text(encoding="utf-8")
        assert "SIL Open Font License, Version 1.1" in text, name
