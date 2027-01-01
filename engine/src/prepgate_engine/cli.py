# SPDX-License-Identifier: Apache-2.0
"""Command line entry point: `prepgate-engine`."""

import argparse
import contextlib
import hashlib
import json
import logging
import os
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from prepgate_engine import __version__, guard, serve, sigterm
from prepgate_engine.apply.checks import FINDINGS_AFTER_NAME, FINDINGS_BEFORE_NAME
from prepgate_engine.apply.export import (
    DATASET_NAME,
    MASKED_CSV_NAME,
    MASKED_XLSX_NAME,
    STALE_TEMP,
)
from prepgate_engine.checks import FINDINGS_NAME, validate_catalogue
from prepgate_engine.config import LoadedConfig, load_config
from prepgate_engine.context import Phase, RawFile, RunContext, inspect_fingerprint
from prepgate_engine.errors import (
    FILE_REFUSALS,
    EngineError,
    ErrorCode,
    LineageViolation,
    StepFailed,
    exc_type_name,
)
from prepgate_engine.guard import say_failed
from prepgate_engine.ingest.sniff import Container, sniff
from prepgate_engine.ingest.step import FILE_LOADED, read_raw
from prepgate_engine.ingest.xlsx_reader import list_sheets
from prepgate_engine.lineage import LINEAGE_NAME, LineageWriter, read_events, verify_chain
from prepgate_engine.logging_setup import LogEvent, log_event, setup_logging
from prepgate_engine.manifest import (
    MANIFEST_NAME,
    lineage_mismatch,
    saved_file,
    trailing_disposal,
    write_manifest,
)
from prepgate_engine.pack.step import build_pack
from prepgate_engine.pii.actions import check_descriptions, check_keep_reasons
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.pii.gate import REPORT_NAME as GATE_REPORT_NAME
from prepgate_engine.pii.gate import report_bytes, run_gate
from prepgate_engine.pii.text_scanner import NativeScanner
from prepgate_engine.pii.tokens import load_masking_settings
from prepgate_engine.pipeline import PHASE_COMPLETED, PHASE_STARTED, RUNNER, Pipeline
from prepgate_engine.preflight import preflight_config
from prepgate_engine.profile.step import PROFILE_NAME
from prepgate_engine.raw_file import (
    PENDING_NAME,
    RawRetention,
    dispose_after_failure,
    load_retention,
)
from prepgate_engine.readiness import SCORES_NAME, read_inputs, score_readiness, scores_bytes
from prepgate_engine.review_state import plans_for, recorded_columns
from prepgate_engine.roles.reviewed import (
    MAX_REVIEWED_BYTES,
    ApplyReview,
    ReviewedColumns,
    made_for,
    read_reviewed_columns,
)
from prepgate_engine.run_inputs import (
    RUN_INPUTS_NAME,
    RunInputs,
    build_run_inputs,
    read_run_inputs,
    run_inputs_bytes,
)
from prepgate_engine.secret_store import check_workspace_id, default_secret_store
from prepgate_engine.settings import (
    IngestSettings,
    load_dictionary,
    load_ingest_settings,
    load_parsing_settings,
)
from prepgate_engine.steps import default_pipeline
from prepgate_engine.storage import LocalFolderStorage

COLUMNS_NAME = "columns.json"
MAX_INPUTS_FILE_BYTES = 64 * 1024

EXIT_BROKEN = 1
EXIT_TAIL_NOT_CHECKED = 3


class _CleanExit(Exception):
    """Argparse finished on purpose: --help or --version."""


class _UsageError(Exception):
    """Argparse refused the command line. It carries nothing."""


class _SafeParser(argparse.ArgumentParser):
    """Argparse that never echoes an argument. Its own errors quote what was typed."""

    def error(self, message: str) -> NoReturn:
        say_failed(ErrorCode.USAGE)
        sys.stderr.write(self.format_usage())
        raise _UsageError

    def exit(self, status: int = 0, message: str | None = None) -> NoReturn:
        if status == 0:
            raise _CleanExit
        raise _UsageError


def _parser() -> argparse.ArgumentParser:
    parser = _SafeParser(prog="prepgate-engine")
    parser.add_argument("--version", action="version", version=f"prepgate-engine {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="run one phase on a local file")
    run.add_argument("--input", required=True, help="the file to check")
    run.add_argument("--out", required=True, help="folder for the run bundle")
    run.add_argument("--config", required=True, help="config folder")
    run.add_argument("--phase", required=True, choices=[phase.value for phase in Phase])
    run.add_argument("--workspace", required=True, help="workspace id")
    run.add_argument("--as-of", help="as-of date, YYYY-MM-DD. Inspect needs it")
    run.add_argument("--sheet", help="worksheet name, when the workbook has more than one")
    run.add_argument("--sheet-index", type=int, help="worksheet number, as `sheets` lists it")
    run.add_argument("--outcome", help="name of the outcome column")
    run.add_argument("--outcome-meaning", help="converted, churned, topped_up, defaulted, other")
    run.add_argument("--dataset-name")
    run.add_argument("--source-system")
    run.add_argument("--owner")
    run.add_argument("--purpose", help="what the data is for, for the pack (optional)")
    run.add_argument("--retention", help="how long the owner keeps the data (optional)")
    run.add_argument(
        "--synthetic", action="store_true", help="the data is synthetic: the pack says so"
    )
    run.add_argument("--use-case", action="append", help="may be given more than once")
    run.add_argument("--delimiter", help="comma, semicolon, tab or pipe, to override the choice")
    run.add_argument("--header-row", type=int, help="row number of the header, to override")
    run.add_argument(
        "--run-id",
        help="Inspect only: the id of this run, 32 characters 0-9 a-f (default: a new one)",
    )
    run.add_argument("--inputs", help="one JSON file with the run inputs, instead of the flags")
    run.add_argument(
        "--columns",
        help="a reviewed columns.json: confirmed roles, and for Apply the masking choices",
    )
    run.add_argument(
        "--raw-retention",
        choices=[item.value for item in RawRetention],
        help="Apply only: keep or delete the input file at the end (default: from config)",
    )

    sheets = commands.add_parser("sheets", help="list the worksheets of a workbook")
    sheets.add_argument("--input", required=True, help="the file to look at")
    sheets.add_argument("--config", required=True, help="config folder")

    gate = commands.add_parser(
        "gate", help="compare Inspect bundles of synthetic files with their manifests"
    )
    gate.add_argument("--bundle", action="append", required=True, help="an Inspect out folder")
    gate.add_argument(
        "--manifest", action="append", required=True, help="the generator manifest of that file"
    )
    gate.add_argument("--config", required=True, help="config folder")
    gate.add_argument("--report", help="where to write the report (default: in the bundle)")
    gate.add_argument(
        "--require-evidence",
        action="store_true",
        help="also fail when too little was planted: for a whole fixture set",
    )

    score = commands.add_parser(
        "score", help="score readiness again from a finished Apply bundle, no raw file"
    )
    score.add_argument("--bundle", required=True, help="the output folder of a finished Apply")
    score.add_argument("--config", required=True, help="config folder")
    score.add_argument("--out", required=True, help="file to write, outside the bundle")

    pack = commands.add_parser(
        "pack", help="draw the evidence pack again from a finished Apply bundle, no raw file"
    )
    pack.add_argument("--bundle", required=True, help="the output folder of a finished Apply")
    pack.add_argument("--config", required=True, help="config folder")
    pack.add_argument("--out", required=True, help="PDF file to write, outside the bundle")

    local = commands.add_parser(
        "serve", help="serve the local web app over HTTP on 127.0.0.1 only (local demo)"
    )
    local.add_argument(
        "--home",
        default=None,
        help="the local run store <home>/runs/<run_id>, an absolute path (default: "
        "$PREPGATE_HOME, which must be absolute too, or ../.local/prepgate)",
    )
    local.add_argument(
        "--config", default=serve.DEFAULT_CONFIG, help="config folder (default: ../config)"
    )
    local.add_argument(
        "--port", type=int, default=serve.DEFAULT_PORT, help="port on 127.0.0.1 (0: any free one)"
    )
    local.add_argument(
        "--web-origin",
        default=serve.DEFAULT_WEB_ORIGIN,
        help="the web app's origin, http://127.0.0.1:<port> or http://localhost:<port>",
    )

    verify = commands.add_parser("verify-lineage", help="check the hash chain of a lineage file")
    verify.add_argument("path")
    verify.add_argument("--manifest", help="manifest to check against (default: beside the file)")
    verify.add_argument(
        "--chain-only", action="store_true", help="check the chain and skip the manifest"
    )
    return parser


def _say(text: str) -> None:
    """Write a result line and flush it now. A result nobody received is a failure."""
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
        written = True
    except (OSError, ValueError, AttributeError):  # broken pipe, closed file, no stdout
        written = False
    if not written:
        raise EngineError(ErrorCode.OUTPUT_LOST)


def _finished_inspect(out: Path, input_sha256: str) -> str:
    """Check that `out` holds a finished, intact Inspect of this file. Returns its run id."""
    lineage_path = out / LINEAGE_NAME
    if not lineage_path.is_file():
        raise EngineError(ErrorCode.APPLY_NEEDS_INSPECT)
    report = verify_chain(lineage_path)
    if not report.ok or report.run_id is None:
        raise EngineError(ErrorCode.APPLY_NEEDS_INSPECT)
    events = read_events(lineage_path)

    def phases(operation: str) -> set[object]:
        return {
            event["parameters"].get("phase")  # type: ignore[union-attr]
            for event in events
            if event["step"] == RUNNER and event["operation"] == operation
        }

    if Phase.APPLY.value in phases(PHASE_STARTED):
        # An Apply killed while writing can leave a temporary file of an output, which
        # may hold masked cells, and this folder takes no further Apply to clean it. So
        # the refusal removes such files first, and changes nothing else (fix round 2, R7).
        storage = LocalFolderStorage(out)
        for key in storage.list():
            if STALE_TEMP.fullmatch(key):
                storage.delete(key)
        raise EngineError(ErrorCode.APPLY_ALREADY_RUN)
    if os.path.lexists(out / PENDING_NAME):
        # Only an Apply writes that note. This one would carry it into a finished bundle,
        # or write over the facts in it. It stays as it is (5b, fix round 5).
        raise EngineError(ErrorCode.APPLY_ALREADY_RUN)
    intact = lineage_mismatch(out / MANIFEST_NAME, lineage_path, report) is None
    if not intact or Phase.INSPECT.value not in phases(PHASE_COMPLETED):
        raise EngineError(ErrorCode.APPLY_NEEDS_INSPECT)
    registered = {
        event["parameters"].get("sha256")  # type: ignore[union-attr]
        for event in events
        if event["operation"] == FILE_LOADED
    }
    if registered != {input_sha256}:
        raise EngineError(ErrorCode.APPLY_INPUT_MISMATCH)
    return report.run_id


def _new_run_id(given: str | None) -> str:
    """The id of a new run: the one the local server gives, which is the run's folder in the
    store and what the web app shows, else a new one. A bad one is refused, never echoed."""
    if given is None:
        return uuid.uuid4().hex
    if not serve.RUN_ID.fullmatch(given):
        raise EngineError(ErrorCode.USAGE)
    return given


def _given_inputs(args: argparse.Namespace) -> dict[str, object]:
    """Run inputs from the flags, under the names `run_inputs.json` uses."""
    given = {
        "as_of_date": args.as_of,
        "sheet_name": args.sheet,
        "sheet_index": args.sheet_index,
        "outcome_column": args.outcome,
        "outcome_meaning": args.outcome_meaning,
        "dataset_name": args.dataset_name,
        "source_system": args.source_system,
        "owner": args.owner,
        "purpose": args.purpose,
        "retention": args.retention,
        "synthetic": True if args.synthetic else None,
        "use_cases": args.use_case,
        "delimiter": args.delimiter,
        "header_row": args.header_row,
    }
    return {key: value for key, value in given.items() if value is not None}


def _inspect_inputs(args: argparse.Namespace, settings: IngestSettings) -> RunInputs:
    """From the flags, or from one JSON file. Never from both. Inspect needs an as-of date."""
    flags = _given_inputs(args)
    if args.inputs is None:
        inputs = build_run_inputs(flags, settings)
    else:
        path = Path(args.inputs)
        if flags or not path.is_file() or path.stat().st_size > MAX_INPUTS_FILE_BYTES:
            raise EngineError(ErrorCode.RUN_INPUT_INVALID)
        inputs = read_run_inputs(path.read_bytes(), settings)
    if inputs.as_of_date is None:
        raise EngineError(ErrorCode.AS_OF_DATE_INVALID)
    return inputs


def _reviewed_columns(
    args: argparse.Namespace, config: LoadedConfig, settings: IngestSettings
) -> ReviewedColumns | None:
    """The roles a person confirmed, from `--columns`. Refused whole if anything is off."""
    if args.columns is None:
        return None
    path = Path(args.columns)
    if not path.is_file() or path.stat().st_size > MAX_REVIEWED_BYTES:
        raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
    return read_reviewed_columns(path.read_bytes(), load_dictionary(config), settings.max_columns)


def _saved_inputs(out: Path, settings: IngestSettings) -> RunInputs:
    """What Inspect saved, checked against the manifest. Apply reads the file the same way."""
    saved = out / RUN_INPUTS_NAME
    data: bytes | None = None
    recorded: object = None
    try:
        data = saved.read_bytes()
        recorded = json.loads((out / MANIFEST_NAME).read_bytes())["files"][RUN_INPUTS_NAME]
    except (OSError, ValueError, KeyError, TypeError):
        data = None
    if data is None or recorded != {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}:
        raise EngineError(ErrorCode.APPLY_INPUTS_CHANGED)
    return read_run_inputs(data, settings)


def _same_config(out: Path, config: LoadedConfig) -> None:
    """Apply runs with the config Inspect ran with, file for file. Or it does not run."""
    recorded: object = None
    try:
        recorded = json.loads((out / MANIFEST_NAME).read_bytes())["config_hashes"]
    except (OSError, ValueError, KeyError, TypeError):
        recorded = None
    if recorded != config.config_hashes:
        raise EngineError(ErrorCode.APPLY_CONFIG_CHANGED)


def _apply_review(
    args: argparse.Namespace,
    out: Path,
    config: LoadedConfig,
    settings: IngestSettings,
    input_sha256: str,
) -> tuple[ReviewedColumns, ApplyReview]:
    """What Apply starts from, checked before the run writes one byte.

    Returns the roles Inspect worked with (detection runs again with exactly those) and
    the review: the choices of `--columns`, or of the `columns.json` Inspect wrote when
    no file is given, which chooses nothing and so means every default.

    Keep on a PII column with no usable reason is refused here (spec AC 9, scenario 6),
    and so is a keep reason or a description that breaks the typed text rules (D60).
    The bundle is untouched, so the person can fix the file and run Apply again.
    """
    dictionary = load_dictionary(config)
    saved = saved_file(out, COLUMNS_NAME)
    at_inspect = read_reviewed_columns(saved, dictionary, settings.max_columns)
    recorded = json.loads(saved)
    names = list(recorded)
    classes = {name: recorded[name].get("pii_class") for name in names}
    reviewed = at_inspect
    if args.columns is not None:
        path = Path(args.columns)
        if not path.is_file() or path.stat().st_size > MAX_REVIEWED_BYTES:
            raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
        data = path.read_bytes()
        reviewed = read_reviewed_columns(data, dictionary, settings.max_columns)
        if not reviewed.names <= set(names):
            raise EngineError(ErrorCode.REVIEWED_COLUMNS_INVALID)
        if not made_for(data, inspect_fingerprint(input_sha256, config.config_hashes)):
            # Made from an Inspect of another file or config: its choices may not fit.
            raise EngineError(ErrorCode.REVIEWED_FROM_OTHER_INSPECT)
    recognisers = load_recognisers(config)
    masking = load_masking_settings(config)
    # The plans come in the column's place in the file, so the index an error names is
    # that place. The review screen takes its plans from the same function.
    plans = plans_for(recorded_columns(saved), reviewed, recognisers, masking)
    scanner = NativeScanner(recognisers)
    check_keep_reasons(plans, reviewed, masking, scanner)
    check_descriptions(plans, reviewed, masking, scanner)
    return at_inspect, ApplyReview(reviewed=reviewed, inspect_classes=classes)


def _forget_refused_run(bundle: LocalFolderStorage, out: Path, out_was_there: bool) -> None:
    """A file refused in Inspect leaves the output folder as it was before the run.

    Inspect starts in an empty folder and ingest writes no file, so the lineage log is the
    only thing there. It held the start of the phase and the refusal code, nothing else.
    The code goes to the result line and to the log instead. A folder the run made itself
    is removed again. Anything unexpected in the folder is left alone.
    """
    bundle.delete(LINEAGE_NAME)
    if not out_was_there:
        with contextlib.suppress(OSError):  # not empty after all, or already gone
            out.rmdir()


def _run(args: argparse.Namespace, pipeline: Pipeline) -> int:
    """One output folder holds one run: Inspect once into an empty folder, then Apply once.

    The config is checked whole before anything else: a bad file refuses the run and
    leaves the output folder and the input as they were.
    A file refused in Inspect stores nothing, and the same folder can take the next run.
    Any other failed or crashed phase ends the run. The next run needs a fresh folder.
    """
    input_path = Path(args.input).resolve()
    if not input_path.is_file():
        raise EngineError(ErrorCode.INPUT_NOT_FOUND)
    check_workspace_id(args.workspace)
    config = load_config(Path(args.config))
    # Every config file the steps will read, parsed now. A bad one stops the run before
    # any step, any lineage line and any deletion of the raw file.
    settings = preflight_config(config)
    phase = Phase(args.phase)
    raw = RawFile(LocalFolderStorage(input_path.parent), input_path.name)
    retention = RawRetention.KEEP
    if phase is Phase.INSPECT and args.raw_retention is not None:
        # The raw file is read again by Apply. Only Apply keeps or deletes it.
        raise EngineError(ErrorCode.USAGE)
    if phase is Phase.APPLY:
        retention = RawRetention(args.raw_retention or load_retention(config))
        if retention is RawRetention.DELETE and Path(args.input).is_symlink():
            # Deleting through a link would delete a file the caller did not name.
            raise EngineError(ErrorCode.RAW_DELETE_REFUSED)

    out = Path(args.out).resolve()
    if input_path.is_relative_to(out):
        raise EngineError(ErrorCode.OUTPUT_HOLDS_INPUT)
    review: ApplyReview | None = None
    if phase is Phase.INSPECT:
        inputs = _inspect_inputs(args, settings)
        reviewed = _reviewed_columns(args, config, settings)
        if out.exists() and (not out.is_dir() or any(out.iterdir())):
            raise EngineError(ErrorCode.OUTPUT_NOT_EMPTY)
        run_id = _new_run_id(args.run_id)
    else:
        if _given_inputs(args) or args.inputs is not None or args.run_id is not None:
            # Apply reads the file exactly as Inspect did. It takes no new run inputs, and
            # its run id is the one in the lineage of the Inspect it carries on.
            raise EngineError(ErrorCode.RUN_INPUT_INVALID)
        input_sha256 = raw.storage.sha256(raw.key)
        identity = raw.storage.identity(raw.key)
        if retention is RawRetention.DELETE and (identity is None or identity[2] > 1):
            # A second name would keep the contents after the delete (fix round 1, S1).
            raise EngineError(ErrorCode.RAW_FILE_HAS_LINKS)
        raw = RawFile(raw.storage, raw.key, sha256=input_sha256, identity=identity)
        run_id = _finished_inspect(out, input_sha256)
        inputs = _saved_inputs(out, settings)
        _same_config(out, config)
        reviewed, review = _apply_review(args, out, config, settings, input_sha256)

    out_was_there = out.exists()
    bundle = LocalFolderStorage(out)
    lineage = LineageWriter(
        bundle.root / LINEAGE_NAME, run_id=run_id, config_hashes=config.config_hashes
    )
    ctx = RunContext(
        run_id=run_id,
        workspace_id=args.workspace,
        phase=phase,
        storage=bundle,
        secrets=default_secret_store(args.workspace),
        config=config,
        lineage=lineage,
        raw=raw,
        run_inputs=inputs,
        reviewed=reviewed,
        apply_review=review,
        raw_retention=retention.value,
    )
    # SIGTERM (`docker stop`, the local server's cancel) cancels the steps like Ctrl-C.
    # After them it waits: the disposal after a failure and the manifest are never cut
    # in half (slice 0b-1, fix round 1). See `sigterm.py`.
    with sigterm.watch():
        refusal: EngineError | None = None
        try:
            with sigterm.cancellable():
                ctx = pipeline.run(ctx)
        except EngineError as error:
            if phase is not Phase.INSPECT or error.code not in FILE_REFUSALS:
                dispose_after_failure(ctx)
                raise
            refusal = error
        except BaseException:
            # Scenario 10 and cancel: with `delete` the raw file goes whatever happened.
            dispose_after_failure(ctx)
            raise
        if refusal is not None:
            _forget_refused_run(bundle, out, out_was_there)
            log_event(LogEvent.FILE_REFUSED, level=logging.WARNING, code=refusal.code.value)
            _say(
                json.dumps(
                    {"status": "refused", "code": refusal.code.value, "phase": phase.value},
                    sort_keys=True,
                )
            )
            raise refusal
        result = {
            "status": "ok",
            "run_id": run_id,
            "phase": args.phase,
            "lineage": LINEAGE_NAME,
            "manifest": MANIFEST_NAME,
        }
        if phase is Phase.INSPECT:
            # The draft column sidecar and what the person said about the run. Metadata only.
            columns = json.dumps(ctx.columns_json(), sort_keys=True, indent=2) + "\n"
            bundle.write_bytes(COLUMNS_NAME, columns.encode("utf-8"))
            bundle.write_bytes(RUN_INPUTS_NAME, run_inputs_bytes(inputs))
            result.update(columns=COLUMNS_NAME, run_inputs=RUN_INPUTS_NAME)
            if bundle.exists(PROFILE_NAME):
                result["profile"] = PROFILE_NAME
            if bundle.exists(FINDINGS_NAME):
                result["findings"] = FINDINGS_NAME
        else:
            named = {
                "dataset": DATASET_NAME,
                "columns": COLUMNS_NAME,
                "findings_before": FINDINGS_BEFORE_NAME,
                "findings_after": FINDINGS_AFTER_NAME,
                "export": MASKED_CSV_NAME if bundle.exists(MASKED_CSV_NAME) else MASKED_XLSX_NAME,
                "scores": SCORES_NAME,
            }
            result.update({key: name for key, name in named.items() if bundle.exists(name)})
        write_manifest(bundle, config, lineage)
        # Store these two outside the bundle. They are what catches a rewritten log.
        result["lineage_event_count"] = lineage.next_seq
        result["lineage_head_hash"] = lineage.head_hash
        _say(json.dumps(result, sort_keys=True))
        return 0


def _sheets(args: argparse.Namespace) -> int:
    """List the worksheets of a workbook as one JSON line. No cell is read."""
    input_path = Path(args.input).resolve()
    if not input_path.is_file():
        raise EngineError(ErrorCode.INPUT_NOT_FOUND)
    config = load_config(Path(args.config))
    settings = load_ingest_settings(config)
    data, _ = read_raw(RawFile(LocalFolderStorage(input_path.parent), input_path.name), settings)
    container = sniff(data, max_zip_entries=settings.max_zip_entries)
    listed = (
        list_sheets(data, settings, load_parsing_settings(config))
        if container is Container.XLSX
        else []
    )
    result = {
        "format": container.value,
        "sheets": [
            {
                "index": sheet.index,
                "name": sheet.name,
                "name_shown": sheet.name_shown,
                "visible": sheet.visible,
            }
            for sheet in listed
        ],
    }
    _say(json.dumps(result, sort_keys=True))
    return 0


def _gate(args: argparse.Namespace) -> int:
    """0: every gated number meets its threshold. 1: one does not, or too little was planted.

    Only synthetic fixtures have a manifest. `run` never reads one.
    """
    bundles, manifests = args.bundle, args.manifest
    if len(bundles) != len(manifests) or (len(bundles) > 1 and args.report is None):
        raise EngineError(ErrorCode.USAGE)
    config = load_config(Path(args.config))
    pairs = [
        (Path(bundle).resolve(), Path(manifest).resolve())
        for bundle, manifest in zip(bundles, manifests, strict=True)
    ]
    target = Path(args.report).resolve() if args.report else pairs[0][0] / GATE_REPORT_NAME
    # The report goes inside a bundle folder or beside one, nowhere else.
    if not any(target.parent in (bundle, bundle.parent) for bundle, _ in pairs):
        raise EngineError(ErrorCode.USAGE)
    report = run_gate(pairs, config, require_evidence=args.require_evidence)
    LocalFolderStorage(target.parent).write_bytes(target.name, report_bytes(report))
    failures = report["failures"]
    assert isinstance(failures, list)
    log_event(LogEvent.GATE_COMPLETED, level=logging.INFO, failures=len(failures))
    _say(
        json.dumps(
            {
                "status": "passed" if report["passed"] else "failed",
                "report": target.name,
                "failures": failures,
                # Free text on its own, beside the pooled figures the gate holds.
                "text_only": report["text_only"],
            },
            sort_keys=True,
        )
    )
    return 0 if report["passed"] else EXIT_BROKEN


def _finished_apply(
    bundle: Path, refusal: ErrorCode = ErrorCode.SCORE_BUNDLE_INVALID
) -> dict[str, object]:
    """The manifest of a finished, intact Apply in `bundle`. Refused otherwise."""
    lineage_path = bundle / LINEAGE_NAME
    manifest: object = None
    if lineage_path.is_file():
        report = verify_chain(lineage_path)
        if report.ok and lineage_mismatch(bundle / MANIFEST_NAME, lineage_path, report) is None:
            events = read_events(lineage_path)
            done = any(
                event["step"] == RUNNER
                and event["operation"] == PHASE_COMPLETED
                and event["parameters"].get("phase") == Phase.APPLY.value  # type: ignore[union-attr]
                for event in events
            )
            if done:
                manifest = json.loads((bundle / MANIFEST_NAME).read_bytes())
    if not isinstance(manifest, dict):
        raise EngineError(refusal)
    return manifest


def _score(args: argparse.Namespace) -> int:
    """Score readiness from a finished Apply bundle with the config given. The bundle is
    not changed: the scores go to `--out`, outside it. Same bundle and config: the same
    bytes as the score step of Apply wrote (spec AC 18)."""
    bundle = Path(args.bundle).resolve()
    target = Path(args.out).resolve()
    if not bundle.is_dir() or target.is_relative_to(bundle) or target.is_dir():
        raise EngineError(ErrorCode.USAGE)
    manifest = _finished_apply(bundle)
    files = manifest.get("files")

    def read(name: str) -> bytes:
        data = (bundle / name).read_bytes()
        if name != LINEAGE_NAME:
            recorded = files.get(name) if isinstance(files, dict) else None
            if recorded != {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}:
                raise EngineError(ErrorCode.SCORE_BUNDLE_INVALID)
        return data

    try:
        inputs = read_inputs(read)
    except OSError:
        inputs = None
    if inputs is None:
        raise EngineError(ErrorCode.SCORE_BUNDLE_INVALID)
    config = load_config(Path(args.config))
    validate_catalogue(config)
    document = score_readiness(inputs, config)
    LocalFolderStorage(target.parent).write_bytes(
        target.name, scores_bytes(document), overwrite=True
    )
    verdicts = {result["use_case"]: result["verdict"] for result in document["results"]}
    _say(json.dumps({"status": "ok", "scores": target.name, "verdicts": verdicts}, sort_keys=True))
    return 0


def _pack(args: argparse.Namespace) -> int:
    """Draw the evidence pack from a finished Apply bundle with the config given. The
    bundle is not changed: the PDF goes to `--out`, outside it. Same bundle and config:
    the same bytes as the pack step of Apply wrote. Only the files under
    config/regulatory/ and the optional config/pack/branding.yaml change what the pack
    says; it prints the regulatory ones it used."""
    bundle = Path(args.bundle).resolve()
    target = Path(args.out).resolve()
    if not bundle.is_dir() or target.is_relative_to(bundle) or target.is_dir():
        raise EngineError(ErrorCode.USAGE)
    manifest = _finished_apply(bundle, ErrorCode.PACK_BUNDLE_INVALID)
    files = manifest.get("files")
    versions = manifest.get("config_versions")
    if not isinstance(files, dict) or not isinstance(versions, dict):
        raise EngineError(ErrorCode.PACK_BUNDLE_INVALID)

    def read(name: str) -> bytes:
        data: bytes | None = None
        try:
            data = (bundle / name).read_bytes()
        except OSError:
            data = None
        recorded = files.get(name)
        if data is None or recorded != {
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }:
            raise EngineError(ErrorCode.PACK_BUNDLE_INVALID)
        return data

    config = load_config(Path(args.config))
    pdf, pages, _ = build_pack(
        read, lambda name: name in files, read_events(bundle / LINEAGE_NAME), versions, config
    )
    LocalFolderStorage(target.parent).write_bytes(target.name, pdf, overwrite=True)
    _say(json.dumps({"status": "ok", "pack": target.name, "pages": pages}, sort_keys=True))
    return 0


def _verify(args: argparse.Namespace) -> int:
    """0: verified. 1: broken. 3: the chain holds, but part of it is not anchored: there
    is no manifest to check the tail, or events follow the manifest (slice 2b-1)."""
    path = Path(args.path)
    if not path.is_file():
        raise EngineError(ErrorCode.LINEAGE_NOT_FOUND)
    report = verify_chain(path)
    if not report.ok:
        _say(f"BROKEN line {report.broken_line} {report.reason}")
        return EXIT_BROKEN
    anchor = _pack_anchor(path)
    if anchor is False:
        _say("BROKEN the pack anchor is not on the chain")
        return EXIT_BROKEN
    if args.chain_only:
        _say(f"OK {report.events} events, chain only, tail not checked{anchor or ''}")
        return 0
    manifest = Path(args.manifest) if args.manifest else path.parent / MANIFEST_NAME
    if not args.manifest and not manifest.is_file():
        _say(
            f"CHAIN OK {report.events} events. TAIL NOT CHECKED: there is no manifest.json "
            "beside the file, so lines cut from the end would not show. "
            "Pass --chain-only to accept that."
        )
        return EXIT_TAIL_NOT_CHECKED
    mismatch = lineage_mismatch(manifest, path, report)
    if mismatch is None:
        missing = _missing_disposal(path)
        if missing:
            _say(f"BROKEN {missing}")
            return EXIT_BROKEN
        _say(f"OK {report.events} events, head {report.head_hash}{anchor or ''}")
        return 0
    # Events written after the manifest, in a shape the engine writes (slice 2b-1).
    apply_steps = frozenset(
        step.name for step in default_pipeline().steps if step.phase is Phase.APPLY
    )
    trailing = trailing_disposal(manifest, path, report, apply_steps)
    if trailing is None:
        _say(f"BROKEN the log does not match the manifest: {mismatch}")
        return EXIT_BROKEN
    anchored = report.events - trailing.events
    # Only the manifest's part may vouch for a pack anchor (fix round 1, B1).
    anchor = _pack_anchor(path, upto=anchored)
    if anchor is False:
        _say("BROKEN the pack anchor is not on the chain")
        return EXIT_BROKEN
    noun = "event" if trailing.events == 1 else "events"
    shape = "a failed Apply and its disposal" if trailing.failed_apply else "the server's disposal"
    _say(
        f"CHAIN OK {report.events} events. "
        f"MANIFEST OK {anchored} events, head {_manifest_head(manifest)}{anchor or '.'} "
        f"NOT ANCHORED: {trailing.events} {noun} after the manifest, not anchored by it: "
        f"{shape}, ending with {trailing.operation} ({trailing.when}). "
        f"Log head {report.head_hash}."
    )
    return EXIT_TAIL_NOT_CHECKED


def _missing_disposal(path: Path) -> str | None:
    """A log in a local server's run folder whose run expired must hold the sweep's
    disposal: the sweep records it in an intact lineage, and only when it cannot does it
    write `raw_deletion.json` instead. A log cut back to its manifest would read clean
    without this. Other disposals cannot be told from the bundle alone (ADR 0001)."""
    run = path.parent.parent
    if path.parent.name != "bundle" or not (run / "expired.json").is_file():
        return None
    if (run / "raw_deletion.json").exists():
        return None
    return "the run's expired.json records a deletion that is not in the log"


def _manifest_head(manifest: Path) -> str:
    """The head hash a manifest that `trailing_disposal` accepted holds."""
    return str(json.loads(manifest.read_bytes())["lineage_head_hash"])


def _pack_anchor(path: Path, upto: int | None = None) -> str | bool | None:
    """The anchor the evidence pack printed on its cover, checked against the chain.

    The pack is drawn before its own event and the end of the run, so its cover names an
    earlier head than the log's last one (fix round 1, S4). Returns the text to add to the
    result line, None when the log has no pack, or False when the anchor the pack recorded
    is not an event of this chain. Call only on a chain that verified."""
    events = read_events(path)[:upto]
    written = [e for e in events if e["step"] == "pack" and e["operation"] == "pack_written"]
    if not written:
        return None
    pack_event = written[-1]
    parameters = pack_event["parameters"]
    seq, digest = parameters.get("anchor_seq"), parameters.get("anchor_hash")  # type: ignore[union-attr]
    # The anchor is the event just before the pack's own (fix round 2, R3): an earlier
    # real event of the chain is not what the cover printed.
    if type(seq) is not int or seq != int(pack_event["seq"]) - 1 or seq < 0:
        return False
    if events[seq]["hash"] != digest:
        return False
    return f". Pack anchor: {seq + 1} events, hash {digest}, on the chain."


def _serve(args: argparse.Namespace) -> int:
    """Serve the local web app until Ctrl-C or SIGTERM. One JSON line on stdout says where."""

    def announce(port: int) -> None:
        listening = {
            "status": "listening",
            "host": serve.HOST,
            "port": port,
            "engine_version": __version__,
        }
        _say(json.dumps(listening, sort_keys=True))

    return serve.serve(args.home, Path(args.config), args.port, args.web_origin, announce=announce)


def _dispatch(argv: Sequence[str] | None, pipeline: Pipeline | None) -> int:
    failure: EngineError | None = None
    exc_class: type | None = None
    try:
        setup_logging()
        args = _parser().parse_args(argv)
        if args.command == "run":
            return _run(args, pipeline or default_pipeline())
        if args.command == "sheets":
            return _sheets(args)
        if args.command == "gate":
            return _gate(args)
        if args.command == "score":
            return _score(args)
        if args.command == "pack":
            return _pack(args)
        if args.command == "serve":
            return _serve(args)
        return _verify(args)
    except _CleanExit:
        return 0
    except _UsageError:
        return 2
    except EngineError as error:
        failure = error
    except BaseException as error:
        exc_class = type(error)

    # Out of the except block: the new error below is not chained to the one caught.
    if failure is None:
        assert exc_class is not None
        interrupted = issubclass(exc_class, KeyboardInterrupt)
        failure = EngineError(ErrorCode.INTERRUPTED if interrupted else ErrorCode.UNEXPECTED_ERROR)
        log_event(
            LogEvent.RUN_FAILED,
            level=logging.ERROR,
            code=failure.code.value,
            exc_type=exc_type_name(exc_class),
        )
    if isinstance(failure, StepFailed):
        where = f" at step {failure.step} ({failure.exc_type})"
    elif isinstance(failure, LineageViolation):
        where = f" at step {failure.step}"
    else:
        where = f" ({exc_type_name(exc_class)})" if exc_class is not None else ""
    say_failed(failure.code, where, failure.message)
    return 130 if failure.code is ErrorCode.INTERRUPTED else 1


def main(argv: Sequence[str] | None = None, *, pipeline: Pipeline | None = None) -> int:
    """Run the CLI and return the exit code. It never raises, not even SystemExit.

    This is the outer guard. Whatever goes wrong, the caller sees an engine code, a
    fixed message and at most the class name of the exception. Never its text and
    never a traceback. The process hooks are installed first and put back at the end,
    so a caller that imports `main` keeps its own hooks.
    """
    restore = guard.install()
    try:
        seen = guard.failure_count()
        code = _dispatch(argv, pipeline)
        if code == 0 and guard.failure_count() > seen:
            say_failed(ErrorCode.BACKGROUND_FAILURE)
            code = 1
        return code
    finally:
        restore()


def entry(argv: Sequence[str] | None = None, *, pipeline: Pipeline | None = None) -> NoReturn:
    """The console script. Keeps the hooks for the whole life of the process, and once a
    run's steps have begun, a SIGTERM never ends it before it exits on its own."""
    guard.install()
    sigterm.keep_to_exit()
    guard.exit_process(main(argv, pipeline=pipeline))
