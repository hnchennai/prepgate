# SPDX-License-Identifier: Apache-2.0
"""The recall and precision gate (spec section 7, AC 6).

It compares finished Inspect bundles with the generator's manifests of what was planted,
and writes a report of counts: planted, found, missed, false alarms, per class, with a
reason code for each miss and the look-alike kind for each false alarm.

Only synthetic fixtures have a manifest. The engine's `run` never reads one. The gate
does, and it also reads the synthetic data file beside the manifest again: Inspect
writes span counts and never span positions, so the gate scans the free-text columns
once more, in memory, with the same scanner, and first holds its counts against the
counts in the bundle.

"Found" means the column or the span would be masked, under any PII class. A column or
a span found under another class counts as found and is listed as a label error.

Nothing in the report is a cell value, and nothing in it is text of a manifest: a class,
a look-alike kind or an item name is written only when config knows the word, else as
`unknown`. A file is named by its SHA-256.
"""

import json
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from prepgate_engine.config import LoadedConfig
from prepgate_engine.context import Phase, RawFile, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.step import IngestStep
from prepgate_engine.lineage import LineageWriter
from prepgate_engine.pii.config import (
    CLASS_IDS,
    GATE_FILE,
    RECOGNISERS_FILE,
    GateSettings,
    load_gate_settings,
    load_recognisers,
)
from prepgate_engine.pii.step import ColumnSpans, scan_column
from prepgate_engine.pii.text_scanner import NativeScanner
from prepgate_engine.run_inputs import RunInputs, parse_as_of
from prepgate_engine.secret_store import EnvSecretStore
from prepgate_engine.storage import LocalFolderStorage

REPORT_NAME = "pii_gate_report.json"
REPORT_VERSION = "1.0"
SHARE_DECIMALS = 6
LEVEL_COLUMNS = "columns"
LEVEL_CELLS = "structured_cells"
LEVEL_SPANS = "text_spans"
LEVEL_POOLED = "cells_and_spans"
_SCANNED = ("free_text", "mixed")
_HIDDEN_KINDS = ("pii", "quasi", "free_text")

# Reasons, written here. A miss or a false alarm never carries text from a file.
MISS_NOT_TAGGED = "column_not_tagged"
MISS_NOT_MASKED = "column_scanned_not_masked"
MISS_PARTIAL = "partial_cover"
MISS_FORMAT = "format_not_supported"
ALARM_UNLABELLED = "unlabelled"
UNKNOWN = "unknown"
FOUND_MEANS = "masked_under_any_class"
_TRUTH_KINDS = ("pii", "quasi", "free_text", "clean", "lookalike")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def class_word(value: object) -> str:
    """A class named in a manifest, as a class of `recognisers.yaml`, else `unknown`.
    The generator calls the three quasi-identifiers `dob`, `pin_code` and `gender`."""
    if isinstance(value, str):
        if value in CLASS_IDS:
            return value
        if "quasi_" + value in CLASS_IDS:
            return "quasi_" + value
    return UNKNOWN


def _listed(value: object, known: tuple[str, ...]) -> str:
    return value if isinstance(value, str) and value in known else UNKNOWN


@dataclass
class Tally:
    planted: int = 0
    found: int = 0
    right_label: int = 0
    detections_true: int = 0
    false_alarms: int = 0


@dataclass
class Pooled:
    """Everything counted over every file given to the gate."""

    tallies: dict[tuple[str, str], Tally] = field(default_factory=dict)
    missed: Counter[tuple[str, str, str]] = field(default_factory=Counter)
    alarms: Counter[tuple[str, str, str]] = field(default_factory=Counter)
    not_gated: Counter[tuple[str, str]] = field(default_factory=Counter)
    undecidable: Counter[tuple[str, str]] = field(default_factory=Counter)
    # (class the manifest gives, class the engine gave, level): found, under another name.
    label_errors: Counter[tuple[str, str, str]] = field(default_factory=Counter)
    lookalike_columns: int = 0
    lookalike_spans: int = 0
    hidden_columns: int = 0
    hidden_cleared: int = 0
    other_cleared: int = 0
    other_uncleared: int = 0
    uncleared_basis: Counter[str] = field(default_factory=Counter)
    files: list[dict[str, str]] = field(default_factory=list)

    def tally(self, class_id: str, level: str) -> Tally:
        return self.tallies.setdefault((class_id, level), Tally())


def _read_json(path: Path) -> object:
    data: object = None
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        data = None
    if data is None:
        raise EngineError(ErrorCode.GATE_INPUT_INVALID)
    return data


def _spans_file(manifest: dict, manifest_path: Path) -> list[dict]:
    names = [
        item["name"] for item in manifest["side_files"] if item["name"].endswith(".spans.jsonl")
    ]
    records: list[dict] = []
    for name in names:
        path = manifest_path.with_name(Path(name).name)
        if not path.is_file():
            raise EngineError(ErrorCode.GATE_INPUT_INVALID)
        for line in path.read_text(encoding="utf-8").splitlines():
            records.append(json.loads(line))
    return records


def _rescan(
    data_file: Path, manifest: dict, scanned: dict[int, str], config: LoadedConfig
) -> dict[int, ColumnSpans]:
    """Spans in the scanned columns, by position. The data file is read as Inspect read it."""
    if not scanned:
        return {}
    facts = manifest["file"]
    recognisers = load_recognisers(config)
    scanner = NativeScanner(recognisers)
    with tempfile.TemporaryDirectory() as work:
        storage = LocalFolderStorage(Path(work))
        ctx = RunContext(
            run_id="gate",
            workspace_id="gate",
            phase=Phase.INSPECT,
            storage=storage,
            secrets=EnvSecretStore({}),
            config=config,
            lineage=LineageWriter(storage.root / "lineage.jsonl", run_id="gate", config_hashes={}),
            raw=RawFile(LocalFolderStorage(data_file.parent), data_file.name),
            run_inputs=RunInputs(
                as_of_date=parse_as_of(facts["as_of_date"]), sheet_name=facts["sheet"]
            ),
        )
        IngestStep().run(ctx)
        frame = ctx.frame
        if frame is None or any(frame.columns[p - 1] != name for p, name in scanned.items()):
            raise EngineError(ErrorCode.GATE_BUNDLE_MISMATCH)
        return {
            position: scan_column(frame, name, recognisers, scanner).spans
            for position, name in scanned.items()
        }


def _alarm_reason(truth: dict, gate: GateSettings) -> str:
    if truth["kind"] == "lookalike":
        return "lookalike:" + _listed(truth.get("lookalike_kind"), gate.lookalike_kinds)
    return ALARM_UNLABELLED + ":" + _listed(truth["kind"], _TRUTH_KINDS)


def tally_file(
    pooled: Pooled, bundle: Path, manifest_path: Path, config: LoadedConfig, gate: GateSettings
) -> None:
    """Add one file's counts to `pooled`."""
    manifest = _read_json(manifest_path)
    columns = _read_json(bundle / "columns.json")
    profile = _read_json(bundle / "profile.json")
    if not (isinstance(manifest, dict) and isinstance(columns, dict) and isinstance(profile, dict)):
        raise EngineError(ErrorCode.GATE_INPUT_INVALID)
    facts = manifest["file"]
    used = profile["config"]
    same_config = all(
        used.get(label, {}).get("sha256") == config.files[path].sha256
        for label, path in (("recognisers", RECOGNISERS_FILE),)
        if label in used
    )
    if profile["file"]["raw_sha256"] != facts["sha256"] or not same_config:
        raise EngineError(ErrorCode.GATE_BUNDLE_MISMATCH)
    if not isinstance(facts["sha256"], str) or not _SHA256.fullmatch(facts["sha256"]):
        raise EngineError(ErrorCode.GATE_INPUT_INVALID)
    data_file = manifest_path.with_name(Path(facts["name"]).name)
    if not data_file.is_file():
        raise EngineError(ErrorCode.GATE_INPUT_INVALID)
    # A file is named by its digest. Its name is text of the manifest.
    pooled.files.append({"sha256": facts["sha256"]})

    engine = {meta["position"]: (name, meta) for name, meta in columns.items()}
    truths = {column["position"]: column for column in manifest["columns"]}
    masking = set(gate.masking_classes)
    scanned = {
        position: name for position, (name, meta) in engine.items() if meta["pii_class"] in _SCANNED
    }
    spans = _rescan(data_file, manifest, scanned, config)
    for position, found in spans.items():
        counted = engine[position][1]["pii_stats"].get("cells_with_spans")
        if counted != len(found):
            raise EngineError(ErrorCode.GATE_BUNDLE_MISMATCH)

    # --- columns and their cells
    for position, column in truths.items():
        truth = column["truth"]
        _, meta = engine[position]
        got = meta["pii_class"] if meta["pii_class"] in CLASS_IDS else None
        hidden = truth["kind"] in _HIDDEN_KINDS
        if hidden:
            pooled.hidden_columns += 1
            pooled.hidden_cleared += bool(meta["pii_cleared"])
        elif meta["pii_cleared"]:
            pooled.other_cleared += 1
        else:
            pooled.other_uncleared += 1
            pooled.uncleared_basis.update(meta["pii_basis"])
        if truth.get("undecidable"):
            label = (
                class_word(truth["class"])
                if truth.get("class")
                else _listed(truth.get("lookalike_kind"), gate.lookalike_kinds)
            )
            kind = _listed(truth["kind"], _TRUTH_KINDS)
            pooled.undecidable[(kind + ":" + label, str(got))] += 1
            continue
        if truth["kind"] == "lookalike":
            pooled.lookalike_columns += 1
        cells = int(column["cells"]["non_null"])
        if truth["kind"] == "pii":
            wanted = class_word(truth.get("class"))
            found_it = got in masking
            for level, amount in ((LEVEL_COLUMNS, 1), (LEVEL_CELLS, cells)):
                if level == LEVEL_CELLS and wanted not in gate.pattern_classes:
                    continue
                tally = pooled.tally(wanted, level)
                tally.planted += amount
                if found_it:
                    tally.found += amount
                    tally.right_label += amount if got == wanted else 0
                    if got != wanted:
                        pooled.label_errors[(wanted, str(got), level)] += amount
                else:
                    reason = MISS_NOT_TAGGED if got is None else MISS_NOT_MASKED
                    pooled.missed[(wanted, level, reason)] += amount
            if found_it:
                pooled.tally(got, LEVEL_COLUMNS).detections_true += 1
                if got in gate.pattern_classes:
                    pooled.tally(got, LEVEL_CELLS).detections_true += cells
        elif got in masking:
            engine_cells = int(meta["pii_stats"].get("non_null", cells))
            for level, amount in ((LEVEL_COLUMNS, 1), (LEVEL_CELLS, engine_cells)):
                if level == LEVEL_CELLS and got not in gate.pattern_classes:
                    continue
                pooled.tally(got, level).false_alarms += amount
                pooled.alarms[(got, level, _alarm_reason(truth, gate))] += amount

    # --- spans inside free text
    start_row = int(facts["data_start_row"])
    planted: dict[tuple[int, int], list[dict]] = {}
    for record in _spans_file(manifest, manifest_path):
        planted.setdefault((record["col"], record["row"] - start_row), []).append(record)
        if record.get("kind") == "lookalike":
            pooled.lookalike_spans += 1
    for (position, row), records in planted.items():
        _, meta = engine[position]
        whole_column = meta["pii_class"] in masking
        detected = spans.get(position, {}).get(row, [])
        for record in records:
            if record.get("kind") == "lookalike":
                continue
            wanted = class_word(record.get("class"))
            covering = [
                s for s in detected if s.start <= record["start"] and s.end >= record["end"]
            ]
            covered = whole_column or bool(covering)
            if not record.get("gated", False) or wanted not in gate.text_classes:
                item = (
                    wanted
                    if wanted != UNKNOWN
                    else _listed(record.get("class"), gate.not_gated_items)
                )
                pooled.not_gated[(item, "masked" if covered else "not_masked")] += 1
                continue
            tally = pooled.tally(wanted, LEVEL_SPANS)
            tally.planted += 1
            if covered:
                tally.found += 1
                right = any(s.pii_class == wanted for s in covering)
                tally.right_label += right
                if not right:
                    under = covering[0].pii_class if covering else str(meta["pii_class"])
                    pooled.label_errors[(wanted, class_word(under), LEVEL_SPANS)] += 1
            elif position not in spans:
                pooled.missed[(wanted, LEVEL_SPANS, MISS_NOT_TAGGED)] += 1
            elif any(s.start < record["end"] and s.end > record["start"] for s in detected):
                pooled.missed[(wanted, LEVEL_SPANS, MISS_PARTIAL)] += 1
            else:
                pooled.missed[(wanted, LEVEL_SPANS, MISS_FORMAT)] += 1
    for position, by_row in spans.items():
        for row, detected in by_row.items():
            records = planted.get((position, row), [])
            for span in detected:
                touching = [r for r in records if r["start"] < span.end and r["end"] > span.start]
                gated = [r for r in touching if r.get("gated")]
                if gated:
                    pooled.tally(span.pii_class, LEVEL_SPANS).detections_true += 1
                    continue
                item = next((r for r in touching if r.get("kind") != "lookalike"), None)
                if item is not None:
                    # A planted item the gate does not ask for: a mobile inside a UPI id.
                    word = class_word(item.get("class"))
                    if word == UNKNOWN:
                        word = _listed(item.get("class"), gate.not_gated_items)
                    pooled.not_gated[(word, "detected_as_" + span.pii_class)] += 1
                    continue
                reason = (
                    "lookalike:" + _listed(touching[0].get("lookalike_kind"), gate.lookalike_kinds)
                    if touching
                    else ALARM_UNLABELLED
                )
                pooled.tally(span.pii_class, LEVEL_SPANS).false_alarms += 1
                pooled.alarms[(span.pii_class, LEVEL_SPANS, reason)] += 1


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, SHARE_DECIMALS) if whole else None


def _row(
    class_id: str,
    level: str,
    tally: Tally,
    recall_min: float | None,
    precision_min: float | None,
) -> dict[str, object]:
    recall = _share(tally.found, tally.planted)
    precision = _share(tally.detections_true, tally.detections_true + tally.false_alarms)
    gated_recall = recall_min is not None and tally.planted > 0
    gated_precision = precision_min is not None and precision is not None
    passed = (not gated_recall or (recall is not None and recall >= (recall_min or 0))) and (
        not gated_precision or (precision is not None and precision >= (precision_min or 0))
    )
    return {
        "class": class_id,
        "level": level,
        "planted": tally.planted,
        "found": tally.found,
        "missed": tally.planted - tally.found,
        "found_under_other_class": tally.found - tally.right_label,
        "label_accuracy": _share(tally.right_label, tally.found),
        "detections_on_planted": tally.detections_true,
        "false_alarms": tally.false_alarms,
        "recall": recall,
        "precision": precision,
        "threshold_recall": recall_min,
        "threshold_precision": precision_min,
        "gated_recall": gated_recall,
        "gated_precision": gated_precision,
        "passed": passed,
    }


def build_report(
    pooled: Pooled, gate: GateSettings, config: LoadedConfig, *, require_evidence: bool
) -> dict[str, object]:
    rows: list[dict[str, object]] = []
    text_only: list[dict[str, object]] = []
    empty = Tally()
    for class_id in gate.masking_classes:
        tally = pooled.tallies.get((class_id, LEVEL_COLUMNS), empty)
        # A pattern class is held to the same recall for its columns as for their cells
        # (fix round 1, S5): with the PAN recogniser off, 0 of 6 columns was not a failure.
        recall_min = None
        if class_id in gate.column_recall_classes:
            recall_min = gate.recall_columns_min
        elif class_id in gate.pattern_classes:
            recall_min = gate.recall_structured_cells_min
        rows.append(_row(class_id, LEVEL_COLUMNS, tally, recall_min, gate.precision_columns_min))
    for class_id in gate.pattern_classes:
        cells = pooled.tallies.get((class_id, LEVEL_CELLS), empty)
        rows.append(_row(class_id, LEVEL_CELLS, cells, gate.recall_structured_cells_min, None))
        spans = pooled.tallies.get((class_id, LEVEL_SPANS), empty)
        in_text = class_id in gate.text_classes
        # Free-text precision is reported on its own and gated only in the pooled row.
        rows.append(
            _row(
                class_id, LEVEL_SPANS, spans, gate.recall_text_spans_min if in_text else None, None
            )
        )
        both = Tally(
            planted=cells.planted + spans.planted,
            found=cells.found + spans.found,
            right_label=cells.right_label + spans.right_label,
            detections_true=cells.detections_true + spans.detections_true,
            false_alarms=cells.false_alarms + spans.false_alarms,
        )
        rows.append(_row(class_id, LEVEL_POOLED, both, None, gate.precision_pooled_min))
        if in_text:
            # Free text on its own, beside the pooled figure that is gated.
            text_only.append(
                {
                    "class": class_id,
                    "planted": spans.planted,
                    "found": spans.found,
                    "false_alarms": spans.false_alarms,
                    "recall": _share(spans.found, spans.planted),
                    "precision": _share(
                        spans.detections_true, spans.detections_true + spans.false_alarms
                    ),
                    "precision_gated": False,
                    "pooled_precision": _share(
                        both.detections_true, both.detections_true + both.false_alarms
                    ),
                }
            )

    failures = sorted(
        f"below_threshold:{row['class']}:{row['level']}" for row in rows if not row["passed"]
    )
    # Fail closed, in the gate too: a column the manifest marks as PII, a quasi-identifier
    # or free text must never be cleared.
    if pooled.hidden_cleared:
        failures.append("pii_column_cleared")
    evidence: list[str] = []
    if require_evidence:
        for class_id, least in gate.min_planted_columns.items():
            if pooled.tallies.get((class_id, LEVEL_COLUMNS), empty).planted < least:
                evidence.append(f"too_few_planted_columns:{class_id}")
        for class_id in gate.text_classes:
            if pooled.tallies.get((class_id, LEVEL_SPANS), empty).planted < gate.min_planted_spans:
                evidence.append(f"too_few_planted_spans:{class_id}")
        if pooled.lookalike_columns < gate.min_lookalike_columns:
            evidence.append("too_few_lookalike_columns")
        if pooled.lookalike_spans < gate.min_lookalike_spans:
            evidence.append("too_few_lookalike_spans")
    failures.extend(sorted(evidence))

    def listed(counter: Counter, keys: tuple[str, ...]) -> list[dict[str, object]]:
        return [
            {**dict(zip(keys, key, strict=True)), "count": count}
            for key, count in sorted(counter.items())
        ]

    return {
        "report_version": REPORT_VERSION,
        "passed": not failures,
        "failures": failures,
        "evidence_checked": require_evidence,
        "config": {
            "gate": {"version": gate.version, "sha256": config.files[GATE_FILE].sha256},
            "recognisers": {
                "version": config.files[RECOGNISERS_FILE].version,
                "sha256": config.files[RECOGNISERS_FILE].sha256,
            },
        },
        "files": sorted(pooled.files, key=lambda item: item["sha256"]),
        "found_means": FOUND_MEANS,
        "rows": rows,
        "text_only": text_only,
        "label_errors": listed(pooled.label_errors, ("class", "engine_class", "level")),
        "missed_why": listed(pooled.missed, ("class", "level", "reason")),
        "false_alarm_why": listed(pooled.alarms, ("class", "level", "reason")),
        "not_gated": listed(pooled.not_gated, ("item", "outcome")),
        "undecidable": listed(pooled.undecidable, ("truth", "engine_class")),
        "lookalikes": {"columns": pooled.lookalike_columns, "spans": pooled.lookalike_spans},
        "clearing": {
            "pii_quasi_or_free_text_columns": pooled.hidden_columns,
            "of_those_cleared": pooled.hidden_cleared,
            "other_columns_cleared": pooled.other_cleared,
            "other_columns_not_cleared": pooled.other_uncleared,
            "not_cleared_basis": dict(sorted(pooled.uncleared_basis.items())),
        },
    }


def run_gate(
    pairs: list[tuple[Path, Path]], config: LoadedConfig, *, require_evidence: bool = False
) -> dict[str, object]:
    """The report for a list of (bundle folder, manifest file). Thresholds come from config."""
    if not pairs:
        raise EngineError(ErrorCode.GATE_INPUT_INVALID)
    gate = load_gate_settings(config)
    pooled = Pooled()
    for bundle, manifest_path in pairs:
        if not bundle.is_dir() or not manifest_path.is_file():
            raise EngineError(ErrorCode.GATE_INPUT_INVALID)
        tally_file(pooled, bundle, manifest_path, config, gate)
    return build_report(pooled, gate, config, require_evidence=require_evidence)


def report_bytes(report: dict[str, object]) -> bytes:
    return (json.dumps(report, sort_keys=True, indent=2) + "\n").encode("utf-8")
