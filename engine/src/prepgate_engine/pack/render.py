# SPDX-License-Identifier: Apache-2.0
"""Draws the pack's HTML as a PDF with WeasyPrint. No network, no JavaScript.

- The only files WeasyPrint may open are the three font files of `fonts/`. Every other
  address is refused, so a pack can never fetch anything, not even with the network on.
- The PDF's dates are the time of the last lineage event before the pack, never the
  clock, and the producer is WeasyPrint's fixed name. The same bundle and config give the
  same bytes.
- WeasyPrint and fontTools log through their own loggers. The engine's log handler drops
  the text of such a record and keeps its level and logger name, so no word of the pack
  reaches a log.
"""

import contextlib
import os
import tempfile
from collections.abc import Iterator
from datetime import datetime
from importlib import resources
from pathlib import Path
from xml.sax.saxutils import escape

from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.pack.library import load_weasyprint

_PACKAGE = "prepgate_engine.pack"
FONT_FILES = ("Inter-Regular.ttf", "Inter-SemiBold.ttf", "IBMPlexMono-Regular.ttf")


def _package_dir() -> Path:
    return Path(str(resources.files(_PACKAGE)))


def stylesheet() -> str:
    return resources.files(_PACKAGE).joinpath("pack.css").read_text("utf-8")


def _fonts_only(allowed: dict[str, Path]) -> object:
    """A WeasyPrint URL fetcher that serves the pack's font files and nothing else.

    Any other address stops the rendering (`FatalURLFetchingError`), so the pack fails
    closed instead of drawing with what it could not fetch. WeasyPrint is imported here,
    not at the top: only drawing a pack needs Pango. `render_pdf` has loaded it by then.
    """
    from weasyprint.urls import FatalURLFetchingError, URLFetcher, URLFetcherResponse

    class FontsOnly(URLFetcher):
        def __init__(self) -> None:
            super().__init__(allowed_protocols=("file",), fail_on_errors=True)

        def fetch(self, url: str, headers: object = None) -> URLFetcherResponse:
            path = allowed.get(url)
            if path is None:
                raise FatalURLFetchingError
            return URLFetcherResponse(url, path.read_bytes(), {"Content-Type": "font/ttf"})

    return FontsOnly()


_FONTCONFIG_KEYS = ("FONTCONFIG_FILE", "FONTCONFIG_PATH", "FONTCONFIG_SYSROOT")
_EPOCH_KEY = "SOURCE_DATE_EPOCH"


@contextlib.contextmanager
def _run_time(made_at: datetime) -> Iterator[None]:
    """While the pack is drawn, SOURCE_DATE_EPOCH is the run's own time. Without
    HarfBuzz-Subset WeasyPrint trims fonts with fontTools, which stamps each font's head
    table with the clock unless this is set: renders seconds apart then differ inside the
    embedded fonts (CI on Linux, slice 5a). The previous value is put back after."""
    saved = os.environ.get(_EPOCH_KEY)
    os.environ[_EPOCH_KEY] = str(int(made_at.timestamp()))
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop(_EPOCH_KEY, None)
        else:
            os.environ[_EPOCH_KEY] = saved


@contextlib.contextmanager
def _pack_fonts_only(fonts: Path) -> Iterator[None]:
    """While the pack is drawn, fontconfig knows the pack's own font folder and nothing
    else. Without this a glyph the three fonts lack is drawn with a system font, and
    which one depends on the machine and on fontconfig's state: the same bundle gave
    other bytes on Linux in CI. Now a missing glyph stays a missing glyph in our fonts.
    WeasyPrint reads the config when it builds its font configuration, inside `render`.
    The variables are put back after, and a cache folder of the run's own is removed."""
    with tempfile.TemporaryDirectory(prefix="prepgate-fonts-") as folder:
        config = Path(folder) / "fonts.conf"
        config.write_text(
            '<?xml version="1.0"?>\n<fontconfig>\n'
            f"  <dir>{escape(str(fonts))}</dir>\n"
            f"  <cachedir>{escape(folder)}</cachedir>\n"
            "</fontconfig>\n",
            encoding="utf-8",
        )
        saved = {key: os.environ.get(key) for key in _FONTCONFIG_KEYS}
        for key in _FONTCONFIG_KEYS:
            os.environ.pop(key, None)
        os.environ["FONTCONFIG_FILE"] = str(config)
        try:
            yield
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def render_pdf(document: str, made_at: datetime) -> tuple[bytes, int]:
    """The PDF bytes and the number of pages."""
    weasyprint = load_weasyprint()
    base = _package_dir()
    allowed = {(base / "fonts" / name).as_uri(): base / "fonts" / name for name in FONT_FILES}
    if not all(path.is_file() for path in allowed.values()):
        raise EngineError(ErrorCode.PACK_FONTS_MISSING)
    with _pack_fonts_only(base / "fonts"), _run_time(made_at):
        rendered = weasyprint.HTML(
            string=document, base_url=base.as_uri() + "/", url_fetcher=_fonts_only(allowed)
        ).render()
        pdf = rendered.write_pdf()
    if not isinstance(pdf, bytes):
        raise EngineError(ErrorCode.PACK_INPUT_INVALID)
    return pdf, len(rendered.pages)
