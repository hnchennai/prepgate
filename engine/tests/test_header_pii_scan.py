# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-1, decision 10 and criterion G: a header cell that carries a pattern-class ID
is hidden and counted.

The cell rule of slice 2a-i already hides a PAN, a whole-cell IFSC, an `@` and five or
more digits. What it let through was an ID that the text scanner finds inside a longer
header cell with few digits. Every value here is made up.
"""

import json
from pathlib import Path

import pytest

from helpers import REPO_CONFIG
from prepgate_engine import cli

ROWS = 150
# (header cell as typed, what must not appear anywhere, squashed and lower-cased)
CARRIERS = {
    "ifsc_after_a_word": ("Branch SBIN0ABCDEF", "sbin0abcdef"),
    "ifsc_after_an_underscore": ("ifsc_HDFC0XYZABC", "hdfc0xyzabc"),
    "ifsc_in_brackets": ("Bank (ICIC0AB12CD)", "icic0ab12cd"),
}
SHOWN = ["overdue_0_30_days", "bucket_31_60_days", "dpd_0_30", "Loan A/c No", "IFSC Code"]


def inspect(tmp_path: Path, capfd: pytest.CaptureFixture[str], headers: list[str]) -> dict:
    lines = [",".join(f'"{header}"' for header in headers)]
    lines += [",".join(f"V{n:04d}{column}" for column in range(len(headers))) for n in range(ROWS)]
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "tape.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    code = cli.main(
        [
            "run",
            *("--input", str(tmp_path / "in" / "tape.csv")),
            *("--out", str(tmp_path / "out")),
            *("--config", str(REPO_CONFIG)),
            *("--phase", "inspect", "--workspace", "ws-header", "--as-of", "2026-10-31"),
        ]
    )
    captured = capfd.readouterr()
    assert code == 0
    texts = {p.name: p.read_text() for p in (tmp_path / "out").iterdir()}
    texts["stdout"], texts["stderr"] = captured.out, captured.err
    return texts


@pytest.mark.parametrize("case", sorted(CARRIERS))
def test_a_header_cell_that_carries_a_pattern_id_is_hidden_and_counted(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], case: str
) -> None:
    text, needle = CARRIERS[case]
    texts = inspect(tmp_path, capfd, ["loan_id", "sanction_amount", text, "branch", "status"])
    profile = json.loads(texts["profile.json"])
    names = [column["name"] for column in profile["columns"]]
    assert names == ["loan_id", "sanction_amount", "column_003", "branch", "status"]
    assert profile["columns"][2]["header_shown"] is False
    assert profile["structure"]["unsafe_headers"] == [3]
    everything = "".join(char for char in " ".join(texts.values()).lower() if char.isalnum())
    assert needle not in everything
    findings = json.loads(texts["findings.json"])["findings"]
    unsafe = next(item for item in findings if item["check_id"] == "STR-008")
    assert unsafe["count"] == 1
    assert unsafe["detail"] == {"pii_pattern_positions": [3], "positions": [3]}
    events = [json.loads(line) for line in texts["lineage.jsonl"].splitlines()]
    loaded = next(
        e for e in events if e["operation"] == "column_loaded" and e["column"] == "column_003"
    )
    assert loaded["parameters"]["renamed_because"] == "pii_pattern"
    summary = next(e for e in events if e["operation"] == "pii_summary")
    assert summary["parameters"]["headers_hidden"] == 1
    assert summary["parameters"]["headers_hidden_pii_pattern"] == 1


def test_day_bucket_headers_and_class_words_are_still_shown(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    texts = inspect(tmp_path, capfd, ["loan_id", "sanction_amount", *SHOWN])
    profile = json.loads(texts["profile.json"])
    assert [column["name"] for column in profile["columns"]] == [
        "loan_id",
        "sanction_amount",
        *SHOWN,
    ]
    assert profile["structure"]["unsafe_headers"] == []
