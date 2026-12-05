# SPDX-License-Identifier: Apache-2.0
"""Spec decision D8: Presidio is a cross-check in CI only. It is never a run-time package.

This module is skipped unless `presidio-analyzer` is installed, which only the
`crosscheck` dependency group does (`uv sync --frozen --group crosscheck`). The default
test run and the image do not have it.

What is checked, on the free-text columns of the generator's `ci` corpus:
- our Verhoeff function agrees with Presidio's on 20,000 random numbers;
- every span Presidio's shipped Indian recognisers find (PAN, Aadhaar, and phone numbers
  for region IN) is covered by a span of our scanner, unless the generator's manifest
  says that piece of text is a look-alike or an item v0.1 does not ask for (a landline).
The recognisers are called directly, with no NLP engine and no model. Presidio's email
recogniser is left out: it tries to refresh a domain list over the network.
"""

import csv
import io
import json
import random
from collections import Counter
from pathlib import Path

import pytest

pytest.importorskip("presidio_analyzer")

from presidio_analyzer.predefined_recognizers import (
    InAadhaarRecognizer,
    InPanRecognizer,
    PhoneRecognizer,
)

from helpers import REPO_CONFIG, read_manifest
from prepgate_engine.config import load_config
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.pii.text_scanner import NativeScanner
from prepgate_engine.pii.validators import verhoeff_valid

SCORE_MIN = 0.3  # Presidio's two weak PAN patterns score 0.1 and 0.01
FILES = tuple(f"corpus_{number:02d}.csv" for number in range(1, 11))


def test_our_verhoeff_agrees_with_presidio() -> None:
    theirs = InAadhaarRecognizer()
    rng = random.Random(11)
    numbers = ["".join(str(rng.randint(0, 9)) for _ in range(12)) for _ in range(20000)]
    # Presidio also asks for a first digit of 2 to 9 and refuses a palindrome.
    ours = [verhoeff_valid(n) and n[0] in "23456789" and n != n[::-1] for n in numbers]
    assert ours == [bool(theirs.validate_result(n)) for n in numbers]
    assert 1500 < sum(ours) < 2000


def test_every_presidio_span_in_the_corpus_remarks_is_covered_by_ours(ci_dir: Path) -> None:
    scanner = NativeScanner(load_recognisers(load_config(REPO_CONFIG)))
    recognisers = [
        InPanRecognizer(),
        InAadhaarRecognizer(),
        PhoneRecognizer(supported_regions=["IN"]),
    ]
    found = covered = 0
    uncovered: Counter[str] = Counter()
    for name in FILES:
        source = ci_dir / name
        manifest = read_manifest(source)
        positions = [
            c["position"] for c in manifest["columns"] if c["truth"]["kind"] == "free_text"
        ]
        labels: dict[tuple[int, int], list[dict]] = {}
        for line in source.with_suffix(".spans.jsonl").read_text().splitlines():
            record = json.loads(line)
            labels.setdefault((record["col"], record["row"]), []).append(record)
        records = list(csv.reader(io.StringIO(source.read_text(encoding="utf-8"), newline="")))
        for source_row, record in enumerate(records[1:], start=2):
            for position in positions:
                cell = record[position - 1]
                if not any(char.isdigit() for char in cell):
                    continue
                ours = scanner.scan(cell)
                for recogniser in recognisers:
                    for hit in recogniser.analyze(cell, recogniser.supported_entities, None):
                        if hit.score < SCORE_MIN:
                            continue
                        found += 1
                        if any(s.start <= hit.start and s.end >= hit.end for s in ours):
                            covered += 1
                            continue
                        touching = [
                            item
                            for item in labels.get((position, source_row), [])
                            if item["start"] < hit.end and item["end"] > hit.start
                        ]
                        kinds = sorted(
                            str(item.get("lookalike_kind") or item.get("class"))
                            + ("" if item.get("gated") is not True else ":gated")
                            for item in touching
                        )
                        uncovered[f"{hit.entity_type}:{'+'.join(kinds) or 'unlabelled'}"] += 1
    print(f"MEASURED cross-check: Presidio spans {found}, covered by ours {covered}")
    print(f"MEASURED cross-check: not covered, by manifest label {dict(sorted(uncovered.items()))}")
    assert found > 1000 and covered > 1000
    # Nothing Presidio finds and we miss is a planted, gated ID, and nothing is unexplained.
    assert not [key for key in uncovered if key.endswith(":gated") or key.endswith(":unlabelled")]
