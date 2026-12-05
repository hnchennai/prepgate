# SPDX-License-Identifier: Apache-2.0
"""Shared builders for tests."""

import atexit
import json
import shutil
import tempfile
from datetime import date
from pathlib import Path

from prepgate_engine.config import LoadedConfig, load_config
from prepgate_engine.context import Phase, RawFile, RunContext
from prepgate_engine.lineage import LineageWriter
from prepgate_engine.run_inputs import RunInputs
from prepgate_engine.secret_store import KeyFileSecretStore
from prepgate_engine.storage import LocalFolderStorage

# Config files that are git-ignored: a developer may have them, CI never does. The cover
# credit is one (spec D41). The tests leave them out, so they pass on every machine.
LOCAL_ONLY_CONFIG = ("pack/branding.yaml",)


def tracked_config(source: Path, target: Path) -> Path:
    """A copy of the config folder `source` at `target`, without the local-only files."""
    shutil.copytree(source, target)
    for relative in LOCAL_ONLY_CONFIG:
        (target / relative).unlink(missing_ok=True)
    return target


# The repo's config as git tracks it, copied once per test process. Every test reads the
# repo config through this path, never through the folder itself (slice 5c, E).
_COPY_DIR = Path(tempfile.mkdtemp(prefix="prepgate-config-"))
atexit.register(shutil.rmtree, _COPY_DIR, True)
REPO_CONFIG = tracked_config(Path(__file__).parents[2] / "config", _COPY_DIR / "config")
AS_OF = date(2026, 10, 31)


def make_context(tmp_path: Path, phase: Phase = Phase.INSPECT) -> RunContext:
    storage = LocalFolderStorage(tmp_path / "out")
    return RunContext(
        run_id="run-test",
        workspace_id="ws-test",
        phase=phase,
        storage=storage,
        secrets=KeyFileSecretStore(tmp_path / "keys"),
        config=LoadedConfig({}),
        lineage=LineageWriter(storage.root / "lineage.jsonl", run_id="run-test", config_hashes={}),
    )


def config_with(tmp_path: Path, edits: dict[str, list[tuple[str, str]]]) -> Path:
    """A copy of the repo config with text replaced in some files. Returns the folder."""
    folder = Path(shutil.copytree(REPO_CONFIG, tmp_path / "config"))
    for relative, pairs in edits.items():
        path = folder / relative
        text = path.read_text(encoding="utf-8")
        for old, new in pairs:
            assert old in text, "the text to replace is not in the config file"
            text = text.replace(old, new, 1)
        path.write_text(text, encoding="utf-8")
    return folder


def ingest_context(
    tmp_path: Path,
    source: Path | bytes,
    *,
    name: str = "tape.csv",
    config_dir: Path = REPO_CONFIG,
    phase: Phase = Phase.INSPECT,
    inputs: RunInputs | None = None,
) -> RunContext:
    """A context with the real config and a raw file in its own folder."""
    raw_dir = tmp_path / "in"
    raw_dir.mkdir(parents=True, exist_ok=True)
    if isinstance(source, bytes):
        (raw_dir / name).write_bytes(source)
    else:
        name = source.name
        shutil.copy(source, raw_dir / name)
    config = load_config(config_dir)
    storage = LocalFolderStorage(tmp_path / "out")
    return RunContext(
        run_id="run-test",
        workspace_id="ws-test",
        phase=phase,
        storage=storage,
        secrets=KeyFileSecretStore(tmp_path / "keys"),
        config=config,
        lineage=LineageWriter(
            storage.root / "lineage.jsonl", run_id="run-test", config_hashes=config.config_hashes
        ),
        raw=RawFile(LocalFolderStorage(raw_dir), name),
        run_inputs=inputs if inputs is not None else RunInputs(as_of_date=AS_OF),
    )


def read_manifest(data_file: Path) -> dict:
    """The generator's ground truth for a fixture. Only tests read it, never the engine."""
    return json.loads(data_file.with_suffix(".manifest.json").read_text(encoding="utf-8"))


def lineage_events(ctx: RunContext) -> list[dict]:
    return [json.loads(line) for line in ctx.lineage.path.read_text().splitlines()]
