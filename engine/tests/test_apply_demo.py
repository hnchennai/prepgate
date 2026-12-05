# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-2: Apply on the generator's fixture sets, held to the generator's manifests.

Criteria A, E and M on the demo tape (slow), F on the demo workbook, and D, G and H on
the `ci` set and the demo tape. Only tests read a manifest. The engine never does.

How a planted value is searched for (criteria G and H):
- H, by position. For every cell of a column the manifest marks as PII, and for every
  gated span inside free text, the masked cell at the same row and column must not hold
  the original value, as written or with its separators taken out.
- G, everywhere. Every value of every pattern-class column (PAN, Aadhaar, mobile, email,
  bank account, IFSC), in its normalised forms, must be absent from every word the run
  wrote: the export, the dataset, `columns.json`, both findings files, lineage, the
  manifest, standard output and the log. A name or an address must not be a cell of the
  export outside the free-text columns.
What is excused, and why, is counted and printed by the test that excuses it.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import polars as pl
import pytest

from apply_helpers import (
    KEY_HEX,
    OTHER_KEY_HEX,
    Done,
    every_text,
    ingested,
    inspect,
    source_args,
)
from helpers import REPO_CONFIG, read_manifest

PATTERN_CLASSES = ("pan", "aadhaar", "mobile", "email", "bank_account", "ifsc")
DIGIT_CLASSES = ("aadhaar", "mobile", "bank_account")
NULL_MARKERS = ("", "na", "-", "null")
WORD = re.compile(r"[a-z0-9@._%+]+")
SPACED_DIGITS = re.compile(r"(?<=[0-9])[ \-.](?=[0-9])")
APPLY_BOUND_SECONDS = 30.0
APPLY_BOUND_BYTES = 2 * 1024**3


@pytest.fixture(scope="session", autouse=True)
def _keys() -> None:
    os.environ["PREPGATE_WORKSPACE_KEY_WS_APPLY"] = KEY_HEX
    os.environ["PREPGATE_WORKSPACE_KEY_WS_OTHER"] = OTHER_KEY_HEX


def run_apply(source: Path, out: Path, ws: str = "ws-apply") -> Done:
    """Inspect and Apply through the console script, output captured whole."""
    script = str(Path(sys.executable).parent / "prepgate-engine")
    base = ["run", "--input", str(source), "--out", str(out), "--config", str(REPO_CONFIG)]
    first = subprocess.run(
        [script, *base, "--phase", "inspect", "--workspace", ws, *source_args(source)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert first.returncode == 0, first.stderr[-400:]
    second = subprocess.run(
        [script, *base, "--phase", "apply", "--workspace", ws],
        capture_output=True,
        text=True,
        check=False,
    )
    return Done(out, second.returncode, first.stdout + second.stdout, first.stderr + second.stderr)


@pytest.fixture(scope="session")
def ci_applied(ci_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Done]:
    """Apply with every default on each file of the `ci` set. Once per session."""
    work = tmp_path_factory.mktemp("ci-applied")
    done = {
        source.name: run_apply(source, work / source.stem)
        for source in sorted(p for p in ci_dir.iterdir() if p.suffix in (".csv", ".xlsx"))
    }
    assert len(done) >= 16
    return done


@pytest.fixture(scope="session")
def demo_applied(demo_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Done]:
    work = tmp_path_factory.mktemp("demo-applied")
    return {
        name: run_apply(demo_dir / name, work / Path(name).stem)
        for name in ("nbfc_retail_100k.csv", "psb_mis_extract.xlsx")
    }


# --- the two searches ---


def frames(source: Path, done: Done, work: Path) -> tuple[pl.DataFrame, pl.DataFrame]:
    """The upload as ingest reads it, and the masked dataset. Same shape, by position."""
    raw, masked = ingested(source, work), done.dataset()
    assert raw.shape == masked.shape and raw.columns == masked.columns
    return raw, masked


def survivors_by_position(raw: pl.DataFrame, masked: pl.DataFrame, position: int) -> int:
    """Cells of one column whose original value is still inside the masked cell."""
    name = raw.columns[position - 1]
    both = pl.DataFrame(
        {"raw": raw.get_column(name), "masked": masked.get_column(name)}
    ).with_columns(
        pl.col("raw").str.strip_chars().str.to_lowercase().alias("value"),
        pl.col("masked").str.to_lowercase().fill_null("").alias("shown"),
    )
    both = both.filter(pl.col("value").is_not_null() & ~pl.col("value").is_in(NULL_MARKERS))
    plain = pl.col("value").str.replace_all(r"[ \-.()+]", "")
    hit = pl.col("shown").str.contains(pl.col("value"), literal=True) | (
        (plain.str.len_chars() >= 8) & pl.col("shown").str.contains(plain, literal=True)
    )
    return int(both.select(hit.sum()).item())


def words_of(text: str) -> set[str]:
    lowered = text.lower()
    return set(WORD.findall(lowered)) | set(WORD.findall(SPACED_DIGITS.sub("", lowered)))


def forms(class_id: str, cell: str) -> set[str]:
    """The spellings one raw cell could be written out in. Short ones pin nothing."""
    value = cell.strip().lower()
    found = {value}
    if class_id in DIGIT_CLASSES:
        digits = re.sub(r"[^0-9]", "", value)
        found.add(digits)
        if class_id == "mobile" and len(digits) > 10:
            found.add(digits[-10:])
    return {form for form in found if len(form) >= 8 and " " not in form}


def planted_values(raw: pl.DataFrame, manifest: dict) -> dict[str, set[str]]:
    values: dict[str, set[str]] = {}
    for column in manifest["columns"]:
        truth = column["truth"]
        if truth["kind"] != "pii" or truth["class"] not in PATTERN_CLASSES:
            continue
        cells = raw.get_column(raw.columns[column["position"] - 1]).drop_nulls().unique()
        for cell in cells.to_list():
            if cell.strip().lower() not in NULL_MARKERS:
                values.setdefault(truth["class"], set()).update(forms(truth["class"], cell))
    return values


def not_gated_rows(source: Path, manifest: dict) -> dict[tuple[int, int], list[tuple[int, int]]]:
    """(frame row, position) -> planted spans the engine is not expected to find."""
    start = manifest["file"]["data_start_row"]
    rows: dict[tuple[int, int], list[tuple[int, int]]] = {}
    spans = source.with_suffix(".spans.jsonl")
    if spans.exists():
        for line in spans.read_text(encoding="utf-8").splitlines():
            span = json.loads(line)
            if span.get("gated") is not True:
                rows.setdefault((span["row"] - start, span["col"]), []).append(
                    (span["start"], span["end"])
                )
    return rows


def check_no_planted_value_survives(source: Path, done: Done, work: Path) -> dict[str, int]:
    """Criteria G and H for one fixture. Returns what was checked and what was excused."""
    assert done.code == 0, done.stderr.splitlines()[-1]
    manifest = read_manifest(source)
    raw, masked = frames(source, done, work)
    start = manifest["file"]["data_start_row"]
    counted = {
        "pii_cells": 0,
        "gated_spans": 0,
        "values": 0,
        "excused_not_gated": 0,
        "excused_own_value": 0,
    }

    # H: by position, every planted PII cell.
    free_text: list[int] = []
    for column in manifest["columns"]:
        truth = column["truth"]
        if truth["kind"] == "free_text":
            free_text.append(column["position"])
        if truth["kind"] != "pii":
            continue
        counted["pii_cells"] += column["cells"]["non_null"]
        assert survivors_by_position(raw, masked, column["position"]) == 0, (
            f"class {truth['class']} column {column['position']}"
        )
    # H: by position, every gated span inside free text.
    spans = source.with_suffix(".spans.jsonl")
    if spans.exists():
        for line in spans.read_text(encoding="utf-8").splitlines():
            span = json.loads(line)
            if span.get("gated") is not True:
                continue
            name, row = raw.columns[span["col"] - 1], span["row"] - start
            piece = raw.get_column(name)[row][span["start"] : span["end"]].lower()
            shown = (masked.get_column(name)[row] or "").lower()
            assert piece not in shown, f"class {span['class']} column {span['col']} row {row}"
            assert re.sub(r"[ \-.()+]", "", piece) not in shown
            counted["gated_spans"] += 1

    # G: everywhere, every value of every pattern-class column.
    planted = planted_values(raw, manifest)
    written = words_of(every_text(done))
    found = {form for forms_ in planted.values() for form in forms_} & written
    counted["values"] = sum(len(forms_) for forms_ in planted.values())
    if found:
        # The same text is a cell of a column that is not PII, such as an amount of eight
        # digits that equals a too-short account number. It is that column's own value,
        # and nothing can tell the two apart. Counted and printed.
        own: set[str] = set()
        for column in manifest["columns"]:
            if column["truth"]["kind"] in ("pii", "free_text"):
                continue
            cells = raw.get_column(raw.columns[column["position"] - 1]).drop_nulls().unique()
            own |= found & {form for cell in cells.to_list() for form in words_of(cell)}
        counted["excused_own_value"] = len(own)
        found -= own
    if found:
        # A hit is excused only inside a free-text cell, inside a span the generator
        # planted as not gated: a bare account number in a remark cannot be told from
        # any other number, and a PAN typed with spaces has no pattern (stated limits).
        loose = not_gated_rows(source, manifest)
        excused: set[str] = set()
        for (row, position), places in loose.items():
            cell = masked.get_column(raw.columns[position - 1])[row] or ""
            for begin, end in places:
                near = cell[max(0, begin - 40) : end + 40]
                excused |= words_of(near) & found
        left = found - excused
        assert not left, f"{len(left)} planted value(s) written out, none shown here"
        counted["excused_not_gated"] = len(excused)
    # G: a name or an address is not a cell of the export outside free text.
    kept = {
        cell.strip().lower()
        for column in manifest["columns"]
        if column["truth"]["kind"] != "pii"
        for cell in raw.get_column(raw.columns[column["position"] - 1]).drop_nulls().unique()
    }
    shown = {
        cell.strip().lower()
        for position, name in enumerate(masked.columns, start=1)
        if position not in free_text
        for cell in masked.get_column(name).drop_nulls().unique().to_list()
    }
    for column in manifest["columns"]:
        truth = column["truth"]
        if truth["kind"] == "pii" and truth["class"] in ("name", "address"):
            cells = raw.get_column(raw.columns[column["position"] - 1]).drop_nulls().unique()
            own = {cell.strip().lower() for cell in cells.to_list()} - set(NULL_MARKERS)
            assert not (own - kept) & shown, f"class {truth['class']} column {column['position']}"
    return counted


# --- G and H on the `ci` set ---


def test_no_planted_value_survives_masking_on_the_ci_set(
    ci_dir: Path, ci_applied: dict[str, Done], tmp_path: Path
) -> None:
    totals = dict.fromkeys(
        ("pii_cells", "gated_spans", "values", "excused_not_gated", "excused_own_value"), 0
    )
    for name, done in ci_applied.items():
        counted = check_no_planted_value_survives(ci_dir / name, done, tmp_path / name)
        for key, count in counted.items():
            totals[key] += count
    print(f"MEASURED ci set, planted and checked: {totals}")
    assert totals["pii_cells"] > 100_000 and totals["gated_spans"] > 2_000
    assert totals["values"] > 100_000


def test_the_search_catches_one_unmasked_cell(
    ci_dir: Path, ci_applied: dict[str, Done], tmp_path: Path
) -> None:
    """The control of criteria G and H: one raw cell put back into the masked dataset."""
    source, done = ci_dir / "defects_2k.csv", ci_applied["defects_2k.csv"]
    manifest = read_manifest(source)
    raw, masked = frames(source, done, tmp_path / "a")
    column = next(c for c in manifest["columns"] if c["truth"].get("class") == "mobile")
    name = raw.columns[column["position"] - 1]
    row = next(
        i for i, cell in enumerate(raw.get_column(name).to_list()) if cell and len(cell) >= 10
    )
    assert survivors_by_position(raw, masked, column["position"]) == 0
    leaked = masked.with_columns(
        masked.get_column(name).scatter([row], raw.get_column(name).gather([row])).alias(name)
    )
    assert survivors_by_position(raw, leaked, column["position"]) == 1
    planted = planted_values(raw, manifest)["mobile"]
    assert planted & words_of(raw.get_column(name)[row]), "and the word search sees it too"
    assert not planted & words_of("\n".join(masked.get_column(name).drop_nulls().to_list()))


# --- D on the `ci` set: CSV in three dialects, and a workbook with a messy layout ---


@pytest.mark.parametrize(
    "name",
    [
        "defects_2k.csv",
        "clean_small_semicolon.csv",
        "clean_small_cp1252.csv",
        "clean_small_utf8_bom.csv",
        "messy_layout.xlsx",
    ],
)
def test_the_export_has_the_uploads_rows_columns_and_order_and_differs_only_where_lineage_says(
    ci_dir: Path, ci_applied: dict[str, Done], tmp_path: Path, name: str
) -> None:
    source, done = ci_dir / name, ci_applied[name]
    assert done.code == 0
    export = done.out / ("masked.xlsx" if name.endswith(".xlsx") else "masked.csv")
    assert export.exists()
    upload = ingested(source, tmp_path / "up")
    shown = ingested(export, tmp_path / "ex", like=source)
    assert shown.columns == upload.columns, "same columns, same order, safe names"
    assert shown.height == upload.height, "same data rows"
    events: dict[str, int] = {}
    for event in done.apply_events:
        named = event["step"] in ("standardise", "mask", "export") and event["column"]
        if named and event["rows_affected"]:
            events[event["column"]] = events.get(event["column"], 0) + event["rows_affected"]
    changed_columns = 0
    for column in upload.columns:
        before = upload.get_column(column).replace("", None)
        after = shown.get_column(column).replace("", None)
        differ = int(before.ne_missing(after).sum())
        if differ:
            changed_columns += 1
            # Every changed cell is covered: the events of the column account for at
            # least as many cells as differ. A cell fixed and then masked counts twice.
            assert events.get(column, 0) >= differ, f"column {upload.columns.index(column) + 1}"
    untouched = [column for column in upload.columns if column not in events]
    for column in untouched:
        before = upload.get_column(column).replace("", None)
        assert int(before.ne_missing(shown.get_column(column).replace("", None)).sum()) == 0
    assert changed_columns >= 5 and len(untouched) >= 1
    if name.endswith(".csv"):
        data = export.read_bytes()
        data.decode("utf-8")
        assert not data.startswith(b"\xef\xbb\xbf")
        delimiter = b";" if "semicolon" in name else b","
        assert data.split(b"\n")[0].count(delimiter) == upload.width - 1


# --- A: spec scenario 2 and AC 7 on the demo tape ---


@pytest.mark.slow
def test_one_pan_in_three_rows_and_two_spellings_gets_one_token(
    demo_dir: Path, demo_applied: dict[str, Done], tmp_path: Path
) -> None:
    source, done = demo_dir / "nbfc_retail_100k.csv", demo_applied["nbfc_retail_100k.csv"]
    assert done.code == 0, done.stderr.splitlines()[-1]
    manifest = read_manifest(source)
    scenario = next(s for s in manifest["scenarios"] if s["id"] == "spec-10-scenario-2")
    assert [cell["data_row"] for cell in scenario["cells"]] == [17, 9204, 30551]
    raw, masked = frames(source, done, tmp_path / "a")
    pan, customer = raw.columns[scenario["position"] - 1], raw.columns[1]
    rows = [cell["data_row"] - 1 for cell in scenario["cells"]]
    written = raw.get_column(pan).gather(rows).to_list()
    assert len(set(written)) == 2 and written[2] == written[0].lower() + " ", "two spellings"
    tokens = masked.get_column(pan).gather(rows).to_list()
    assert len(set(tokens)) == 1 and re.fullmatch(r"PAN_[a-z2-7]{12}", tokens[0])
    assert len(set(raw.get_column(customer).gather(rows).to_list())) == 1

    # Duplicates still count as one after masking. Counted two ways on the whole column:
    # distinct PANs once case and spaces are ignored, against distinct tokens.
    live = pl.DataFrame({"raw": raw.get_column(pan), "token": masked.get_column(pan)}).filter(
        pl.col("token").str.contains(r"^PAN_[a-z2-7]{12}$")
    )
    normalised = live.get_column("raw").str.strip_chars().str.to_uppercase()
    assert live.get_column("token").n_unique() == normalised.n_unique() > 90_000
    # Rows that shared a PAN before share a token after, and no others do.
    pairs = live.with_columns(normalised.alias("pan")).select("pan", "token").unique()
    assert pairs.height == normalised.n_unique()
    by_customer = pl.DataFrame(
        {"customer": masked.get_column(customer), "token": masked.get_column(pan)}
    ).filter(pl.col("customer") == masked.get_column(customer)[rows[0]])
    assert by_customer.height == 3 and by_customer.get_column("token").n_unique() == 1

    # Another workspace key: another token for the same PAN (AC 7).
    other = run_apply(source, tmp_path / "other", ws="ws-other")
    assert other.code == 0
    theirs = other.dataset().get_column(pan).gather(rows).to_list()
    assert len(set(theirs)) == 1 and theirs[0] != tokens[0]
    assert not set(other.dataset().get_column(pan).drop_nulls().head(5000).to_list()) & set(
        masked.get_column(pan).drop_nulls().to_list()
    )


# --- E: spec scenario 4 on the demo tape ---


@pytest.mark.slow
def test_the_312_mobile_numbers_in_remarks_are_tokens_in_place(
    demo_dir: Path, demo_applied: dict[str, Done], tmp_path: Path
) -> None:
    source, done = demo_dir / "nbfc_retail_100k.csv", demo_applied["nbfc_retail_100k.csv"]
    manifest = read_manifest(source)
    scenario = next(s for s in manifest["scenarios"] if s["id"] == "spec-10-scenario-4")
    assert scenario["cells_with_mobile"] == 312
    raw, masked = frames(source, done, tmp_path / "a")
    name = raw.columns[scenario["position"] - 1]
    before, after = raw.get_column(name), masked.get_column(name)
    start = manifest["file"]["data_start_row"]
    checked = 0
    for line in source.with_suffix(".spans.jsonl").read_text(encoding="utf-8").splitlines():
        span = json.loads(line)
        if span.get("class") != "mobile" or span.get("gated") is not True:
            continue
        row = span["row"] - start
        text = before[row]
        expected = (
            re.escape(text[: span["start"]].lstrip())
            + r"MOB_[a-z2-7]{12}"
            + re.escape(text[span["end"] :].rstrip())
        )
        assert re.fullmatch(expected, after[row]), f"row {row}"
        checked += 1
    assert checked == 312
    meta = done.columns[name]
    assert meta["pii_class"] == "free_text" and meta["pii_flags"] == ["may_hold_names"]
    assert meta["masking_action"] == "replace_found" and meta["mask_stats"]["spans_mobile"] == 312
    # Every other remark is as it was, but for white space at its ends.
    changed = pl.DataFrame({"a": before.str.strip_chars().replace("", None), "b": after}).filter(
        pl.col("a").ne_missing(pl.col("b"))
    )
    # Changed in slice 3a-2 fix round 2 (R3): the compact form reads a landline written
    # with an STD code that starts 07 or 08, such as 080-12345678, as a mobile with its
    # trunk zero. Those remarks are hidden whole, an odd-spelling hit (stated limit).
    # 14 on generator 0.1.1, 20 on 0.1.2 (D29 reseeded every tape; not a behaviour change).
    odd = meta["mask_stats"]["cells_redacted_odd_spelling"]
    assert changed.height == meta["mask_stats"]["cells_with_spans"] + odd and odd == 20
    whole = changed.filter(pl.col("b") == "[REDACTED]")
    assert whole.height == odd
    rest = changed.filter(pl.col("b") != "[REDACTED]")
    assert rest.select(pl.col("b").str.contains(r"[A-Z]{3}_[a-z2-7]{12}|\*{6}").all()).item()


# --- F: spec scenario 3, damaged IDs ---


def rows_of(source: Path, listed: dict) -> list[int]:
    """Source rows the manifest lists, inline or in the rows side file."""
    if listed["kind"] == "list":
        return list(listed["values"])
    side = source.with_name(listed["file"])
    for line in side.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        if entry["key"] == listed["key"]:
            return list(entry["rows"])
    raise AssertionError("the manifest names a key the side file does not have")


@pytest.mark.slow
def test_damaged_aadhaar_cells_of_the_demo_tape_get_invalid_tokens_and_none_is_repaired(
    demo_dir: Path, demo_applied: dict[str, Done], tmp_path: Path
) -> None:
    """In the CSV a damaged cell is text such as 4.12346E+11 or 412345678901.0."""
    source, done = demo_dir / "nbfc_retail_100k.csv", demo_applied["nbfc_retail_100k.csv"]
    manifest = read_manifest(source)
    column = next(c for c in manifest["columns"] if c["truth"].get("class") == "aadhaar")
    raw, masked = frames(source, done, tmp_path / "a")
    name, start = raw.columns[column["position"] - 1], manifest["file"]["data_start_row"]
    bad: list[int] = []
    for group in ("damaged_rows", "invalid_rows"):
        for listed in column[group].values():
            bad += [row - start for row in rows_of(source, listed)]
    assert len(bad) == len(set(bad)) == 810 and column["damaged"]["sci_notation"] == 420
    shown = masked.get_column(name)
    assert all(re.fullmatch(r"AAD_INVALID_[a-z2-7]{12}", cell) for cell in shown.gather(bad))
    invalid = shown.str.starts_with("AAD_INVALID_").fill_null(False)
    assert int(invalid.sum()) == 810 == done.columns[name]["mask_stats"]["cells_not_validated"]
    # Not repaired. A repaired cell would be a 12-digit number, or carry the token of
    # one: no INVALID token shares its 12 characters with a valid token of the column.
    valid_tails = set(shown.filter(~invalid).drop_nulls().str.slice(-12).to_list())
    assert not valid_tails & set(shown.filter(invalid).str.slice(-12).to_list())
    assert shown.drop_nulls().str.contains(r"^AAD_(?:INVALID_)?[a-z2-7]{12}$").all()


@pytest.mark.slow
def test_the_1800_aadhaar_cells_a_workbook_stored_as_numbers_are_masked(
    demo_dir: Path, demo_applied: dict[str, Done], tmp_path: Path
) -> None:
    """Spec scenario 3 in the workbook. The 1,800 cells are stored as numbers. A reader
    shows them as 4.12346E+11, but the file holds all twelve digits, and ingest reads the
    stored number digit for digit. So the cell validates and gets the token its text twin
    would get. The engine rebuilt nothing: the digits were in the file. A cell whose text
    really is damaged gets an INVALID token (the test above)."""
    source, done = demo_dir / "psb_mis_extract.xlsx", demo_applied["psb_mis_extract.xlsx"]
    assert done.code == 0, done.stderr.splitlines()[-1]
    assert (done.out / "masked.xlsx").exists() and not (done.out / "masked.csv").exists()
    manifest = read_manifest(source)
    scenario = next(s for s in manifest["scenarios"] if s["id"] == "spec-10-scenario-3")
    column = next(c for c in manifest["columns"] if c["position"] == scenario["position"])
    raw, masked = frames(source, done, tmp_path / "a")
    name, start = raw.columns[scenario["position"] - 1], manifest["file"]["data_start_row"]
    rows = [row - start for row in rows_of(source, column["damaged_rows"]["numeric_stored"])]
    assert len(rows) == scenario["cells_stored_as_number"] == 1800
    shown = masked.get_column(name).gather(rows).to_list()
    assert all(re.fullmatch(r"AAD_(?:INVALID_)?[a-z2-7]{12}", cell) for cell in shown)
    stored = raw.get_column(name).gather(rows)
    assert stored.str.contains(r"^[0-9]{12}$").all(), "the file holds the twelve digits"
    print(
        "MEASURED workbook, cells stored as numbers: 1800 masked, "
        f"{sum('INVALID' in cell for cell in shown)} with an INVALID token"
    )
    counted = check_no_planted_value_survives(source, done, tmp_path / "b")
    print(f"MEASURED demo workbook, planted and checked: {counted}")
    exported = done.masked()
    assert exported.shape == masked.shape
    assert (
        exported.get_column(exported.columns[scenario["position"] - 1]).gather(rows).to_list()
        == shown
    )


# --- G and H on the demo tape ---


@pytest.mark.slow
def test_no_planted_value_survives_masking_on_the_demo_tape(
    demo_dir: Path, demo_applied: dict[str, Done], tmp_path: Path
) -> None:
    source, done = demo_dir / "nbfc_retail_100k.csv", demo_applied["nbfc_retail_100k.csv"]
    counted = check_no_planted_value_survives(source, done, tmp_path)
    print(f"MEASURED demo tape, planted and checked: {counted}")
    assert counted["pii_cells"] > 800_000 and counted["gated_spans"] == 462
    assert json.loads(done.stdout.splitlines()[-1])["status"] == "ok"
    verify = subprocess.run(
        [
            str(Path(sys.executable).parent / "prepgate-engine"),
            "verify-lineage",
            str(done.out / "lineage.jsonl"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert verify.returncode == 0 and verify.stdout.startswith("OK ")


# --- M: the budget of decision 13 ---


@pytest.mark.slow
def test_apply_holds_the_budget_on_two_threads(demo_dir: Path, tmp_path: Path) -> None:
    """Under 30 seconds and under 2 GB for the 100,000-row tape on two threads. The
    bound on time is tripled on a CI runner, as for Inspect. Memory is not."""
    source, out = demo_dir / "nbfc_retail_100k.csv", tmp_path / "out"
    inspect(source, out)
    script = str(Path(sys.executable).parent / "prepgate-engine")
    arguments = [script, "run", "--input", str(source), "--out", str(out)]
    arguments += ["--config", str(REPO_CONFIG), "--phase", "apply", "--workspace", "ws-apply"]
    started = time.perf_counter()
    child = subprocess.Popen(
        arguments,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "POLARS_MAX_THREADS": "2"},
    )
    _, status, usage = os.wait4(child.pid, 0)
    seconds = time.perf_counter() - started
    child.returncode = os.waitstatus_to_exitcode(status)
    peak = usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    print(f"MEASURED Apply on two threads: {seconds:.2f} s, peak {peak / 1024**2:.0f} MB")
    assert child.returncode == 0
    assert seconds < APPLY_BOUND_SECONDS * (3.0 if os.environ.get("CI") else 1.0)
    assert peak < APPLY_BOUND_BYTES
