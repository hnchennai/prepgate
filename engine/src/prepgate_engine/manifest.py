# SPDX-License-Identifier: Apache-2.0
"""The bundle manifest: SHA-256 and size of every file a run wrote."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from prepgate_engine import __version__
from prepgate_engine.config import LoadedConfig
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.lineage import LINEAGE_NAME, ChainReport, LineageWriter
from prepgate_engine.raw_file import OP_DELETED, OP_NOT_DELETED, PENDING_NAME, STEP_NAME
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
            # Apply's note of a deletion can stay behind. It is not part of the bundle.
            if key not in (MANIFEST_NAME, PENDING_NAME)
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


@dataclass(frozen=True)
class Trailing:
    """Events a run wrote after its manifest, in a shape the engine writes. Each ends with
    what was done with the raw file. They are not anchored by the manifest."""

    events: int
    failed_apply: bool  # an Apply that failed after Inspect, and its own disposal
    operation: str  # the last event's: raw_file_deleted or raw_file_not_deleted
    when: str  # the last event's `when`


# What the CLI writes after a failed Apply, and what the local server writes. Each event
# carries these parameters and no others, and no column.
_WHEN_FAILED = "after_failure"
_WHEN_END = "end_of_apply"
_AFTER_JOB = "after_job"
_SERVER_WHENS = frozenset({_AFTER_JOB, "idle_limit", "run_deleted"})
_DELETED_KEYS = frozenset(
    {"sha256", "size_bytes", "verified_absent", "when", "retention", "deleted_at"}
)
_CLI_NOT_DELETED_KEYS = frozenset({"reason", "retention"})
_SERVER_NOT_DELETED_KEYS = frozenset({"reason", "retention", "when"})
_STEP_FAILED_KEYS = frozenset({"code", "exc_type"})
_NOT_IN_A_FAILED_APPLY = frozenset({"phase_started", "phase_completed", "pack_written"})


def _parameters(event: dict[str, object]) -> dict[str, object] | None:
    """The event's parameters when it has no column, else None."""
    parameters = event.get("parameters")
    if event.get("column") is not None or not isinstance(parameters, dict):
        return None
    return parameters


def _cli_disposal(event: dict[str, object]) -> bool:
    """The CLI's disposal after a failed Apply: deleted `after_failure`, or not deleted
    (the CLI's own record of that carries no `when`)."""
    parameters = _parameters(event)
    if parameters is None or event.get("step") != STEP_NAME:
        return False
    if event.get("operation") == OP_DELETED:
        return set(parameters) == _DELETED_KEYS and parameters["when"] == _WHEN_FAILED
    return event.get("operation") == OP_NOT_DELETED and set(parameters) == _CLI_NOT_DELETED_KEYS


def _own_disposal(event: dict[str, object]) -> bool:
    """The Apply's own `raw_file` step deleting at its end, or refusing to."""
    parameters = _parameters(event)
    if parameters is None or event.get("step") != STEP_NAME:
        return False
    if event.get("operation") == OP_DELETED:
        return set(parameters) == _DELETED_KEYS and parameters["when"] == _WHEN_END
    return event.get("operation") == OP_NOT_DELETED and set(parameters) == _CLI_NOT_DELETED_KEYS


def _server_when(event: dict[str, object]) -> str | None:
    """The `when` of a disposal the local server wrote, or None for any other event."""
    parameters = _parameters(event)
    if parameters is None or event.get("step") != STEP_NAME:
        return None
    if event.get("operation") == OP_DELETED:
        keys = _DELETED_KEYS
    elif event.get("operation") == OP_NOT_DELETED:
        keys = _SERVER_NOT_DELETED_KEYS
    else:
        return None
    when = parameters.get("when")
    return when if set(parameters) == keys and when in _SERVER_WHENS else None


def _step_failed(event: dict[str, object]) -> bool:
    parameters = _parameters(event)
    return (
        event.get("operation") == "step_failed"
        and parameters is not None
        and set(parameters) == _STEP_FAILED_KEYS
    )


def _failed_apply_end(tail: list[dict[str, object]], apply_steps: frozenset[str]) -> int | None:
    """Where a failed Apply at the start of `tail` ends, or None when it is not one.

    `phase_started` for `apply`, then events of Apply's own steps (no phase completes, no
    pack is written), then the `step_failed` the pipeline writes (any step name: a pipeline
    given to `run` can hold steps of its own), then the CLI's disposal. A cancel between
    two steps has no `step_failed`. A child killed outright has neither. When the
    `raw_file` step failed because its deletion could not be recorded, that record comes
    after the `step_failed`, with the step's own `end_of_apply` (5b, fix round 4). The CLI's
    disposal is left out only when the `raw_file` step had disposed of the file already,
    or there was no `step_failed`, or the CLI could record nothing or was killed: the
    server's own `after_job` disposal is then the next event (fix round 5)."""
    first = tail[0]
    if first.get("step") != "runner" or first.get("operation") != "phase_started":
        return None
    if first.get("column") is not None or first.get("parameters") != {"phase": "apply"}:
        return None
    at, disposed = 1, False
    while at < len(tail):
        event = tail[at]
        if event.get("step") not in apply_steps or event.get("operation") == "step_failed":
            break
        if event.get("operation") in _NOT_IN_A_FAILED_APPLY:
            return None
        disposed = disposed or event.get("step") == STEP_NAME
        at += 1
    failed = at < len(tail) and _step_failed(tail[at])
    if failed:
        at += 1
    late = failed and not disposed and tail[at - 1].get("step") == STEP_NAME
    if at < len(tail) and (_cli_disposal(tail[at]) or (late and _own_disposal(tail[at]))):
        return at + 1
    if failed and not disposed and (at == len(tail) or _server_when(tail[at]) != _AFTER_JOB):
        return None
    return at


def trailing_disposal(
    manifest_path: Path, lineage_path: Path, report: ChainReport, apply_steps: frozenset[str]
) -> Trailing | None:
    """A verified log that is the manifest's log, byte for byte, plus events after it in
    one of the shapes the engine writes. None when it is anything else.

    The manifest is written when a phase completes. The raw file can go later, and its
    events chain on (rule 19, slice 2b-1). The shapes, and nothing else:
    - An Apply that failed after Inspect (`_failed_apply_end`).
    - The local server's disposals, after that or alone, all with one `when`:
      `after_job`, or `idle_limit` when no Apply started. A pass writes one event for
      each entry of `raw/`, deleted or not, in the order the folder lists them, and a
      later pass retries the ones left. The events name no file, so their order is not
      checked.

    The last event is a disposal. `apply_steps` are the step names of the Apply phase. A
    shape is not a proof: these events are not anchored, and `verify-lineage` says so."""
    try:
        manifest = json.loads(manifest_path.read_bytes())
        count = manifest["lineage_event_count"]
        head = manifest["lineage_head_hash"]
        recorded = manifest["files"][LINEAGE_NAME]
        data = lineage_path.read_bytes()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if type(count) is not int or not 0 < count < report.events:
        return None
    lines = data.split(b"\n")[: report.events]
    prefix = b"".join(line + b"\n" for line in lines[:count])
    if recorded != {"sha256": hashlib.sha256(prefix).hexdigest(), "size": len(prefix)}:
        return None
    try:
        if json.loads(lines[count - 1])["hash"] != head:
            return None
        tail = [json.loads(line) for line in lines[count:]]
    except (ValueError, KeyError, TypeError):
        return None
    end = _failed_apply_end(tail, apply_steps)
    failed_apply = end is not None
    server = tail[end or 0 :]
    whens = {_server_when(event) for event in server}
    if None in whens or len(whens) > 1:
        return None
    if failed_apply and "idle_limit" in whens:
        return None  # an expired run is a done Inspect: no Apply started on it
    last, own_when = tail[-1], _WHEN_FAILED
    if not server and len(tail) > 1 and _step_failed(last) and last.get("step") == STEP_NAME:
        # The `raw_file` step said what it did, and failed because of it: it refused to
        # delete, or could not. Nothing is left for the disposal after a failure.
        last, own_when = tail[-2], _WHEN_END
    # The last event is a disposal of an exact shape, never just any `raw_file` event
    # (fix round 3, N1): the server's, the CLI's after a failure, or the Apply's own.
    if not (_server_when(last) or _cli_disposal(last) or _own_disposal(last)):
        return None
    when = _server_when(last) if server else (_parameters(last) or {}).get("when") or own_when
    return Trailing(len(tail), failed_apply, str(last["operation"]), str(when))


def saved_file(out: Path, name: str) -> bytes:
    """A file of a bundle, checked against the bundle's manifest. Apply reads Inspect's
    `columns.json` this way, and so does the engine server's review route (slice 3b-1)."""
    data: bytes | None = None
    recorded: object = None
    try:
        data = (out / name).read_bytes()
        recorded = json.loads((out / MANIFEST_NAME).read_bytes())["files"][name]
    except (OSError, ValueError, KeyError, TypeError):
        data = None
    if data is None or recorded != {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}:
        raise EngineError(ErrorCode.APPLY_INPUTS_CHANGED)
    return data
