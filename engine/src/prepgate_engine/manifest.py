# SPDX-License-Identifier: Apache-2.0
"""The bundle manifest: SHA-256 and size of every file a run wrote."""

import hashlib
import json
from pathlib import Path

from prepgate_engine import __version__
from prepgate_engine.config import LoadedConfig
from prepgate_engine.lineage import LINEAGE_NAME, ChainReport, LineageWriter
from prepgate_engine.storage import StorageAdapter

MANIFEST_NAME = "manifest.json"


def write_manifest(
    storage: StorageAdapter,
    config: LoadedConfig,
    lineage: LineageWriter,
    engine_version: str = __version__,
) -> dict[str, object]:
    """Write `manifest.json` over every other file in the run folder. Write it last.

    It also records how many lineage events there are and the hash of the last one.
    Those two anchors are what shows lines cut from the end of the log.
    """
    manifest: dict[str, object] = {
        "engine_version": engine_version,
        "config_hashes": config.config_hashes,
        "config_versions": config.config_versions,
        "lineage_event_count": lineage.next_seq,
        "lineage_head_hash": lineage.head_hash,
        "files": {
            key: {"sha256": storage.sha256(key), "size": storage.size(key)}
            for key in storage.list()
            if key != MANIFEST_NAME
        },
    }
    text = json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    storage.write_bytes(MANIFEST_NAME, text.encode("utf-8"), overwrite=True)
    return manifest


def lineage_mismatch(manifest_path: Path, lineage_path: Path, report: ChainReport) -> str | None:
    """Compare a verified log with the manifest. None when they agree.

    Otherwise the first anchor that differs: `event_count`, `head_hash` or `sha256`,
    or `manifest_unreadable`.
    """
    try:
        manifest = json.loads(manifest_path.read_bytes())
        count = manifest["lineage_event_count"]
        head = manifest["lineage_head_hash"]
        files = manifest["files"]
        data = lineage_path.read_bytes()
    except (OSError, ValueError, KeyError, TypeError):
        return "manifest_unreadable"
    if type(count) is not int or count != report.events:
        return "event_count"
    if head != report.head_hash:
        return "head_hash"
    recorded = files.get(LINEAGE_NAME) if isinstance(files, dict) else None
    if recorded != {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}:
        return "sha256"
    return None
