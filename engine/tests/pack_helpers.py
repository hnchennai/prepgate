# SPDX-License-Identifier: Apache-2.0
"""Shared pieces of the evidence pack tests (slice 5a). Synthetic data only."""

import io
import json
import re
from pathlib import Path

import pytest
from pypdf import PdfReader

from apply_helpers import WORKSPACE
from helpers import REPO_CONFIG, read_manifest
from prepgate_engine import cli

PACK = "evidence_pack.pdf"
FOOTER = "Pre-flight check. Not a certification."
# The cover's first line with no branding file (spec D41). A credit adds " by <credit>".
PRODUCT = "PrepGate"
HEADINGS = (
    "1. Cover",
    "2. What this is and is not",
    "3. Data classification",
    "4. Dataset metadata",
    "5. Checks run",
    "6. PII found and action taken",
    "7. Lineage",
    "8. Readiness per use case",
    "9. Regulatory mapping",
    "10. Raw file deletion record",
)
KEEP_REASON = "Kept after review by the data team"


def pages(pdf: bytes) -> list[str]:
    """The text of each page, as pypdf reads it."""
    return [page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages]


def one_line(text: str) -> str:
    """White space folded to one space. A line break after a hyphen (`free-` / `text`) is
    layout, not text, so `free- text` reads `free-text` again."""
    return re.sub(r"(?<=\w)- (?=\w)", "-", " ".join(text.split()))


def section(pdf_pages: list[str], number: int) -> str:
    """The text of one section, from its heading to the next one, on one line, with the
    page footers taken out."""
    text = one_line(" ".join(strip_footer(page) for page in pdf_pages))
    start = text.index(HEADINGS[number - 1])
    end = text.index(HEADINGS[number]) if number < len(HEADINGS) else len(text)
    return text[start:end]


def strip_footer(page: str) -> str:
    return re.sub(
        re.escape(FOOTER) + r"\s*Run [0-9a-f]+\s*Page \d+ of \d+", " ", page, flags=re.DOTALL
    )


def bundle_run(
    source: Path,
    work: Path,
    *,
    keep_first_class: bool = True,
    extra_inspect: tuple[str, ...] = (),
    extra_apply: tuple[str, ...] = (),
    pipeline=None,
    config: Path = REPO_CONFIG,
) -> Path:
    """Inspect and Apply through the command line. With `keep_first_class`, the first
    column that has a class is kept with a typed reason, so the pack prints a reason."""
    out = work / "out"
    facts = read_manifest(source)["file"] if source.with_suffix(".manifest.json").exists() else {}
    flags = ["--as-of", facts.get("as_of_date", "2026-10-31")]
    if facts.get("sheet"):
        flags += ["--sheet", facts["sheet"]]
    if facts.get("outcome"):
        flags += ["--outcome", facts["outcome"]["column"]]
        flags += ["--outcome-meaning", facts["outcome"]["meaning"]]
    base = ["run", "--input", str(source), "--out", str(out), "--config", str(config)]
    inspect = [*base, "--phase", "inspect", "--workspace", WORKSPACE, *flags, *extra_inspect]
    assert cli.main(inspect) == 0
    apply = [*base, "--phase", "apply", "--workspace", WORKSPACE, *extra_apply]
    if keep_first_class:
        columns = json.loads((out / "columns.json").read_text(encoding="utf-8"))
        named = sorted(
            (meta["position"], name) for name, meta in columns.items() if meta["pii_class"]
        )
        columns[named[0][1]].update(masking_action="keep", keep_reason=KEEP_REASON)
        reviewed = work / "reviewed.json"
        reviewed.write_text(json.dumps(columns), encoding="utf-8")
        apply += ["--columns", str(reviewed)]
    assert cli.main(apply, pipeline=pipeline) == 0
    return out


def render_again(
    bundle: Path, target: Path, capfd: pytest.CaptureFixture[str], config: Path = REPO_CONFIG
) -> tuple[int, str]:
    capfd.readouterr()
    code = cli.main(
        ["pack", "--bundle", str(bundle), "--config", str(config), "--out", str(target)]
    )
    return code, capfd.readouterr().err
