# SPDX-License-Identifier: Apache-2.0
"""The CI job for the generator: pinned actions, least privilege, the four commands."""

import re
from pathlib import Path

REPO = Path(__file__).parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "synth.yml"
ENGINE_WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"


def test_synth_workflow_is_pinned_like_the_engine_workflow() -> None:
    text = WORKFLOW.read_text("utf-8")
    uses = re.findall(r"^\s*-?\s*uses:\s*(.+)$", text, flags=re.MULTILINE)
    assert len(uses) == 2
    engine_uses = set(
        re.findall(r"uses:\s*(.+)$", ENGINE_WORKFLOW.read_text("utf-8"), re.MULTILINE)
    )
    for line in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", line.strip()), line
        assert line in engine_uses, "use the same pinned SHAs as the engine job"
    assert re.search(r"^permissions:\n  contents: read$", text, re.MULTILINE)
    assert "persist-credentials: false" in text
    assert "working-directory: synth" in text
    for command in (
        "uv sync --frozen",
        "uv run ruff check .",
        "uv run ruff format --check .",
        "uv run pytest",
    ):
        assert command in text, command
    assert 'version: "0.10.6"' in text
    assert "pull_request:" in text and "branches: [main]" in text
