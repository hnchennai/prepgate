# SPDX-License-Identifier: Apache-2.0
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

SYNTH_SEED = 20261127


@pytest.fixture(autouse=True)
def _reset_engine_logging() -> Iterator[None]:
    yield
    root = logging.getLogger()
    for handler in [h for h in root.handlers if getattr(h, "prepgate_handler", False)]:
        root.removeHandler(handler)


@pytest.fixture(autouse=True)
def _keys_stay_in_the_test_folder(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slice 3a-2: Apply reads a workspace key, and the command line makes one on first
    use. Without this a test run would write key files under the home folder."""
    monkeypatch.setenv("PREPGATE_KEY_DIR", str(tmp_path_factory.getbasetemp() / "keys"))


@pytest.fixture(scope="session")
def ci_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The generator's `ci` fixture set, built once per session. Synthetic data only."""
    from prepgate_synth.fixtures import build_set

    out = tmp_path_factory.mktemp("synth-ci")
    build_set("ci", out, SYNTH_SEED)
    return out


@pytest.fixture(scope="session")
def demo_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The generator's `demo` set (100,000 rows). Only tests marked slow may ask for it."""
    from prepgate_synth.fixtures import build_set

    out = tmp_path_factory.mktemp("synth-demo")
    build_set("demo", out, SYNTH_SEED)
    return out


@pytest.fixture(scope="session")
def ci_profiles(
    ci_dir: Path, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, tuple[dict, dict]]:
    """A real Inspect (ingest, then profile) of every `ci` fixture, run once per session.

    Maps the file name to (the generator's manifest, the engine's profile.json).
    """
    import json

    from helpers import ingest_context, read_manifest
    from prepgate_engine.ingest.step import IngestStep
    from prepgate_engine.pipeline import Pipeline
    from prepgate_engine.profile.step import PROFILE_NAME, ProfileStep
    from prepgate_engine.run_inputs import RunInputs, parse_as_of

    work = tmp_path_factory.mktemp("ci-profiles")
    profiles: dict[str, tuple[dict, dict]] = {}
    for source in sorted(p for p in ci_dir.iterdir() if p.suffix in (".csv", ".xlsx")):
        manifest = read_manifest(source)
        facts = manifest["file"]
        outcome = facts["outcome"] or {}
        inputs = RunInputs(
            as_of_date=parse_as_of(facts["as_of_date"]),
            sheet_name=facts["sheet"],
            outcome_column=outcome.get("column"),
            outcome_meaning=outcome.get("meaning"),
        )
        ctx = ingest_context(work / source.stem, source, inputs=inputs)
        Pipeline([IngestStep(), ProfileStep()]).run(ctx)
        profile = json.loads(ctx.storage.read_bytes(PROFILE_NAME))
        profiles[source.name] = (manifest, profile)
    return profiles


def _inspect_all(folder: Path, work: Path) -> dict[str, Path]:
    """A real Inspect through the CLI of every data file in `folder`. Name -> bundle folder."""
    from helpers import REPO_CONFIG, read_manifest
    from prepgate_engine import cli

    bundles: dict[str, Path] = {}
    for source in sorted(p for p in folder.iterdir() if p.suffix in (".csv", ".xlsx")):
        facts = read_manifest(source)["file"]
        out = work / source.stem
        arguments = [
            "run",
            *("--input", str(source)),
            *("--out", str(out)),
            *("--config", str(REPO_CONFIG)),
            *("--phase", "inspect", "--workspace", "ws-gate"),
            *("--as-of", facts["as_of_date"]),
        ]
        if facts["sheet"]:
            arguments += ["--sheet", facts["sheet"]]
        if facts["outcome"]:
            arguments += ["--outcome", facts["outcome"]["column"]]
            arguments += ["--outcome-meaning", facts["outcome"]["meaning"]]
        assert cli.main(arguments) == 0, source.name
        bundles[source.name] = out
    return bundles


@pytest.fixture(scope="session")
def ci_bundles(ci_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Inspect bundles of the whole `ci` set, made once per session."""
    return _inspect_all(ci_dir, tmp_path_factory.mktemp("ci-bundles"))


@pytest.fixture(scope="session")
def demo_bundles(demo_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Inspect bundles of the `demo` set. Only tests marked slow may ask for it."""
    return _inspect_all(demo_dir, tmp_path_factory.mktemp("demo-bundles"))
