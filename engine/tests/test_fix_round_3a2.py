# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-2, fix round 1. Each case a reviewer reproduced is pinned here with an inline
fixture: the values named must be absent from `masked.csv`, `masked.xlsx` and
`dataset.parquet`. Made-up values only.

Principle of the round: when the engine is unsure, the export hides.
"""

import json
import re
from pathlib import Path

import polars as pl
import pytest

from apply_helpers import Done, every_text, run_both, set_key, write_tape
from prepgate_engine.pii.validators import verhoeff_valid

REDACTED = "[REDACTED]"
ROWS = 80


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    set_key(monkeypatch)


def mobiles(first: str = "6789") -> list[str]:
    return [f"{first[n % len(first)]}{700000000 + 104729 * n:09d}" for n in range(ROWS)]


def aadhaars() -> list[str]:
    found: list[str] = []
    number = 400000000000
    while len(found) < ROWS:
        number += 7919
        if verhoeff_valid(str(number)):
            found.append(str(number))
    return found


def tape(columns: dict[str, list[str]]) -> str:
    names = list(columns)
    lines = [",".join(names)]
    for row in range(ROWS):
        lines.append(
            ",".join('"' + columns[name][row % len(columns[name])] + '"' for name in names)
        )
    return "\n".join(lines) + "\n"


BASE = {
    "loan_id": [f"L-{n:04d}" for n in range(ROWS)],
    "tenure": [str(12 + n % 7) for n in range(ROWS)],
}


def outputs(done: Done, tmp_path: Path) -> str:
    """The masked export, the dataset and the same frame written as a workbook."""
    from prepgate_engine.apply.export import escaped_frame, xlsx_bytes

    text = every_text(done)
    workbook = tmp_path / "again.xlsx"
    workbook.write_bytes(xlsx_bytes(escaped_frame(done.dataset())[0]))
    import zipfile

    with zipfile.ZipFile(workbook) as archive:
        text += "".join(archive.read(member).decode("utf-8") for member in archive.namelist())
    return text


def assert_absent(done: Done, tmp_path: Path, values: list[str]) -> None:
    assert done.code == 0, done.stderr.splitlines()[-1]
    written = outputs(done, tmp_path)
    left = [index for index, value in enumerate(values) if value in written]
    assert not left, f"{len(left)} of {len(values)} values were written out"


# --- B1: no column is exempt from the residual scan ---


@pytest.mark.parametrize(
    ("header", "values"),
    [
        ("contact_person_phone", mobiles()),
        ("customer_name_mobile", mobiles()),
        ("col_7", mobiles("89")),
        ("uid_verified_no", aadhaars()),
        ("aadhaar_status_ref", aadhaars()),
    ],
)
def test_a_column_detection_ruled_a_lookalike_does_not_export_real_ids(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], header: str, values: list[str]
) -> None:
    done = run_both(write_tape(tmp_path / "in", tape({**BASE, header: values})), tmp_path, capfd)
    assert_absent(done, tmp_path, values)
    name = done.masked().columns[2]
    meta = done.columns[name]
    if meta["masking_action"] == "keep":
        raise AssertionError("every cell hit, so the column must be masked whole")
    assert set(done.masked().get_column(name).to_list()) <= {REDACTED} or all(
        re.fullmatch(r"[A-Z]{3}_(?:INVALID_)?[a-z2-7]{12}", cell)
        for cell in done.masked().get_column(name).to_list()
    )


def test_cells_the_residual_scan_hits_are_redacted_one_by_one(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """D33. A few stray IDs in a column that is not masked: those cells go, the rest stay.
    At or above the configured share (20%) the whole column goes and is flagged."""
    few = [str(1250000 + 1000 * (n % 13)) for n in range(ROWS)]
    strays = {5: "9000000033", 41: "9000000044", 77: "9000000055"}
    for row, value in strays.items():
        few[row] = value
    many = [str(1250000 + 1000 * (n % 13)) for n in range(ROWS)]
    for row in range(0, ROWS, 4):  # 25% of the cells
        many[row] = f"9{800000000 + row:09d}"
    source = write_tape(
        tmp_path / "in", tape({**BASE, "sanctioned_amount": few, "disbursed_amount": many})
    )
    done = run_both(source, tmp_path, capfd)
    assert_absent(done, tmp_path, [*strays.values(), *many[::4]])
    masked = done.masked()
    shown = masked.get_column("sanctioned_amount").to_list()
    assert [i for i, cell in enumerate(shown) if cell == REDACTED] == [5, 41, 77]
    assert shown[0] == "1250000" and shown[6] == few[6]
    meta = done.columns["sanctioned_amount"]
    assert (meta["masking_action"], meta["action_source"]) == ("keep", "not_pii")
    assert meta["mask_stats"]["residual_pattern_cells"] == 3
    assert meta["mask_stats"]["cells_redacted"] == 3
    assert meta["masked_as"] == "cells_redacted"
    whole = done.columns["disbursed_amount"]
    assert (whole["masking_action"], whole["action_source"]) == ("redact", "residual_scan")
    assert whole["needs_review"] is True and whole["masked_as"] == "redacted"
    assert set(masked.get_column("disbursed_amount").to_list()) == {REDACTED}
    events = {e["column"]: e for e in done.apply_events if e["step"] == "mask"}
    assert events["sanctioned_amount"]["operation"] == "mask_cells_redacted"
    assert events["sanctioned_amount"]["rows_affected"] == 3
    scan = events[None]["parameters"]
    assert (scan["cells_redacted_one_by_one"], scan["columns_forced_to_redact"]) == (3, 1)
    assert scan["redact_column_share"] == 0.2


# --- S2: unsure means hidden ---


def test_text_the_engine_cannot_classify_is_redacted_by_default(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    details = [
        f"Zed{chr(65 + n % 26)}{chr(97 + n // 26)} Quill, {n + 3} Canary Lane, Zednagar"
        for n in range(ROWS)
    ]
    named = [f"Zeb{chr(97 + n % 26)}{chr(97 + n // 26)} Quix {n % 10}" for n in range(ROWS)]
    source = write_tape(
        tmp_path / "in",
        tape(
            {**BASE, "guarantor_details": details, "customer_name": named, "product": ["PL", "HL"]}
        ),
    )
    done = run_both(source, tmp_path / "a", capfd)
    assert_absent(done, tmp_path, [*details, *named])
    for name in ("guarantor_details", "customer_name"):
        meta = done.columns[name]
        # The reproduced case: no class. customer_name has a PII header hint and needs
        # review; both are text the engine could not classify.
        assert meta["pii_class"] is None and "unclassified_text" in meta["pii_basis"], name
        assert (meta["masking_action"], meta["action_source"]) == (
            "redact",
            "default_unsure",
        ), name
        assert meta["masked_as"] == "redacted", name
    assert done.columns["customer_name"]["needs_review"] is True
    assert done.masked().get_column("product").to_list()[:2] == ["PL", "HL"], "a category keeps"

    # A person can keep it. Then a reason is needed, as for a PII column.
    def keep(columns: dict[str, dict]) -> None:
        columns["guarantor_details"]["masking_action"] = "keep"

    refused = run_both(source, tmp_path / "b", capfd, edit=keep)
    assert refused.code == 1 and "[KEEP_NEEDS_REASON]" in refused.stderr.splitlines()[-1]


def test_a_mixed_column_is_redacted_by_default(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    notes = [f"ref {n}" if n % 3 else f"call {9000000100 + n} soon" for n in range(ROWS)]
    done = run_both(write_tape(tmp_path / "in", tape({**BASE, "col_9": notes})), tmp_path, capfd)
    assert_absent(done, tmp_path, [str(9000000100 + n) for n in range(0, ROWS, 3)])
    name = done.masked().columns[2]
    meta = done.columns[name]
    assert meta["pii_class"] == "mixed"
    assert (meta["masking_action"], meta["action_source"]) == ("redact", "default_unsure")


# --- S1: the blind spots the scanner and the residual scan shared ---


FULL_WIDTH = "".join(chr(0xFF10 + int(d)) for d in "9000000201")
DEVANAGARI = "".join(chr(0x0966 + int(d)) for d in "9000000202")
BLIND = {
    "full_width_digits": (f"call {FULL_WIDTH} today", "9000000201", FULL_WIDTH),
    "devanagari_digits": (f"call {DEVANAGARI} today", "9000000202", DEVANAGARI),
    "glued_to_tamil": (chr(0x0BB5) + chr(0x0BA3) + "9000000203" + chr(0x0B95), "9000000203", None),
    "zero_width_inside": ("call 90000" + chr(0x200B) + "00204 today", "9000000204", None),
    "dotted_aadhaar": ("uid 9999.1111.0005 given", "9999.1111.0005", None),
    "glued_to_letters": ("tel9000000206", "9000000206", None),
}


@pytest.mark.parametrize("case", list(BLIND))
def test_an_id_in_a_spelling_the_patterns_do_not_read_is_not_exported(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], case: str
) -> None:
    cell, plain, as_written = BLIND[case]
    notes = [f"note {n} about the visit" for n in range(ROWS)]
    for row in (3, 30, 61):
        notes[row] = cell
    columns = {**BASE, "collector_remarks": notes, "col_9": notes}
    done = run_both(write_tape(tmp_path / "in", tape(columns)), tmp_path, capfd)
    assert done.code == 0, done.stderr.splitlines()[-1]
    written = outputs(done, tmp_path)
    written_plain = re.sub(r"[​.]", "", written)
    assert plain.replace(".", "") not in written_plain
    assert plain not in written and (as_written is None or as_written not in written)
    remarks = done.masked().get_column("collector_remarks").to_list()
    assert remarks[0] == "note 0 about the visit", "a clean remark stays"


@pytest.mark.parametrize(
    "reason",
    [
        "pan ZZZ PZ9999Z is the firm's",
        f"call {FULL_WIDTH}",
        "uid 9999.1111.0005 was checked",
        "ph 90000" + chr(0x200B) + "00204",
    ],
    ids=["pan_with_a_space", "full_width_digits", "dotted_aadhaar", "zero_width_inside"],
)
def test_a_keep_reason_with_an_id_in_an_odd_spelling_is_refused(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], reason: str
) -> None:
    columns = {**BASE, "customer_name": [f"Zed Quill{chr(65 + n % 26)}" for n in range(ROWS)]}

    def keep(reviewed: dict[str, dict]) -> None:
        reviewed["customer_name"].update(masking_action="keep", keep_reason=reason)

    done = run_both(write_tape(tmp_path / "in", tape(columns)), tmp_path, capfd, edit=keep)
    last = done.stderr.splitlines()[-1]
    assert done.code == 1 and ("[KEEP_REASON_HAS_PII]" in last or "[KEEP_REASON_INVALID]" in last)
    assert (
        json.loads((done.out / "columns.json").read_text())["customer_name"]["masking_action"]
        is None
    )


def test_frame_dtype_stays_text(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    done = run_both(write_tape(tmp_path / "in", tape(BASE)), tmp_path, capfd)
    assert done.dataset().dtypes == [pl.String, pl.String]


# --- S5: small correctness items ---


def pans(count: int = ROWS) -> list[str]:
    return [f"ZZZP{chr(65 + n % 26)}{1000 + n:04d}Z" for n in range(count)]


def test_trim_takes_a_zero_width_space_and_a_bom_off_the_ends_of_a_cell(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """One PAN with a zero-width space in front was an INVALID token, a second token for
    the same PAN. Trim takes it off, and a BOM at the end, and counts the cells."""
    values = pans()
    values[5] = chr(0x200B) + values[4]
    values[9] = values[8] + chr(0xFEFF)
    values[12] = " " + chr(0x200B) + values[11] + chr(0xFEFF) + " "
    done = run_both(write_tape(tmp_path / "in", tape({**BASE, "pan": values})), tmp_path, capfd)
    assert done.code == 0, done.stderr.splitlines()[-1]
    shown = done.masked().get_column("pan").to_list()
    assert (shown[5], shown[9], shown[12]) == (shown[4], shown[8], shown[11])
    assert not any("INVALID" in cell for cell in shown)
    trim = next(
        e for e in done.apply_events if e["operation"] == "std_trim" and e["column"] == "pan"
    )
    assert trim["rows_affected"] == 3
    assert trim["parameters"]["cells_with_invisible_ends"] == 3


def grouped(number: int) -> str:
    """Lakh grouping, as an Indian spreadsheet writes it: 23,45,67,890."""
    text = str(number)
    head, parts = text[:-3], [text[-3:]]
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return ",".join(([head] if head else []) + parts)


def test_the_number_fix_does_not_touch_a_column_inferred_as_an_id(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """The `inferred == "id"` guard. A mutant that removed it survived the first round.
    Nine-digit runs, all one length, are an id. A person confirmed an amount role on the
    column all the same, so only the guard keeps the commas of the three grouped cells."""
    values = [str(234567891 + 7919 * n) for n in range(ROWS)]
    for row in (4, 40, 71):
        values[row] = grouped(int(values[row]))
    source = write_tape(tmp_path / "in", tape({**BASE, "disbursed_amount": values}))

    def confirm(columns: dict[str, dict]) -> None:
        assert columns["disbursed_amount"]["type"] == "id"
        columns["disbursed_amount"]["role"] = "disbursed_amount"
        # Fix round 2 (R4): digits shaped like bank accounts and flagged for review are
        # redacted by default. This test is about the number fix, so a person keeps them.
        columns["disbursed_amount"].update(masking_action="keep", keep_reason="Checked")

    done = run_both(source, tmp_path, capfd, edit=confirm)
    assert done.code == 0, done.stderr.splitlines()[-1]
    shown = done.masked().get_column("disbursed_amount").to_list()
    assert [shown[row] for row in (4, 40, 71)] == [values[row] for row in (4, 40, 71)]
    assert not [e for e in done.apply_events if e["operation"] == "std_number" and e["column"]]


def test_the_number_fix_skips_near_unique_long_digit_runs_typed_as_amounts(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Ten-digit runs written with lakh commas read as amounts, and the header says
    amount. Every one is different: that is an account number a spreadsheet grouped, not
    a sum. Taking the commas out would be repairing an ID. Skipped, and lineage says so."""
    values = [grouped(2345678901 + 7919 * n) for n in range(ROWS)]
    amounts = [grouped(1250000 + 1000 * (n % 13)) for n in range(ROWS)]
    source = write_tape(
        tmp_path / "in", tape({**BASE, "sanctioned_amount": values, "emi_amount": amounts})
    )
    done = run_both(source, tmp_path, capfd)
    assert done.code == 0, done.stderr.splitlines()[-1]
    assert done.columns["sanctioned_amount"]["type"] == "amount"
    assert done.masked().get_column("sanctioned_amount").to_list() == values
    assert done.masked().get_column("emi_amount").to_list()[0] == "1250000", "an amount is fixed"
    skipped = next(
        e
        for e in done.apply_events
        if e["operation"] == "std_number_skipped" and e["column"] == "sanctioned_amount"
    )
    assert skipped["rows_affected"] == 0
    assert skipped["parameters"]["reason"] == "near_unique_long_digit_runs"
    assert skipped["parameters"]["cells_with_long_digit_runs"] == ROWS


def test_a_currency_mark_sets_the_unit_only_above_the_configured_share(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Two marked cells in eighty do not make a column rupees. Under the share the unit
    stays empty and lineage counts the marked cells. Over it, the unit is set."""
    few = [str(1250000 + 1000 * (n % 13)) for n in range(ROWS)]
    few[3], few[50] = "Rs. " + few[3], "₹" + few[50]
    most = ["Rs." + str(450000 + 500 * (n % 11)) for n in range(ROWS)]
    most[7] = most[7].removeprefix("Rs.")
    source = write_tape(
        tmp_path / "in", tape({**BASE, "sanctioned_amount": few, "emi_amount": most})
    )
    done = run_both(source, tmp_path, capfd)
    assert done.code == 0, done.stderr.splitlines()[-1]
    assert done.masked().get_column("sanctioned_amount").to_list()[3] == few[3].removeprefix("Rs. ")
    assert done.columns["sanctioned_amount"]["unit"] is None
    assert done.columns["emi_amount"]["unit"] == "INR"
    events = {
        e["column"]: e["parameters"] for e in done.apply_events if e["operation"] == "std_number"
    }
    assert events["sanctioned_amount"]["cells_with_currency_mark"] == 2
    assert events["sanctioned_amount"]["unit"] is None
    assert events["sanctioned_amount"]["unit_min_share"] == 0.5
    assert events["emi_amount"]["cells_with_currency_mark"] == ROWS - 1
    assert events["emi_amount"]["unit"] == "INR"


def test_export_written_is_in_lineage_only_after_the_files_are_written(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed write leaves no `export_written` event. A good run has one, and it comes
    after every file of the export step is in place."""
    from prepgate_engine.storage import LocalFolderStorage

    source = write_tape(tmp_path / "in", tape(BASE))
    real = LocalFolderStorage.write_bytes
    seen: dict[str, bool] = {}

    def watched(self: LocalFolderStorage, key: str, data: bytes, **kw: bool) -> None:
        lineage = self.root / "lineage.jsonl"
        seen[key] = lineage.exists() and '"export_written"' in lineage.read_text()
        if key == "masked.csv" and self.root.name == "out" and "fail" in str(self.root):
            raise OSError("disk full")
        real(self, key, data, **kw)

    monkeypatch.setattr(LocalFolderStorage, "write_bytes", watched)
    failed = run_both(source, tmp_path / "fail", capfd)
    assert failed.code == 1
    assert not [e for e in failed.events if e["operation"] == "export_written"]

    seen.clear()
    done = run_both(source, tmp_path / "good", capfd)
    assert done.code == 0, done.stderr.splitlines()[-1]
    assert seen["dataset.parquet"] is False and seen["masked.csv"] is False
    assert seen["columns.json"] is False, "columns.json is written before the event"
    written = [e for e in done.apply_events if e["operation"] == "export_written"]
    assert len(written) == 1


# --- S4: the workbook writer ---


WORKBOOK_HEADERS = ["loan_id", "aadhaar_no", "sanctioned_amount", "disbursal_date", "tenure"]


def workbook_tape(folder: Path, sheet: str = "loans_oct") -> Path:
    """A small upload: Aadhaar numbers, amounts and tenures stored as numbers, dates
    stored as dates. Made-up values."""
    import datetime

    import xlsxwriter

    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "tape.xlsx"
    book = xlsxwriter.Workbook(str(path))
    sheet_ = book.add_worksheet(sheet)
    dated = book.add_format({"num_format": "dd/mm/yyyy"})
    for place, header in enumerate(WORKBOOK_HEADERS):
        sheet_.write_string(0, place, header)
    for row, aadhaar in enumerate(aadhaars(), start=1):
        sheet_.write_string(row, 0, f"L-{row:04d}")
        sheet_.write_number(row, 1, int(aadhaar))
        sheet_.write_number(row, 2, 1250000 + 1000 * (row % 13))
        sheet_.write_datetime(
            row, 3, datetime.date(2026, 1, 1) + datetime.timedelta(days=row), dated
        )
        sheet_.write_number(row, 4, 12 + row % 7)
    book.close()
    return path


def parts(done: Done) -> dict[str, str]:
    import zipfile

    with zipfile.ZipFile(done.out / "masked.xlsx") as archive:
        return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


def test_a_workbook_export_counts_cells_written_as_text_and_keeps_a_safe_sheet_name(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    done = run_both(workbook_tape(tmp_path / "in"), tmp_path / "a", capfd)
    assert done.code == 0, done.stderr.splitlines()[-1]
    # S5: why the Aadhaar cells are plain tokens, not INVALID ones.
    aadhaar = done.columns["aadhaar_no"]
    assert aadhaar["masking_action"] == "token"
    assert aadhaar["mask_stats"]["cells_stored_as_number"] == ROWS
    assert done.columns["loan_id"]["mask_stats"]["cells_stored_as_number"] == 0
    # S4: one event per run, with the stored types the export turned into text.
    events = [e for e in done.apply_events if e["operation"] == "export_cells_written_as_text"]
    assert len(events) == 1
    assert events[0]["parameters"]["number_cells"] == 3 * ROWS
    assert events[0]["parameters"]["date_cells"] == ROWS
    assert events[0]["parameters"]["boolean_cells"] == 0
    assert events[0]["rows_affected"] == ROWS
    workbook = parts(done)["xl/workbook.xml"]
    assert 'name="loans_oct"' in workbook
    written = next(e for e in done.apply_events if e["operation"] == "export_written")
    assert written["parameters"]["sheet_name_kept"] is True

    # A sheet name that fails the header cell rule is not carried over.
    unsafe = run_both(workbook_tape(tmp_path / "in2", sheet="ZZZPA1000Z"), tmp_path / "b", capfd)
    assert unsafe.code == 0, unsafe.stderr.splitlines()[-1]
    assert 'name="Sheet1"' in parts(unsafe)["xl/workbook.xml"]
    assert "ZZZPA1000Z" not in every_text(unsafe)


def test_a_csv_upload_has_no_cell_stored_as_a_number(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    done = run_both(write_tape(tmp_path / "in", tape(BASE)), tmp_path, capfd)
    assert done.code == 0, done.stderr.splitlines()[-1]
    assert {meta["mask_stats"]["cells_stored_as_number"] for meta in done.columns.values()} == {0}
    assert not [e for e in done.apply_events if e["operation"] == "export_cells_written_as_text"]


def test_the_same_workbook_gives_the_same_masked_xlsx_bytes(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Determinism (criterion J) for a workbook. Fixed document properties: a fixed
    created date, no application name, no author."""
    source = workbook_tape(tmp_path / "in")
    first = run_both(source, tmp_path / "a", capfd)
    second = run_both(source, tmp_path / "b", capfd)
    assert first.code == second.code == 0
    found = parts(first)
    core, app = found["docProps/core.xml"], found["docProps/app.xml"]
    assert "2000-01-01T00:00:00Z" in core
    assert "<dc:creator></dc:creator>" in core or "<dc:creator" not in core
    assert "<Application>" not in app and "Excel" not in app
    # Constant memory mode writes each cell's text inline, row by row.
    assert "<is><t>" in found["xl/worksheets/sheet1.xml"]
    assert (first.out / "masked.xlsx").read_bytes() == (second.out / "masked.xlsx").read_bytes()


# --- S5: what columns.json says per column after Apply ---


def test_columns_json_says_what_each_column_was_masked_as_and_the_date_format(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    import datetime

    days = [
        (datetime.date(2026, 1, 1) + datetime.timedelta(days=n)).strftime("%d/%m/%Y")
        for n in range(ROWS)
    ]
    days[10], days[20] = "13/13/2026", "soon"
    columns = {**BASE, "disbursal_date": days, "pan": pans()}
    done = run_both(write_tape(tmp_path / "in", tape(columns)), tmp_path, capfd)
    assert done.code == 0, done.stderr.splitlines()[-1]
    meta = done.columns
    assert meta["pan"]["masked_as"] == "token"
    assert meta["loan_id"]["masked_as"] == "none"
    assert meta["disbursal_date"]["date_format"] == "YYYY-MM-DD"
    assert meta["disbursal_date"]["cells_unparsed"] == 2
    assert meta["tenure"]["date_format"] is None and meta["tenure"]["cells_unparsed"] is None
    assert meta["disbursal_date"]["type"] == "date", "type stays the inference before masking"
    event = next(
        e
        for e in done.apply_events
        if e["operation"] == "std_date" and e["column"] == "disbursal_date"
    )
    assert event["parameters"]["cells_unparsed"] == 2


def test_a_reviewed_file_from_an_inspect_of_another_file_is_refused(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """The reviewed file carries the fingerprint of the Inspect that wrote it: the
    upload's SHA-256 and the config. Not the run id: two Inspects of one upload with one
    config write the same bytes (criterion I), so a review of one fits the other. A file
    made from an Inspect of another upload is refused before anything is written."""
    from apply_helpers import apply, inspect

    source = write_tape(tmp_path / "in", tape({**BASE, "pan": pans()}))
    other = write_tape(tmp_path / "in2", tape({**BASE, "pan": pans(ROWS + 1)[1:]}))
    inspect(other, tmp_path / "a" / "out")
    inspect(source, tmp_path / "b" / "out")
    inspect(source, tmp_path / "c" / "out")
    theirs = json.loads((tmp_path / "a" / "out" / "columns.json").read_text())
    ours = json.loads((tmp_path / "b" / "out" / "columns.json").read_text())
    marks = {meta["inspect_fingerprint"] for meta in ours.values()}
    assert len(marks) == 1 and re.fullmatch(r"[0-9a-f]{64}", marks.pop())
    assert {meta["inspect_fingerprint"] for meta in theirs.values()} != {
        meta["inspect_fingerprint"] for meta in ours.values()
    }

    def from_another_file(columns: dict[str, dict]) -> None:
        columns.clear()
        columns.update(theirs)

    before = sorted(p.name for p in (tmp_path / "b" / "out").iterdir())
    done = apply(source, tmp_path / "b" / "out", capfd, edit=from_another_file)
    assert done.code == 1 and "[REVIEWED_FROM_OTHER_INSPECT]" in done.stderr.splitlines()[-1]
    assert sorted(p.name for p in (tmp_path / "b" / "out").iterdir()) == before

    def without_the_fingerprint(columns: dict[str, dict]) -> None:
        del columns["pan"]["inspect_fingerprint"]

    done = apply(source, tmp_path / "b" / "out", capfd, edit=without_the_fingerprint)
    assert done.code == 1 and "[REVIEWED_FROM_OTHER_INSPECT]" in done.stderr.splitlines()[-1]
    # A review made from the twin Inspect (same upload, same config) fits this one.
    twin = json.loads((tmp_path / "c" / "out" / "columns.json").read_text())

    def from_the_twin(columns: dict[str, dict]) -> None:
        columns.clear()
        columns.update(twin)

    done = apply(source, tmp_path / "b" / "out", capfd, edit=from_the_twin)
    assert done.code == 0, done.stderr.splitlines()[-1]


def test_apply_removes_stale_temporary_export_files_before_it_writes(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """A write cut short can leave `.masked.csv.<hex>.tmp` behind. It may hold cells.
    Apply removes such files of its own outputs and counts them. Others stay."""
    from apply_helpers import apply, inspect

    source = write_tape(tmp_path / "in", tape(BASE))
    out = tmp_path / "out"
    inspect(source, out)
    stale = [".masked.csv.0123456789abcdef.tmp", ".dataset.parquet.fedcba9876543210.tmp"]
    for name in stale:
        (out / name).write_text("left over")
    (out / "notes.tmp").write_text("not ours")
    done = apply(source, out, capfd)
    assert done.code == 0, done.stderr.splitlines()[-1]
    assert not [name for name in stale if (out / name).exists()]
    assert (out / "notes.tmp").exists()
    event = next(e for e in done.apply_events if e["operation"] == "export_stale_temp_removed")
    assert event["parameters"]["files"] == 2
