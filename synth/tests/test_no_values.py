# SPDX-License-Identifier: Apache-2.0
"""Criteria F and G. The manifest holds no cell value. Emails use reserved domains only."""

import json
import re
from pathlib import Path

import pytest

import oracle
from conftest import CI_FILES, DEMO_FILES
from test_truth import read


def test_no_planted_value_appears_in_any_manifest_or_side_file(ci_dir: Path) -> None:
    values: set[str] = set()
    for name in CI_FILES:
        sheet, m, _ = read(ci_dir / name)
        t = oracle.Table(sheet, m)
        for row in t.rows:
            for cell in row:
                text = cell.strip()
                if not text:
                    continue
                values.update(x.group().upper() for x in oracle.TEXT_PAN_RE.finditer(text))
                values.update(x.group().lower() for x in oracle.TEXT_EMAIL_RE.finditer(text))
                for x in oracle.TEXT_AADHAAR_RE.finditer(text):
                    values.add(re.sub(r"\D", "", x.group()))
                for x in oracle.TEXT_MOBILE_RE.finditer(text):
                    values.add(re.sub(r"\D", "", x.group())[-10:])
                values.update(x.group() for x in oracle.TEXT_IFSC_RE.finditer(text.upper()))
    assert len(values) > 20000
    side = [p for p in sorted(ci_dir.iterdir()) if p.suffix in (".json", ".jsonl")]
    assert len(side) > len(CI_FILES)
    leaked = 0
    for path in side:
        text = path.read_text("utf-8")
        tokens = set(re.findall(r"[A-Za-z0-9._%+@-]{9,}", text))
        tokens |= {t.upper() for t in tokens} | {t.lower() for t in tokens}
        tokens |= {re.sub(r"\D", "", t) for t in tokens}
        leaked += len(tokens & values)
    assert leaked == 0, f"{leaked} planted values found in manifests or side files"


# Strings that may sit in a manifest and also be a cell value. Each is named with its reason.
ALLOWED = {
    "2026-10-31": "the as-of date. A date cell written in ISO form can fall on the same day",
    "31-03-2026": "a column header of defects_2k that looks like a date, planted for STR-008. "
    "It is a header, not a cell, and a date cell can fall on that day",
}


def json_strings(node: object, out: set[str]) -> None:
    """Every string in a JSON value: keys and values, at any depth."""
    if isinstance(node, str):
        out.add(node)
    elif isinstance(node, dict):
        for key, value in node.items():
            out.add(key)
            json_strings(value, out)
    elif isinstance(node, list):
        for value in node:
            json_strings(value, out)


def scan(folder: Path, names: tuple[str, ...]) -> tuple[int, int]:
    """Compare every data cell of 6 or more characters with every string beside the files."""
    cells: set[str] = set()
    for name in names:
        sheet, m, _ = read(folder / name)
        header = m["file"]["header_row"]
        for row in sheet.rows[header:]:
            cells.update(x for x in (c.strip() for c in row) if len(x) >= 6)
    strings: set[str] = set()
    for path in sorted(folder.iterdir()):
        if path.suffix == ".json":
            json_strings(json.loads(path.read_text("utf-8")), strings)
        elif path.suffix == ".jsonl":
            for line in path.read_text("utf-8").splitlines():
                json_strings(json.loads(line), strings)
    strings = {s.strip() for s in strings}
    hits = (cells & strings) - set(ALLOWED)
    folded = {c.lower() for c in cells} & {s.lower() for s in strings}
    folded -= {a.lower() for a in ALLOWED} | {h.lower() for h in hits}
    assert len(hits) == 0, f"{len(hits)} cell values appear as strings in a manifest or side file"
    assert len(folded) == 0, f"{len(folded)} cell values appear in another letter case"
    return len(cells), len(strings)


def test_no_cell_value_of_six_or_more_characters_is_a_manifest_string(ci_dir: Path) -> None:
    cells, strings = scan(ci_dir, CI_FILES)
    assert cells > 100_000 and strings > 300


@pytest.mark.slow
def test_no_demo_cell_value_is_a_manifest_string(demo_dir: Path) -> None:
    cells, strings = scan(demo_dir, DEMO_FILES)
    assert cells > 1_000_000 and strings > 300
    text = "".join(p.read_text("utf-8") for p in sorted(demo_dir.iterdir()) if ".json" in p.name)
    sheet, m, _ = read(demo_dir / "nbfc_retail_100k.csv")
    t = oracle.Table(sheet, m)
    probes = 0
    for col in m["columns"]:
        if col["truth"].get("class") in ("pan", "aadhaar", "mobile", "email", "bank_account"):
            for x in t.column(col["position"])[:400]:
                value = re.sub(r"[ -]", "", x.strip())
                if len(value) >= 9:
                    probes += 1
                    assert value not in text and value.upper() not in text
    assert probes > 1500


def test_every_email_uses_a_reserved_domain(ci_dir: Path) -> None:
    seen = 0
    for name in CI_FILES:
        raw = (ci_dir / name).read_bytes()
        if name.endswith(".xlsx"):
            sheets = oracle.read_xlsx(ci_dir / name)
            text = "\n".join(c for s in sheets.values() for r in s.rows for c in r)
        else:
            text = raw.decode("cp1252" if "cp1252" in name else "utf-8")
        for hit in re.finditer(r"@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)", text):
            seen += 1
            domain = hit.group(1).lower()
            assert domain.endswith(oracle.RESERVED_EMAIL_SUFFIXES), "a non-reserved email domain"
    assert seen > 10000
