# SPDX-License-Identifier: Apache-2.0
"""Static checks on the CI workflow and the Dockerfile. Docker itself runs in CI."""

import re
import tomllib
from pathlib import Path

import yaml

REPO = Path(__file__).parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"
DOCKERFILE = REPO / "engine" / "Dockerfile"


def test_every_action_is_pinned_to_a_full_commit_sha_with_its_tag() -> None:
    uses = re.findall(r"^\s*-?\s*uses:\s*(.+)$", WORKFLOW.read_text(), flags=re.MULTILINE)
    assert uses, "no actions found in the workflow"
    for line in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", line.strip()), line


def test_workflow_has_least_privilege_and_both_jobs() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["jobs"]) == {"engine", "engine_slow", "docker"}
    # The fast job runs every test not marked slow, the slow job the rest: together, all.
    fast = " ".join(step.get("run", "") for step in workflow["jobs"]["engine"]["steps"])
    slow = " ".join(step.get("run", "") for step in workflow["jobs"]["engine_slow"]["steps"])
    assert 'uv run pytest -m "not slow"' in fast
    assert "uv run pytest -m slow" in slow
    triggers = workflow[True]  # YAML reads the key `on` as a boolean
    assert set(triggers) == {"pull_request", "push"}
    assert triggers["push"] == {"branches": ["main"]}
    for job in workflow["jobs"].values():
        assert "permissions" not in job, "a job must not widen the workflow permissions"

    engine_steps = " ".join(step.get("run", "") for step in workflow["jobs"]["engine"]["steps"])
    for command in ("uv sync --frozen", "ruff check .", "ruff format --check .", "uv run pytest"):
        assert command in engine_steps, command

    docker_steps = " ".join(step.get("run", "") for step in workflow["jobs"]["docker"]["steps"])
    assert "docker build -f engine/Dockerfile" in docker_steps
    # Slice 5a: Apply runs in the image too, network off, and draws the evidence pack.
    assert docker_steps.count("--network none") == 3
    assert "--phase apply" in docker_steps and "evidence_pack.pdf" in docker_steps
    assert "lineage.jsonl" in docker_steps and "manifest.json" in docker_steps
    assert "verify-lineage" in docker_steps
    # Slice 2a-i: Inspect is real. It needs an as-of date and writes the profile and columns.
    assert "--as-of 2026-10-31" in docker_steps
    assert "profile.json" in docker_steps and "columns.json" in docker_steps
    assert "findings.json" in docker_steps
    # The image holds no dev dependency. Since slice 3a-2 xlsxwriter is a run-time one,
    # so the image check asserts it is there and the dev tools are not.
    assert "('prepgate_synth', 'pytest', 'ruff')" in docker_steps
    assert "u.find_spec('xlsxwriter') is not None" in docker_steps
    assert "u.find_spec('weasyprint') is not None" in docker_steps


def test_dockerfile_is_slim_frozen_and_not_root() -> None:
    lines = [line.strip() for line in DOCKERFILE.read_text().splitlines()]
    froms = [line for line in lines if line.startswith("FROM ")]
    assert froms and all(line.startswith("FROM python:3.12-slim") for line in froms)
    assert sum("uv sync --frozen --no-dev" in line for line in lines) == 2
    assert 'ENTRYPOINT ["prepgate-engine"]' in lines
    user_lines = [line for line in lines if line.startswith("USER ")]
    assert user_lines == ["USER 10001:10001"]
    assert lines.index("USER 10001:10001") < lines.index('ENTRYPOINT ["prepgate-engine"]')


def test_the_image_has_the_system_libraries_the_pack_needs_and_stays_slim() -> None:
    """Slice 5a: WeasyPrint needs Pango and HarfBuzz from the system. The final stage
    installs exactly these Debian packages, without recommends, and leaves no apt lists.
    The fonts are files in the engine package, so no font package is installed."""
    text = DOCKERFILE.read_text()
    final = text[text.rindex("FROM python:3.12-slim") :]
    install = re.search(r"apt-get install -y --no-install-recommends([^&]+)&&", final)
    assert install, "the final stage installs its libraries without recommends"
    assert install.group(1).split() == [
        "libpango-1.0-0",
        "libpangoft2-1.0-0",
        "libharfbuzz-subset0",
    ]
    assert "rm -rf /var/lib/apt/lists/*" in final
    assert final.index("apt-get install") < final.index("USER 10001:10001")
    assert "fonts-" not in text


def test_working_directory_belongs_to_the_non_root_user() -> None:
    """N3: WORKDIR alone makes a root-owned folder the engine user cannot write to."""
    lines = [line.strip() for line in DOCKERFILE.read_text().splitlines()]
    assert "RUN install -d -o 10001 -g 10001 /work" in lines
    made = lines.index("RUN install -d -o 10001 -g 10001 /work")
    assert made < lines.index("USER 10001:10001") < lines.index("WORKDIR /work")


def test_setup_uv_does_not_use_a_shared_cache() -> None:
    """N4: a cache shared between runs is a way in for a poisoned package."""
    workflow = yaml.safe_load(WORKFLOW.read_text())
    setup = [
        step
        for job in workflow["jobs"].values()
        for step in job["steps"]
        if "setup-uv" in step.get("uses", "")
    ]
    assert setup, "setup-uv is not used"
    assert all(step["with"]["enable-cache"] is False for step in setup)


def test_test_only_packages_stay_out_of_the_runtime_dependencies() -> None:
    """The generator is for tests. The image installs with --no-dev.

    Slice 3a-2: xlsxwriter (BSD-2-Clause, pinned) became a run-time dependency. The engine
    writes `masked.xlsx` with it. It was a test-only package until then.

    Slice 5a: weasyprint (BSD-3-Clause, pinned) renders the evidence pack. pypdf
    (BSD-3-Clause, pinned) reads the pack's text in tests only."""
    project = tomllib.loads((REPO / "engine" / "pyproject.toml").read_text())
    runtime = project["project"]["dependencies"]
    assert runtime == [
        "polars>=1.0",
        "python-calamine==0.9.1",
        "pyyaml>=6.0",
        "weasyprint==70.0",
        "xlsxwriter==3.3.4",
    ]
    assert "prepgate-synth" in project["dependency-groups"]["dev"]
    assert project["tool"]["uv"]["sources"] == {"prepgate-synth": {"path": "../synth"}}

    lock = tomllib.loads((REPO / "engine" / "uv.lock").read_text())
    engine = next(p for p in lock["package"] if p["name"] == "prepgate-engine")
    runtime_locked = {d["name"] for d in engine["dependencies"]}
    assert runtime_locked == {"polars", "python-calamine", "pyyaml", "weasyprint", "xlsxwriter"}
    writer = next(p for p in lock["package"] if p["name"] == "xlsxwriter")
    assert writer["version"] == "3.3.4" and "dependencies" not in writer
    dev = {d["name"] for d in engine["dev-dependencies"]["dev"]}
    assert dev == {"prepgate-synth", "pypdf", "pytest", "ruff"}
    assert "pypdf==7.1.1" in project["dependency-groups"]["dev"]
    calamine = next(p for p in lock["package"] if p["name"] == "python-calamine")
    assert calamine["version"] == "0.9.1" and "dependencies" not in calamine


def test_presidio_is_only_in_its_own_dependency_group_and_its_own_workflow() -> None:
    """Slice 3a-1, spec decision D8: Presidio is a cross-check in CI, never at run time."""
    project = tomllib.loads((REPO / "engine" / "pyproject.toml").read_text())
    groups = project["dependency-groups"]
    assert set(groups) == {"dev", "crosscheck"}
    assert groups["crosscheck"] == ["presidio-analyzer==2.2.366"]
    assert not any(
        "presidio" in item for item in [*project["project"]["dependencies"], *groups["dev"]]
    )
    # `uv sync --frozen` installs the default groups, and that is `dev` alone.
    assert "default-groups" not in project.get("tool", {}).get("uv", {})
    lock = tomllib.loads((REPO / "engine" / "uv.lock").read_text())
    engine = next(p for p in lock["package"] if p["name"] == "prepgate-engine")
    assert {d["name"] for d in engine["dev-dependencies"]["crosscheck"]} == {"presidio-analyzer"}
    source = (REPO / "engine" / "src").rglob("*.py")
    assert not [path.name for path in source if "presidio" in path.read_text(encoding="utf-8")]
    workflow = yaml.safe_load((REPO / ".github" / "workflows" / "crosscheck.yml").read_text())
    assert workflow["permissions"] == {"contents": "read"} and set(workflow["jobs"]) == {"presidio"}
    steps = " ".join(step.get("run", "") for step in workflow["jobs"]["presidio"]["steps"])
    assert "uv sync --frozen --group crosscheck" in steps
    assert "tests/test_presidio_crosscheck.py" in steps
    uses = re.findall(
        r"^\s*-?\s*uses:\s*(.+)$",
        (REPO / ".github" / "workflows" / "crosscheck.yml").read_text(),
        flags=re.MULTILINE,
    )
    for line in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", line.strip()), line
    docker = yaml.safe_load(WORKFLOW.read_text())["jobs"]["docker"]["steps"]
    assert "--group" not in " ".join(step.get("run", "") for step in docker)


def test_the_image_never_carries_a_local_branding_file() -> None:
    """Slice 5c: `config/pack/branding.yaml` is a person's own credit (spec D41). An image
    built on their machine must not carry it, or every pack the image draws names them."""
    lines = [
        line.strip()
        for line in (REPO / ".dockerignore").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert "!config" in lines
    assert lines.index("config/pack/branding.yaml") > lines.index("!config")
