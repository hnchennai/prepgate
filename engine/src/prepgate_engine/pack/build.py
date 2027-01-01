# SPDX-License-Identifier: Apache-2.0
"""Builds the evidence pack's HTML from the bundle files and the lineage log.

Every number in the pack comes from a bundle file: `run_inputs.json`, `columns.json`,
`findings_before.json`, `findings_after.json`, `scores.json` and `lineage.jsonl`. The pack
never reads the data frame, the raw file or the masked export, so it cannot print a cell.
What it prints, and nothing else:

- counts, shares and scores as the files hold them, check ids and names, config text;
- column safe names from the ingest report, as every other bundle file does;
- what a person typed for the run (dataset name, owner and so on) and the keep reasons in
  `columns.json`, which were scanned for IDs before Apply took them;
- SHA-256 digests, sizes, the run id and times from lineage.

No token and no value is printed, so no token can be linked to a value. The text is
escaped once, here, before WeasyPrint sees it. There is no JavaScript.
"""

import html
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from importlib import resources
from typing import Any

from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.pack.config import (
    ALL_CHECKS,
    SECTION_NUMBER,
    SECTIONS,
    Classification,
    PackConfig,
    date_words,
)

# The cover's first line. An optional `config/pack/branding.yaml` adds a credit (spec D41).
PRODUCT = "PrepGate"
FOOTER = "Pre-flight check. Not a certification."
TITLE = "Evidence pack"
PACK_STEP = "pack"
# The instrument section 2 names: the RBI draft guidance, by the id in its mapping file.
RBI_DRAFT = "rbi-dg-draft-2026-07"
# Steps whose events change cells, columns or masking choices, or the raw file.
TRANSFORM_STEPS = ("review", "standardise", "mask", "export", "raw_file")
# Bundle files whose bytes are final when the pack is drawn. The pack prints their
# SHA-256 and size: the manifest's facts it can know before the manifest is written.
FINAL_FILES = (
    "run_inputs.json",
    "profile.json",
    "findings.json",
    "findings_before.json",
    "findings_after.json",
    "columns.json",
    "dataset.parquet",
    "masked.csv",
    "masked.xlsx",
    "scores.json",
)
_RUN_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
_IST = timedelta(hours=5, minutes=30)
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

STATUS_ICON = {"pass": "✓", "warn": "▲", "fail": "✗"}
VERDICT_STATUS = {"ready": "pass", "ready_with_fixes": "warn", "not_ready": "fail"}
ACTION_SOURCE = {
    "default": "Default",
    "user": "Review",
    "fallback_default": "Default (choice not offered for the class)",
    "default_unsure": "Default, engine unsure",
    "residual_scan": "Residual scan",
    "not_pii": "No class",
}
REASONS = {
    "local_run": "Not deleted, local run",
    "changed_since_read": "Not deleted: the file changed after Apply read it",
    "not_found": "Not deleted: the file was not there",
    "still_present": "Not deleted: the file was still there after the delete",
    "moved": "Not deleted or not confirmed: the file was moved, or the disk cannot tell",
    "raw_folder_missing": "Not deleted: the folder of the file was not there",
}


@dataclass(frozen=True)
class Bundle:
    """What the pack reads. Built by `read_bundle` from the files and the log."""

    run_inputs: dict[str, Any]
    columns: dict[str, dict[str, Any]]
    before: dict[str, Any]
    after: dict[str, Any]
    scores: dict[str, Any]
    files: tuple[tuple[str, str, int], ...]
    events: tuple[dict[str, Any], ...]
    run_versions: dict[str, str]


def cut_before_pack(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The events up to the pack step's own. The pack prints the head of this part."""
    for index, event in enumerate(events):
        if event["step"] == PACK_STEP:
            return events[:index]
    return events


def read_bundle(
    read: Callable[[str], bytes],
    exists: Callable[[str], bool],
    events: list[dict[str, Any]],
    run_versions: Mapping[str, str],
) -> Bundle:
    """Read the bundle files the pack prints. Refused when one is missing or not JSON."""
    import hashlib

    def document(name: str) -> dict[str, Any]:
        try:
            value = json.loads(read(name))
        except (OSError, ValueError, EngineError):
            value = None
        if not isinstance(value, dict):
            raise EngineError(ErrorCode.PACK_INPUT_INVALID)
        return value

    cut = cut_before_pack(events)
    if not cut:
        raise EngineError(ErrorCode.PACK_INPUT_INVALID)
    files = []
    for name in FINAL_FILES:
        if exists(name):
            data = read(name)
            files.append((name, hashlib.sha256(data).hexdigest(), len(data)))
    return Bundle(
        run_inputs=document("run_inputs.json"),
        columns=document("columns.json"),
        before=document("findings_before.json"),
        after=document("findings_after.json"),
        scores=document("scores.json"),
        files=tuple(files),
        events=tuple(cut),
        run_versions=dict(run_versions),
    )


# --- small formatters ---


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def indian(value: int) -> str:
    """1,00,000: the Indian grouping of DESIGN.md."""
    sign, digits = ("-", str(-value)) if value < 0 else ("", str(value))
    if len(digits) <= 3:
        return sign + digits
    head, tail = digits[:-3], digits[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return sign + ",".join([part for part in (head, *groups) if part] + [tail])


def count(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, int):
        return "not given" if value is None else esc(value)
    return indian(value)


def share(value: object) -> str:
    return f"{value:.6f}" if isinstance(value, float | int) and not isinstance(value, bool) else "-"


def ist(stamp: str) -> str:
    """A UTC time stamp from lineage as 3 Dec 2026, 21:32 IST."""
    moment = datetime.fromisoformat(stamp) + _IST
    return f"{moment.day} {_MONTHS[moment.month - 1]} {moment.year}, {moment:%H:%M} IST"


def words(code: object) -> str:
    """A code written in code or config, as words: `not_run` is `not run`."""
    return esc(str(code).replace("_", " "))


def status(kind: str, label: str) -> str:
    return f'<span class="status {kind}">{STATUS_ICON[kind]} {esc(label)}</span>'


def mono(value: object) -> str:
    return f'<span class="mono">{esc(value)}</span>'


def table(
    head: Iterable[str],
    rows: Iterable[Iterable[str]],
    numeric: set[int] = frozenset(),
    kind: str = "",
) -> str:
    """A table whose header repeats on every page. Cells are HTML already. `kind` names a
    layout of column widths in the stylesheet."""
    cells = "".join(
        f'<th class="num">{esc(h)}</th>' if i in numeric else f"<th>{esc(h)}</th>"
        for i, h in enumerate(head)
    )
    body = "".join(
        "<tr>"
        + "".join(
            f'<td class="num">{cell}</td>' if i in numeric else f"<td>{cell}</td>"
            for i, cell in enumerate(row)
        )
        + "</tr>"
        for row in rows
    )
    css = f' class="{kind}"' if kind else ""
    return f"<table{css}><thead><tr>{cells}</tr></thead><tbody>{body}</tbody></table>"


def facts(rows: Iterable[tuple[str, str]]) -> str:
    body = "".join(f"<tr><th>{esc(k)}</th><td>{v}</td></tr>" for k, v in rows)
    return f'<table class="facts"><tbody>{body}</tbody></table>'


def heading(key: str) -> str:
    number = SECTION_NUMBER[key]
    title = dict(SECTIONS)[key]
    return f"<h2>{number}. {esc(title)}</h2>"


def section_ref(key: str) -> str:
    return f"{SECTION_NUMBER[key]} {dict(SECTIONS)[key]}"


# --- facts from lineage ---


@dataclass(frozen=True)
class RunFacts:
    run_id: str
    engine_version: str
    config_hashes: dict[str, str]
    inspect_started: str | None
    apply_started: str | None
    upload: dict[str, Any]
    anchor: dict[str, Any]
    inspect_events: int
    apply_events: list[dict[str, Any]]


def run_facts(bundle: Bundle) -> RunFacts:
    events = list(bundle.events)
    starts = [
        (index, event["parameters"].get("phase"))
        for index, event in enumerate(events)
        if event["step"] == "runner" and event["operation"] == "phase_started"
    ]
    apply_at = next((index for index, phase in starts if phase == "apply"), None)
    if apply_at is None:
        raise EngineError(ErrorCode.PACK_INPUT_INVALID)
    loaded = next(
        (e for e in events[apply_at:] if e["operation"] == "file_loaded"),
        None,
    )
    run_id = str(events[0]["run_id"])
    if loaded is None or not _RUN_ID.fullmatch(run_id):
        raise EngineError(ErrorCode.PACK_INPUT_INVALID)
    inspect_at = next((index for index, phase in starts if phase == "inspect"), None)
    return RunFacts(
        run_id=run_id,
        engine_version=str(events[-1]["engine_version"]),
        config_hashes=dict(events[-1]["config_hashes"]),
        inspect_started=None if inspect_at is None else events[inspect_at]["timestamp"],
        apply_started=events[apply_at]["timestamp"],
        upload=dict(loaded["parameters"]),
        anchor=events[-1],
        inspect_events=apply_at,
        apply_events=events[apply_at:],
    )


# --- the sections ---


def cover_line(credit: str | None) -> str:
    """`PrepGate`, or `PrepGate by <credit>` when the branding file gives one."""
    return PRODUCT if credit is None else f"{PRODUCT} by {credit}"


def _cover(bundle: Bundle, run: RunFacts, pack: PackConfig) -> str:
    inputs = bundle.run_inputs
    name = inputs.get("dataset_name") or "Dataset with no name given"
    upload = run.upload
    config_rows = [
        (
            mono(path),
            esc(bundle.run_versions.get(path, "not recorded")),
            f'<span class="hash">{esc(digest)}</span>',
        )
        for path, digest in sorted(run.config_hashes.items())
    ]
    pack_rows = [
        (mono(path), esc(version), f'<span class="hash">{esc(digest)}</span>')
        for path, version, digest in pack.files
    ]
    anchor = run.anchor
    return (
        '<section class="cover">'
        f'<p class="brand">{esc(cover_line(pack.credit))}</p>'
        f"{heading('cover')}"
        f'<p class="dataset">{esc(name)}</p>'
        f'<p class="lead">{esc(TITLE)}. {esc(FOOTER)}</p>'
        + facts(
            [
                ("Run id", mono(run.run_id)),
                (
                    "Inspect",
                    esc(ist(run.inspect_started)) if run.inspect_started else "not recorded",
                ),
                ("Apply", esc(ist(run.apply_started)) if run.apply_started else "not recorded"),
                ("Upload SHA-256", f'<span class="hash">{esc(upload.get("sha256"))}</span>'),
                ("Upload size", f"{count(upload.get('size_bytes'))} bytes"),
                ("Engine", f"prepgate-engine {esc(run.engine_version)}"),
            ]
        )
        + f"<p>Lineage up to the pack: {indian(int(anchor['seq']) + 1)} events, hash "
        f'<span class="hash">{esc(anchor["hash"])}</span>. The full log continues after '
        "the pack is written; <code>prepgate-engine verify-lineage</code> shows both.</p>"
        + '<p class="muted">Keep this hash outside the bundle. It is what shows a '
        "rewritten lineage log (section 7).</p>"
        "<h3>Config files of the run</h3>"
        + table(("File", "Version", "SHA-256"), config_rows)
        + "<h3>Mapping and classification files this pack was drawn with</h3>"
        + table(("File", "Version", "SHA-256"), pack_rows)
        + "</section>"
    )


def _masking_limits() -> str:
    text = resources.files("prepgate_engine.pack").joinpath("masking_limits.md").read_text("utf-8")
    items = []
    for line in text.splitlines():
        if not line.startswith("- "):
            raise EngineError(ErrorCode.PACK_INPUT_INVALID)
        parts = line[2:].split("`")
        items.append(
            "".join(f"<code>{esc(p)}</code>" if i % 2 else esc(p) for i, p in enumerate(parts))
        )
    return "<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"


def _scope(bundle: Bundle, pack: PackConfig) -> str:
    instrument = next((i for i in pack.instruments if i.instrument == RBI_DRAFT), None)
    if instrument is None:
        # Section 2 names the RBI draft and its dates; without its mapping file, no pack.
        raise EngineError(ErrorCode.PACK_INPUT_INVALID)
    synthetic = bundle.run_inputs.get("synthetic") is True
    parts = [
        '<section class="major">',
        heading("scope"),
        "<p>PrepGate is a pre-flight check of a data file before it reaches an AI model. "
        "It counts what it can see in the file, masks personal data and says what is ready "
        "for which use. It is not a certification, an audit or legal advice. Each readiness "
        "result also lists what cannot be told from the file (section 8).</p>",
        f'<p class="note">The {esc(instrument.issuer)} guidance this pack maps to, '
        f"{esc(instrument.title)}, is a {esc(instrument.status)}: issued "
        f"{esc(instrument.issued_on)}, comments closed {esc(instrument.comments_closed_on)}. "
        "It can change before it is final. Every mapping row in section 9 is a proposal "
        "until the owner agrees it, and unverified until the owner has checked it against "
        "the source text and dated it.</p>",
    ]
    if synthetic:
        parts.append(
            '<p class="note">The run inputs say this data is synthetic: made up for a '
            "demonstration, not customer data.</p>"
        )
    parts += [
        "<h3>Limits of masking, stated plainly</h3>",
        "<p>Word for word from the engine's documentation.</p>",
        _masking_limits(),
        "</section>",
    ]
    return "".join(parts)


def _role(meta: Mapping[str, Any]) -> tuple[str | None, str]:
    """The role the checks use and its basis, by the rule of the checks."""
    confirmed = meta.get("role")
    if confirmed == "none":
        return None, "confirmed none"
    if confirmed:
        return str(confirmed), "confirmed"
    suggestion = meta.get("role_suggestion") or {}
    role, band = suggestion.get("role"), suggestion.get("band")
    if role and band == "high":
        return str(role), "suggested, high band"
    if role:
        return None, f"suggested {role}, {band} band, not used"
    return None, "none"


def tier_of(meta: Mapping[str, Any], classification: Classification) -> tuple[str, str]:
    # A protected attribute first, whatever its class (fix round 1, S5).
    if meta.get("protected"):
        return classification.protected_tier, "protected attribute"
    pii_class = meta.get("pii_class")
    if pii_class in classification.by_class:
        return classification.by_class[pii_class], f"class {pii_class}"
    role, _ = _role(meta)
    if role in classification.by_role:
        return classification.by_role[role], f"role {role}"
    return classification.default_tier, "not classified, fails closed"


def _ordered(columns: Mapping[str, Mapping[str, Any]]) -> list[tuple[str, Mapping[str, Any]]]:
    return sorted(columns.items(), key=lambda item: item[1].get("position") or 0)


def _classification(bundle: Bundle, pack: PackConfig) -> str:
    classes = pack.classification
    rows = []
    for name, meta in _ordered(bundle.columns):
        role, basis = _role(meta)
        tier, tier_basis = tier_of(meta, classes)
        pii = meta.get("pii_class")
        # What a person typed about the column on the review screen (D39, D60), beside
        # its name. Escaped like every text of the bundle. Nothing when there is none.
        described = meta.get("description")
        note = (
            f'<br><span class="muted">{esc(described)}</span>'
            if isinstance(described, str) and described
            else ""
        )
        rows.append(
            (
                count(meta.get("position")),
                f'<span class="mono">{esc(name)}</span>{note}',
                words(meta.get("type") or "not inferred"),
                f'{esc(role) if role else "none"}<br><span class="muted">{esc(basis)}</span>',
                f'<span class="pii">{words(pii)}</span>' if pii else "none",
                f'{esc(classes.label(tier))}<br><span class="muted">{esc(tier_basis)}</span>',
                "",
                "",
            )
        )
    tiers = "".join(f"<li><b>{esc(t.label)}</b>: {esc(t.meaning)}</li>" for t in classes.tiers)
    return (
        '<section class="major">'
        + heading("classification")
        + "<p>A sensitivity tier for every column, from its PII class and its role, by the "
        "rules of <code>regulatory/classification.yaml</code>. Business criticality and "
        "customer criticality are left blank for the data owner to fill (RBI draft para "
        "53).</p>"
        + f"<ul>{tiers}</ul>"
        + table(
            (
                "#",
                "Column",
                "Inferred type",
                "Role and basis",
                "PII class",
                "Sensitivity tier",
                "Business criticality",
                "Customer criticality",
            ),
            rows,
            numeric={0},
        )
        + "</section>"
    )


def _metadata(bundle: Bundle, run: RunFacts) -> str:
    inputs = bundle.run_inputs

    def given(key: str) -> str:
        value = inputs.get(key)
        # A blank or whitespace-only value prints "not given", never an empty cell (D53).
        blank = value is None or (isinstance(value, str) and not value.strip())
        return '<span class="muted">not given</span>' if blank else esc(value)

    outcome = [name for name, meta in _ordered(bundle.columns) if meta.get("outcome")]
    try:
        as_of = esc(date_words(date.fromisoformat(str(inputs.get("as_of_date")))))
    except ValueError:
        as_of = given("as_of_date")
    upload = run.upload
    use_cases = inputs.get("use_cases") or []
    return (
        '<section class="major">'
        + heading("metadata")
        + "<p>What the person who ran the check said about the data at upload (RBI draft "
        "para 48), and what the engine read from the file.</p>"
        + facts(
            [
                ("Dataset name", given("dataset_name")),
                ("Source system", given("source_system")),
                ("Purpose", given("purpose")),
                ("Owner", given("owner")),
                ("Retention", given("retention")),
                ("As-of date", as_of),
                (
                    "Use cases chosen",
                    ", ".join(words(case) for case in use_cases)
                    or '<span class="muted">none chosen, all scored</span>',
                ),
                (
                    "Outcome column",
                    f"{mono(outcome[0])}, meaning {words(inputs.get('outcome_meaning'))}"
                    if outcome
                    else '<span class="muted">not named</span>',
                ),
                (
                    "Synthetic data",
                    "yes, by the run inputs" if inputs.get("synthetic") else "not said",
                ),
                ("File format", words(upload.get("format"))),
                ("Encoding", words(upload.get("encoding") or "not text")),
                ("Data rows", count(upload.get("data_rows"))),
                ("Columns", count(upload.get("column_count"))),
            ]
        )
        + "</section>"
    )


def _finding_key(finding: Mapping[str, Any]) -> tuple[str, str | None, tuple[str, ...]]:
    return (finding["check_id"], finding.get("column"), tuple(finding.get("columns") or ()))


def _pooled(findings: list[Mapping[str, Any]], check_id: str) -> tuple[int, int] | None:
    counted = [
        f
        for f in findings
        if f["check_id"] == check_id
        and f["status"] == "ok"
        and isinstance(f.get("count"), int)
        and isinstance(f.get("denominator"), int)
        and f["denominator"] > 0
    ]
    if not counted:
        return None
    return sum(f["count"] for f in counted), sum(f["denominator"] for f in counted)


def _stage_cells(found: tuple[int, int] | None) -> list[str]:
    if found is None:
        return ['<span class="muted">not run</span>', "", ""]
    failing, examined = found
    return [indian(failing), indian(examined), share(round(1 - failing / examined, 6))]


def _checks(bundle: Bundle) -> str:
    before = list(bundle.before.get("findings") or [])
    after = list(bundle.after.get("findings") or [])
    entries: dict[str, Mapping[str, Any]] = {}
    for finding in after or before:
        entries.setdefault(finding["check_id"], finding)
    rows = []
    for check_id, finding in entries.items():
        rows.append(
            (
                f'<span class="mono">{esc(check_id)}</span>',
                esc(finding.get("name")),
                words(finding.get("dimension")),
                *_stage_cells(_pooled(before, check_id)),
                *_stage_cells(_pooled(after, check_id)),
            )
        )
    by_key_before = {_finding_key(f): f for f in before}
    failing_rows = []
    for finding in after:
        prior = by_key_before.get(_finding_key(finding))
        failed_after = finding["status"] == "ok" and finding.get("count")
        failed_before = prior is not None and prior["status"] == "ok" and prior.get("count")
        if not (failed_after or failed_before):
            continue
        column = finding.get("column") or ", ".join(finding.get("columns") or []) or "whole file"
        cells = []
        for stage in (prior, finding):
            if stage is None or stage["status"] != "ok" or stage.get("count") is None:
                cells += ['<span class="muted">not run</span>', "", ""]
            else:
                cells += [
                    count(stage.get("count")),
                    count(stage.get("denominator")),
                    share(stage.get("pass_share")),
                ]
        failing_rows.append(
            (
                f'<span class="mono">{esc(finding["check_id"])}</span>',
                f'<span class="mono">{esc(column)}</span>',
                words(finding.get("unit")),
                *cells,
            )
        )
    not_run = [
        (
            f'<span class="mono">{esc(f["check_id"])}</span>',
            esc(f.get("name")),
            f'<span class="mono">{esc(f.get("column") or "")}</span>',
            words(f["status"]),
            words(f.get("reason") or ""),
        )
        for f in after
        if f["status"] != "ok"
    ]
    summary = bundle.after.get("summary") or {}
    left_out = (bundle.after.get("total_rows_left_out") or {}).get("count", 0)
    stage = ("Failing", "Examined", "Pass share")
    head = ("Check", "Name", "Dimension", *stage, *stage)
    return (
        '<section class="major">'
        + heading("checks")
        + f"<p>Every check of the catalogue ({count(summary.get('checks_in_config'))} in "
        "config) was run twice: before the safe fixes (<code>findings_before.json</code>) and "
        "after them (<code>findings_after.json</code>), both before masking. After the "
        f"fixes, {count(summary.get('findings_not_evaluable'))} findings were not evaluable "
        f"and {count(summary.get('checks_not_run'))} checks did not run, each with its reason "
        "in the last table. A row pools the "
        "check's findings: failing units over units examined, and the pass share is one "
        "minus their ratio, to six places. The unit is the row, the cell, the column or the "
        "file, as the catalogue says. Rows the engine flagged as totals are left out of the "
        f"counts: {count(left_out)}.</p>"
        "<h3>Every check, before and after the safe fixes</h3>"
        '<p class="muted">The first three numbers are before the fixes, the last three '
        "after.</p>"
        + table(head, rows, numeric={3, 4, 5, 6, 7, 8})
        + "<h3>Findings with a failure, before and after</h3>"
        + table(
            ("Check", "Column", "Unit", *stage, *stage),
            failing_rows,
            numeric={3, 4, 5, 6, 7, 8},
        )
        + "<h3>Checks not run or not evaluable, after the fixes</h3>"
        + table(("Check", "Name", "Column", "Status", "Reason"), not_run)
        + "</section>"
    )


def _spans(stats: Mapping[str, Any]) -> int:
    return sum(v for k, v in stats.items() if k.startswith("spans_") and isinstance(v, int))


def _residual(meta: Mapping[str, Any]) -> str:
    stats = meta.get("mask_stats") or {}
    hits = stats.get("residual_pattern_cells")
    redacted = stats.get("cells_redacted")
    if meta.get("action_source") == "residual_scan":
        return "column redacted whole: hits at or above the share in config"
    if isinstance(redacted, int) and redacted:
        return f"{indian(redacted)} redacted one by one"
    if isinstance(hits, int) and hits:
        how = "kept with a reason" if meta.get("keep_reason") else "kept"
        return f"{indian(hits)} hit(s), {how}"
    return "0"


def _pii(bundle: Bundle) -> str:
    rows = []
    reasons = []
    for name, meta in _ordered(bundle.columns):
        stats = meta.get("mask_stats") or {}
        pii = meta.get("pii_class")
        basis = ", ".join(str(b).replace("_", " ") for b in meta.get("pii_basis") or [])
        source = meta.get("action_source")
        action = meta.get("masking_action")
        flags = ", ".join(str(f).replace("_", " ") for f in meta.get("pii_flags") or [])
        rows.append(
            (
                f'<span class="mono">{esc(name)}</span>',
                (f'<span class="pii">{words(pii)}</span>' if pii else "none")
                + (f'<br><span class="muted">{esc(basis)}</span>' if basis else ""),
                (words(action) if action else "none")
                + f'<br><span class="muted">{esc(ACTION_SOURCE.get(source, source or ""))}</span>'
                + (f'<br><span class="muted">{esc(flags)}</span>' if flags else ""),
                words(meta.get("masked_as") or "none"),
                count(stats.get("cells_changed", 0)),
                count(stats.get("cells_not_validated", 0)),
                indian(_spans(stats)),
                esc(_residual(meta)),
            )
        )
        if meta.get("keep_reason"):
            reasons.append((f'<span class="mono">{esc(name)}</span>', esc(meta["keep_reason"])))
    return (
        '<section class="major">'
        + heading("pii")
        + "<p>Per column: the PII class detection found and why, the masking action and who "
        "chose it (the default or a person in the review), what the mask step left, how many "
        "cells it changed, cells that did not validate and got an INVALID token, IDs found "
        "and replaced inside free text, and what the residual scan found after masking. "
        "No cell value and no token is printed. The keep reasons are printed as typed: "
        "they were checked for IDs, not for names.</p>"
        + table(
            (
                "Column",
                "Class and basis",
                "Action and who chose it",
                "Masked as",
                "Cells changed",
                "INVALID tokens",
                "Spans replaced",
                "Residual hits",
            ),
            rows,
            numeric={4, 5, 6},
            kind="pii-table",
        )
        + "<p>A residual count of 0 means the scanner found no pattern. It is not proof the "
        "export is clean.</p>"
        + "<h3>Keep reasons</h3>"
        + (
            table(("Column", "Reason, as typed and checked for IDs"), reasons)
            if reasons
            else '<p class="muted">No column was kept with a reason.</p>'
        )
        + "<h3>Detection and masking limits</h3>"
        "<p>The limits of masking are in section 2, word for word. They hold for every "
        "column above.</p>"
        "</section>"
    )


def _parameters(parameters: Mapping[str, Any]) -> str:
    parts = []
    for key in sorted(parameters):
        value = parameters[key]
        if isinstance(value, list):
            value = ", ".join(str(item) for item in value)
        elif value is None:
            value = "none"
        elif isinstance(value, bool):
            value = "yes" if value else "no"
        parts.append(f"{key}={value}")
    return esc("; ".join(parts))


def _lineage(bundle: Bundle, run: RunFacts) -> str:
    groups: dict[str, list[dict[str, Any]]] = {}
    for event in run.apply_events:
        if event["step"] in TRANSFORM_STEPS:
            groups.setdefault(event["step"], []).append(event)
    parts = [
        '<section class="major">',
        heading("lineage"),
        f"<p>The lineage log of this run holds {indian(int(run.anchor['seq']) + 1)} events "
        f"up to this pack: {indian(run.inspect_events)} from Inspect and "
        f"{indian(len(run.apply_events))} from Apply. Each event is hash-chained to the one "
        "before. Below, every event of Apply that changes cells, columns, masking choices "
        "or the raw file, grouped by step. Parameters are config values and counts, never a "
        "cell, except a keep reason, printed as typed: it was checked for IDs, not for "
        "names. Columns are named by their safe names.</p>",
        facts(
            [
                ("Hash up to the pack", f'<span class="hash">{esc(run.anchor["hash"])}</span>'),
                ("Events", indian(int(run.anchor["seq"]) + 1)),
                ("Last event", esc(ist(run.anchor["timestamp"]))),
            ]
        ),
        '<p class="note">To verify: <code>prepgate-engine verify-lineage '
        "&lt;bundle&gt;/lineage.jsonl</code> checks the chain and the manifest, and reports "
        "the pack anchor: the event count and hash above, which the chain must pass "
        "through. Events after it record the pack itself and the end of the run, so the "
        "log's own head is a later one.</p>",
    ]
    for step in TRANSFORM_STEPS:
        events = groups.get(step)
        if not events:
            continue
        parts.append(f"<h3>Step {esc(step)}</h3>")
        parts.append(
            table(
                ("Seq", "Column", "Operation", "Parameters", "Rows affected"),
                [
                    (
                        str(e["seq"]),
                        f'<span class="mono">{esc(e["column"] or "whole file")}</span>',
                        words(e["operation"]),
                        f'<span class="params">{_parameters(e["parameters"])}</span>',
                        indian(int(e["rows_affected"])),
                    )
                    for e in events
                ],
                numeric={0, 4},
            )
        )
    parts.append("<h3>Bundle files when this pack was drawn</h3>")
    parts.append(
        table(
            ("File", "Bytes", "SHA-256"),
            [
                (mono(name), indian(size), f'<span class="hash">{esc(digest)}</span>')
                for name, digest, size in bundle.files
            ],
            numeric={1},
        )
    )
    parts.append(
        '<p class="muted">The manifest, written after this pack, lists these files, the '
        "lineage log and this pack with their SHA-256.</p></section>"
    )
    return "".join(parts)


def _measure(value: object) -> str:
    return '<span class="muted">not measured</span>' if value is None else esc(value)


def _comparison(gate: Mapping[str, Any]) -> str:
    threshold = gate.get("threshold")
    if threshold is None:
        return '<span class="muted">none</span>'
    return f"{words(gate.get('comparison') or '')} {esc(threshold)}"


def _names(items: object) -> list[str]:
    """Column safe names from a list of names or of `{"column": name, ...}` entries."""
    names = []
    for entry in items if isinstance(items, list) else []:
        name = entry.get("column") if isinstance(entry, Mapping) else entry
        if name is not None:
            names.append(str(name))
    return names


def _card(item: Mapping[str, Any]) -> str:
    verdict = item["verdict"]
    kind = VERDICT_STATUS.get(verdict, "fail")
    score = item["score"]
    before, after = score["before"], score["after"]
    gates = [
        (
            esc(gate["name"]),
            status("pass", "Met") if gate["met"] else status("fail", "Not met"),
            _measure(gate.get("measured")),
            _comparison(gate),
            words(gate.get("reason") or ""),
            esc(", ".join(gate.get("check_ids") or []) or "none"),
            f'<span class="params">{esc(", ".join(gate.get("evidence") or []))}</span>'
            + (
                f'<br>Columns: <span class="params">{esc(", ".join(_names(gate.get("columns"))))}'
                "</span>"
                if _names(gate.get("columns"))
                else ""
            ),
        )
        for gate in item["gates"]
    ]
    lost = [
        (
            f'<span class="mono">{esc(entry["check_id"])}</span>',
            esc(entry["points"]),
            esc(entry["share_of_loss"]),
            words(entry.get("rbi_dimension")),
        )
        for entry in after.get("lost_points") or []
    ]
    dims = []
    for name in sorted(after.get("dimensions") or {}):
        b = (before.get("dimensions") or {}).get(name) or {}
        a = after["dimensions"][name]
        dims.append(
            (
                words(name).capitalize(),
                "not measured" if b.get("score") is None else f"{b['score']:.2f}",
                "not measured" if a.get("score") is None else f"{a['score']:.2f}",
                esc(", ".join(a.get("checks") or []) or "none"),
            )
        )
    warnings = [
        (
            esc(w.get("id")),
            words(w.get("kind")),
            f"{_measure(w.get('measured'))} against {esc(w.get('threshold'))}",
            esc(", ".join([*(w.get("check_ids") or []), *_names(w.get("columns"))])),
        )
        for w in item.get("warnings") or []
    ]
    rests = any((g.get("detail") or {}).get("rests_on") == "detection" for g in item["gates"])
    config = item["config"]
    parts = [
        '<div class="card">',
        f"<h3>{esc(item['title'])}: {esc(item['verdict_label'])}</h3>",
        f"<p>{status(kind, item['verdict_label'])}. Why: "
        f"{esc(', '.join(str(r).replace('_', ' ') for r in item.get('verdict_reasons') or []))}"
        + (
            f". First gate not met: {esc(item['first_failed_gate'])}"
            if item.get("first_failed_gate")
            else ""
        )
        + ".</p>",
        f"<p>Score before {before['score']:.2f}, after {after['score']:.2f}. Ready needs "
        f"every gate met, no warning and a score of {esc(score.get('ready_min_score'))} or "
        "more. Gates decide the verdict, the score comes second.</p>",
        "<h4>Gates</h4>",
        table(
            ("Gate", "Result", "Measured", "Threshold", "Reason", "Checks", "Evidence"),
            gates,
        ),
    ]
    if rests:
        parts.append(
            '<p class="muted">The gates on identifiers and protected attributes rest on '
            "detection: the masking limits of section 2 apply.</p>"
        )
    parts += [
        "<h4>Lost points after the fixes, largest first</h4>",
        table(("Check", "Points", "Share of loss", "Dimension"), lost, numeric={1, 2})
        if lost
        else '<p class="muted">No point was lost.</p>',
        "<h4>Dimensions of the RBI draft (para 15)</h4>",
        table(("Dimension", "Before", "After", "Checks"), dims, numeric={1, 2}),
        "<p>Cannot tell from this file: "
        + esc(", ".join(item.get("dimensions_cannot_tell") or []))
        + ".</p>",
        "<h4>Warnings</h4>",
        table(("Warning", "Kind", "Measured", "Checks or columns"), warnings)
        if warnings
        else '<p class="muted">No warning.</p>',
        "<h4>Cannot tell from this file</h4>",
        "<ul>"
        + "".join(f"<li>{esc(c['text'])}</li>" for c in item.get("cannot_tell") or [])
        + "</ul>",
    ]
    if item.get("export_mark") == "not_for_live_outreach":
        parts.append(
            f'<p class="note">{status("warn", "Not for live outreach")}: the masked export\'s '
            "contact fields are tokens. This use case was scored on contact fields before "
            "masking.</p>"
        )
    parts.append(
        f'<p class="muted">Config <code>{esc(config.get("file"))}</code> version '
        f'{esc(config.get("version"))}, SHA-256 <span class="hash">{esc(config.get("sha256"))}'
        "</span>.</p></div>"
    )
    return "".join(parts)


def _readiness(bundle: Bundle) -> str:
    results = bundle.scores.get("results") or []
    basis = (bundle.scores.get("use_cases") or {}).get("basis")
    return (
        '<section class="major">'
        + heading("readiness")
        + "<p>From <code>scores.json</code>. Verdict first: Ready, Ready with fixes or Not "
        "ready. A gate not met means Not ready, whatever the score.</p>"
        + (
            '<p class="muted">No use case was chosen at upload, so all three are scored.</p>'
            if basis == "none_chosen_all_scored"
            else ""
        )
        + "".join(_card(item) for item in results)
        + "</section>"
    )


def _verified(status: str, by: str, on: str | None) -> str:
    """Proposed or agreed, then who verified the row and when, or unverified."""
    checked = f"verified by {esc(by)}, {esc(on)}" if on else "unverified"
    return f"{esc(status.capitalize())}, {checked}"


def _evidence(keys: Iterable[str]) -> str:
    refs = [esc(section_ref(key)) for key in keys]
    return "<br>".join(refs) if refs else '<span class="muted">not mapped yet</span>'


def _mapping(bundle: Bundle, pack: PackConfig) -> str:
    all_checks = len({f["check_id"] for f in bundle.after.get("findings") or []})
    parts = ['<section class="major">', heading("mapping")]
    for instrument in pack.instruments:
        covered = [r for r in instrument.rows if r.coverage != "not_covered"]
        not_covered = [r for r in instrument.rows if r.coverage == "not_covered"]
        parts.append(f"<h3>{esc(instrument.title)}</h3>")
        parts.append(
            f"<p>{esc(instrument.issuer)}, {esc(instrument.status)}: issued "
            f"{esc(instrument.issued_on)}, comments closed {esc(instrument.comments_closed_on)}. "
            f"From <code>{esc(instrument.path)}</code> version {esc(instrument.version)}. Every "
            "row is a proposal until the owner agrees it, and is not checked against the "
            "source text until the owner dates it. Clause numbers are the draft's; no clause "
            "text is reproduced here.</p>"
        )

        def checks(row) -> str:
            if row.checks == (ALL_CHECKS,):
                return f"All {all_checks} checks"
            return esc(", ".join(row.checks)) or '<span class="muted">none</span>'

        parts.append(
            table(
                (
                    "Clause",
                    "Topic",
                    "Evidence in this pack",
                    "Checks",
                    "Coverage",
                    "Agreed and verified",
                ),
                [
                    (
                        esc(row.clause) or '<span class="muted">not stated</span>',
                        esc(row.topic),
                        _evidence(row.evidence),
                        checks(row),
                        words(row.coverage).capitalize(),
                        _verified(row.status, row.verified_by, row.verified_on),
                    )
                    for row in covered
                ],
            )
        )
        if not_covered:
            parts.append("<h4>Not covered</h4>")
            parts.append("<p>Topics of the draft that PrepGate does not touch.</p>")
            parts.append(
                table(
                    ("Clause", "Topic", "Coverage", "Agreed and verified"),
                    [
                        (
                            esc(row.clause) or '<span class="muted">not stated</span>',
                            esc(row.topic),
                            "Not covered",
                            _verified(row.status, row.verified_by, row.verified_on),
                        )
                        for row in not_covered
                    ],
                )
            )
    parts.append(f"<h3>{esc(pack.cross_references_title)}</h3>")
    parts.append(
        table(
            (
                "Instrument",
                "Reference",
                "Status",
                "Dated",
                "Related sections",
                "Agreed and verified",
            ),
            [
                (
                    esc(ref.instrument),
                    esc(ref.reference) or '<span class="muted">none</span>',
                    esc(ref.instrument_status) or '<span class="muted">not stated</span>',
                    esc(ref.dated) or '<span class="muted">not stated</span>',
                    _evidence(ref.evidence),
                    _verified(ref.status, ref.verified_by, ref.verified_on),
                )
                for ref in pack.cross_references
            ],
        )
    )
    parts.append("</section>")
    return "".join(parts)


def _deletion(run: RunFacts) -> str:
    upload = run.upload
    records = [e for e in run.apply_events if e["step"] == "raw_file"]
    deleted = next((e for e in records if e["operation"] == "raw_file_deleted"), None)
    rows = [
        ("Upload SHA-256", f'<span class="hash">{esc(upload.get("sha256"))}</span>'),
        ("Upload size", f"{count(upload.get('size_bytes'))} bytes"),
    ]
    if deleted is not None:
        params = deleted["parameters"]
        when = "at the end of Apply" if params.get("when") == "end_of_apply" else "after a failure"
        rows += [
            ("Raw file", status("pass", "Deleted") + f" {esc(when)}"),
            ("Deleted at", esc(ist(str(params.get("deleted_at"))))),
            (
                "Verification",
                "checked: the file is gone"
                if params.get("verified_absent") is True
                else "not checked",
            ),
            (
                "SHA-256 of the deleted file",
                f'<span class="hash">{esc(params.get("sha256"))}</span>',
            ),
            ("Size of the deleted file", f"{count(params.get('size_bytes'))} bytes"),
            ("Lineage event, seq", indian(int(deleted["seq"]))),
        ]
    elif records:
        reason = records[-1]["parameters"].get("reason")
        rows += [
            ("Raw file", esc(REASONS.get(reason, f"Not deleted: {reason}"))),
            ("Lineage event, seq", indian(int(records[-1]["seq"]))),
        ]
        if reason == "local_run":
            rows.append(
                (
                    "Why",
                    "A command-line run never deletes the local input file (spec decision "
                    "D22). The file stays where the person keeps it.",
                )
            )
    else:
        rows.append(("Raw file", "No record in lineage"))
    return (
        '<section class="major">'
        + heading("deletion")
        + "<p>What happened to the raw file this run read. Its contents are not kept: only "
        "its SHA-256, its size and, when it was deleted, the time.</p>" + facts(rows) + "</section>"
    )


def pack_html(bundle: Bundle, pack: PackConfig, css: str) -> tuple[str, RunFacts]:
    """The whole pack as one HTML document, and the run facts it was drawn from."""
    run = run_facts(bundle)
    anchor_time = datetime.fromisoformat(run.anchor["timestamp"]).isoformat(timespec="seconds")
    page_css = '@page { @bottom-center { content: "Run ' + run.run_id + '"; } }'
    body = "".join(
        [
            _cover(bundle, run, pack),
            _scope(bundle, pack),
            _classification(bundle, pack),
            _metadata(bundle, run),
            _checks(bundle),
            _pii(bundle),
            _lineage(bundle, run),
            _readiness(bundle),
            _mapping(bundle, pack),
            _deletion(run),
        ]
    )
    document = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{esc(TITLE)}</title>"
        f'<meta name="dcterms.created" content="{esc(anchor_time)}">'
        f'<meta name="dcterms.modified" content="{esc(anchor_time)}">'
        f"<style>{css}\n{page_css}</style></head><body>{body}</body></html>"
    )
    return document, run
