# SPDX-License-Identifier: Apache-2.0
"""Slice 3a-2: Apply. Standardise, mask, tokens, export. Synthetic and made-up data only.

Criteria of the slice, by letter: B (the key), C (keep needs a reason), F (damaged IDs),
I (fail closed), J (determinism), K (formula escaping), L (lineage), and the fast half
of D and G. The demo-tape halves are in `test_apply_demo.py`.
"""

import base64
import json
import re
from pathlib import Path

import polars as pl
import pytest

import prepgate_engine.apply.mask as mask_module
from apply_helpers import (
    APPLY_FILES,
    KEY_HEX,
    OTHER_KEY_HEX,
    TOKEN,
    Done,
    apply,
    every_text,
    ingested,
    inspect,
    run_both,
    set_key,
    write_tape,
)
from canary.sentinels import CANARY_FIXTURE, SENTINELS, find_sentinels
from helpers import config_with
from prepgate_engine import cli
from prepgate_engine.apply.export import ExportStep, escaped_frame
from prepgate_engine.apply.mask import MaskStep
from prepgate_engine.apply.shape import assert_same_shape
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.pii.actions import Masked, resolve_action
from prepgate_engine.steps import default_pipeline

REDACTED = "[REDACTED]"


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    set_key(monkeypatch)
    set_key(monkeypatch, OTHER_KEY_HEX, "ws-other")


def canary(tmp_path: Path) -> Path:
    return write_tape(tmp_path / "in", CANARY_FIXTURE.read_text(encoding="utf-8"), "canary.csv")


def snapshot(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def last_error(done: Done) -> str:
    return done.stderr.splitlines()[-1]


def redact_remarks(columns: dict[str, dict]) -> None:
    columns["collector_remarks"]["masking_action"] = "redact"


# --- the happy path on the canary tape ---


def test_apply_writes_the_bundle_and_masks_every_pii_column(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    done = run_both(canary(tmp_path), tmp_path, capfd)
    assert done.code == 0, last_error(done)
    assert sorted(p.name for p in done.out.iterdir()) == APPLY_FILES
    result = json.loads(done.stdout)
    assert result["export"] == "masked.csv" and result["dataset"] == "dataset.parquet"
    assert [
        e["parameters"]["steps"] for e in done.apply_events if e["operation"] == "phase_completed"
    ] == [
        [
            "ingest",
            "detect_pii",
            "review",
            "check_before",
            "standardise",
            "check_after",
            "mask",
            "export",
            "score",
            # Slice 5a: the raw input is kept or deleted once nothing reads it any more,
            # then the evidence pack is drawn from the bundle files.
            "raw_file",
            "pack",
        ]
    ]
    masked, columns = done.masked(), done.columns
    assert masked.equals(done.dataset()), "the dataset and the export hold the same cells"
    actions = {
        name: (meta["masking_action"], meta["action_source"]) for name, meta in columns.items()
    }
    assert actions == {
        "loan_id": ("keep", "not_pii"),
        "customer_name": ("token", "default"),
        "pan": ("token", "default"),
        "mobile": ("token", "default"),
        "email": ("token", "default"),
        "aadhaar": ("token", "default"),
        "loan_amount": ("keep", "not_pii"),
        "collector_remarks": ("replace_found", "default"),
        "aadhaar_no": ("token", "default"),
        "bank_account_no": ("token", "default"),
        "ifsc_code": ("partial", "default"),
        "residence_address": ("redact", "default"),
    }
    for name, prefix in [
        ("customer_name", "NAM"),
        ("pan", "PAN"),
        ("mobile", "MOB"),
        ("email", "EML"),
    ]:
        cells = masked.get_column(name).to_list()
        assert all(re.fullmatch(TOKEN, cell) and cell.startswith(prefix) for cell in cells), name
    assert set(masked.get_column("ifsc_code").to_list()) == {"ZZZZ0******"}
    assert set(masked.get_column("residence_address").to_list()) == {REDACTED}
    # One mobile in eight spellings: one token. The scientific form is not repaired.
    mobiles = masked.get_column("mobile").to_list()
    assert len(set(mobiles)) == 2 and sum("INVALID" in cell for cell in mobiles) == 1
    # Free text (D15): the number in the remark has the token of the mobile column, the
    # rest of the remark is as it was, and the column keeps its flag.
    remarks = masked.get_column("collector_remarks").to_list()
    assert remarks[0] == f"Call back on {mobiles[0]} after 6 pm"
    assert columns["collector_remarks"]["pii_flags"] == ["may_hold_names"]
    assert columns["collector_remarks"]["mask_stats"]["spans_mobile"] == 2
    assert cli.main(["verify-lineage", str(done.out / "lineage.jsonl")]) == 0
    not_deleted = [e for e in done.apply_events if e["operation"] == "raw_file_not_deleted"]
    # Slice 5a: the `raw_file` step records it, with the retention it ran under.
    assert not_deleted[0]["parameters"] == {"reason": "local_run", "retention": "keep"}, "D22"
    assert (tmp_path / "in" / "canary.csv").exists()


# --- F: damaged IDs are masked and never repaired (spec scenario 3, D17) ---


def test_damaged_cells_get_invalid_tokens_and_nothing_is_repaired(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    done = run_both(canary(tmp_path), tmp_path, capfd)
    masked = done.masked()
    aadhaar = masked.get_column("aadhaar_no").to_list()
    # Row 5 holds the valid number with `.0` after it, as a spreadsheet writes it.
    assert aadhaar[4].startswith("AAD_INVALID_") and len(aadhaar[4]) == len("AAD_INVALID_") + 12
    valid = {cell for i, cell in enumerate(aadhaar) if i != 4}
    assert len(valid) == 1 and re.fullmatch(r"AAD_[a-z2-7]{12}", valid.pop())
    # Not repaired: a repaired cell would carry the token of the number it was.
    assert aadhaar[4].split("_")[-1] != aadhaar[0].split("_")[-1]
    # A column the header calls Aadhaar where no cell passes the checksum: all INVALID.
    assert all(cell.startswith("AAD_INVALID_") for cell in masked.get_column("aadhaar").to_list())
    account = masked.get_column("bank_account_no").to_list()
    assert account[4].startswith("ACC_INVALID_"), "an account in scientific notation"
    stats = done.columns["aadhaar_no"]["mask_stats"]
    assert (stats["cells_valid"], stats["cells_not_validated"]) == (6, 1)
    assert (
        "9.99900009999E+11".lower() not in "\n".join(masked.get_column("aadhaar").to_list()).lower()
    )


# --- B: the key, and no way back (spec AC 8) ---


def test_key_absent_from_everything_written_and_nothing_maps_a_token_back(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    done = run_both(canary(tmp_path), tmp_path, capfd)
    assert done.code == 0
    key = bytes.fromhex(KEY_HEX)
    written = every_text(done)
    forms = {
        "raw": key.decode("latin-1"),
        "hex": KEY_HEX,
        "hex_upper": KEY_HEX.upper(),
        "base32": base64.b32encode(key).decode().rstrip("="),
        "base64": base64.b64encode(key).decode().rstrip("="),
        "base64_url": base64.urlsafe_b64encode(key).decode().rstrip("="),
    }
    assert "MOB_" in written and "mask_token" in written, "the search is not looking at nothing"
    for name, form in forms.items():
        assert form not in written and form.lower() not in written.lower(), name
    # No reverse map: the bundle holds the files of the list and no other, no file was
    # left beside it, and no file in it pairs a value with its token.
    assert sorted(p.name for p in done.out.iterdir()) == APPLY_FILES
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in", "out"]
    raw_first_mobile = "9000000001"
    assert raw_first_mobile not in written


def test_the_run_context_never_shows_the_key_or_the_reason(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []

    class Spy:
        name, phase = "spy", Phase.APPLY

        def run(self, ctx: RunContext) -> RunContext:
            seen.append(repr(ctx) + repr(ctx.scratch.get("mask_plans")) + repr(ctx.apply_review))
            return ctx

    pipeline = default_pipeline()
    pipeline.insert_after("mask", Spy())

    def keep_name(columns: dict[str, dict]) -> None:
        columns["customer_name"].update(masking_action="keep", keep_reason="Approved by the owner")

    done = run_both(canary(tmp_path), tmp_path, capfd, edit=keep_name, pipeline=pipeline)
    assert done.code == 0 and len(seen) == 1
    assert KEY_HEX not in seen[0]
    assert "Approved" not in seen[0], "a typed reason is not printed with the context"
    assert not find_sentinels([seen[0]])


# --- C: keep needs a reason (spec AC 9, scenario 6) ---


def test_keep_on_a_pii_column_without_a_reason_is_refused_and_nothing_is_written(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source, out = canary(tmp_path), tmp_path / "out"
    inspect(source, out)
    before = snapshot(out)

    def keep(columns: dict[str, dict]) -> None:
        columns["customer_name"]["masking_action"] = "keep"

    done = apply(source, out, capfd, edit=keep)
    assert done.code == 1 and done.stdout == ""
    assert "[KEEP_NEEDS_REASON]" in last_error(done)
    # Column 2 of the file, by position. Never by name.
    assert "The first is column 2." in last_error(done) and "customer_name" not in done.stderr
    assert snapshot(out) == before, "not one byte of the bundle changed, lineage included"

    # The same folder takes the corrected file: the refusal did not use up the run.
    def keep_with_reason(columns: dict[str, dict]) -> None:
        columns["customer_name"].update(
            masking_action="keep",
            keep_reason="  Branch staff, not customers. Approved by the DPO.  ",
        )

    done = apply(source, out, capfd, edit=keep_with_reason)
    assert done.code == 0, last_error(done)
    reason = "Branch staff, not customers. Approved by the DPO."
    meta = done.columns["customer_name"]
    assert (meta["masking_action"], meta["action_source"], meta["keep_reason"]) == (
        "keep",
        "user",
        reason,
    )
    kept = [
        e
        for e in done.apply_events
        if e["column"] == "customer_name" and e["step"] in ("review", "mask")
    ]
    assert [e["operation"] for e in kept] == ["action_set", "mask_keep"]
    assert all(e["parameters"]["keep_reason"] == reason for e in kept)
    assert kept[1]["rows_affected"] == 0
    names = done.masked().get_column("customer_name").to_list()
    assert names[0] == SENTINELS["name"], "kept means kept: the canary can see an unmasked cell"


@pytest.mark.parametrize(
    ("reason", "code"),
    [
        ("", "KEEP_NEEDS_REASON"),
        ("   ", "KEEP_NEEDS_REASON"),
        (17, "KEEP_NEEDS_REASON"),
        ("x" * 201, "KEEP_REASON_INVALID"),
        ("line one\nline two", "KEEP_REASON_INVALID"),
        ("bell \x07 inside", "KEEP_REASON_INVALID"),
        (f"Owner said so, call {SENTINELS['mobile']}", "KEEP_REASON_HAS_PII"),
        (f"PAN {SENTINELS['pan']} is the firm's", "KEEP_REASON_HAS_PII"),
        (f"mail {SENTINELS['email']}", "KEEP_REASON_HAS_PII"),
    ],
)
def test_a_keep_reason_that_is_empty_too_long_unclean_or_holds_an_id_is_refused(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], reason: object, code: str
) -> None:
    source, out = canary(tmp_path), tmp_path / "out"
    inspect(source, out)
    before = snapshot(out)

    def keep(columns: dict[str, dict]) -> None:
        columns["pan"].update(masking_action="keep", keep_reason=reason)

    done = apply(source, out, capfd, edit=keep)
    assert done.code == 1 and f"[{code}]" in last_error(done)
    assert snapshot(out) == before
    assert not find_sentinels([done.stdout, done.stderr])


QUASI_TAPE = "loan_id,gender,pin_code,sanctioned_amount\n" + "".join(
    f"L-{n:04d},{'MF'[n % 2]},{600001 + n % 7},{100000 + 500 * (n % 9)}\n" for n in range(40)
)


def test_a_quasi_identifier_is_flagged_and_kept_by_default_and_an_explicit_keep_needs_a_reason(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source = write_tape(tmp_path / "in", QUASI_TAPE)
    done = run_both(source, tmp_path / "a", capfd)
    assert done.code == 0, last_error(done)
    gender = done.columns["gender"]
    assert gender["pii_class"] == "quasi_gender"
    assert (gender["masking_action"], gender["action_source"], gender["keep_reason"]) == (
        "keep",
        "default",
        None,
    )
    assert done.masked().get_column("gender").to_list()[:2] == ["M", "F"]

    def keep(columns: dict[str, dict]) -> None:
        columns["gender"]["masking_action"] = "keep"

    refused = run_both(source, tmp_path / "b", capfd, edit=keep)
    assert refused.code == 1 and "[KEEP_NEEDS_REASON]" in last_error(refused)

    def drop(columns: dict[str, dict]) -> None:
        columns["gender"]["masking_action"] = "drop"

    dropped = run_both(source, tmp_path / "c", capfd, edit=drop)
    masked = dropped.masked()
    # D18: the header stays and every cell is empty. Same columns, same order.
    assert masked.columns == ["loan_id", "gender", "pin_code", "sanctioned_amount"]
    assert masked.get_column("gender").null_count() == masked.height == 40


# --- I: fail closed ---


def test_resolve_action_never_leaves_a_pii_class_unmasked_by_accident() -> None:
    for pii_class, default in [
        ("pan", "token"),
        ("address", "redact"),
        ("free_text", "replace_found"),
    ]:
        assert resolve_action(pii_class, default, None) == (default, "default")
        for chosen in (
            "tokenise",
            "",
            "KEEP",
            "(unreadable)",
            {"pan": "replace_found", "address": "partial", "free_text": "token"}[pii_class],
        ):
            assert resolve_action(pii_class, default, chosen) == (default, "fallback_default")
    # Detection handed over no default, or a default that would keep: redact.
    assert resolve_action("name", None, None) == ("redact", "default")
    assert resolve_action("name", "keep", None) == ("redact", "default")
    assert resolve_action("name", "partial", None) == ("redact", "default")
    # A quasi-identifier and a column with no class are kept by default. A choice the
    # engine cannot read is a wish to do something: the strictest thing is done.
    assert resolve_action("quasi_gender", "keep", None) == ("keep", "default")
    assert resolve_action("quasi_gender", "keep", "tokn") == ("redact", "fallback_default")
    assert resolve_action(None, None, None) == ("keep", "not_pii")
    assert resolve_action(None, None, "token") == ("redact", "fallback_default")
    assert resolve_action("ifsc", "partial", "partial") == ("partial", "user")
    assert resolve_action("mobile", "token", "partial") == ("token", "fallback_default")


def test_a_missing_unknown_or_unoffered_action_masks_with_the_class_default(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    def muddle(columns: dict[str, dict]) -> None:
        columns["pan"]["masking_action"] = "tokenize"  # a typing mistake
        columns["mobile"]["masking_action"] = 7  # not text at all
        columns["customer_name"]["masking_action"] = "partial"  # not offered for a name
        del columns["email"]["masking_action"]  # the key is gone
        columns["aadhaar_no"]["pii_class"] = None  # nobody takes a class away in the file
        columns["aadhaar_no"]["suggested_action"] = "keep"  # nor the default
        columns["bank_account_no"]["pii_cleared"] = True  # nobody clears by hand
        columns["loan_id"]["masking_action"] = "redcat"  # no class: the strictest

    done = run_both(canary(tmp_path), tmp_path, capfd, edit=muddle)
    assert done.code == 0, last_error(done)
    columns, masked = done.columns, done.masked()
    got = {
        name: (columns[name]["masking_action"], columns[name]["action_source"]) for name in columns
    }
    assert got["pan"] == ("token", "fallback_default")
    assert got["mobile"] == ("token", "fallback_default")
    assert got["customer_name"] == ("token", "fallback_default")
    assert got["email"] == ("token", "default")
    assert (
        got["aadhaar_no"] == ("token", "default")
        and columns["aadhaar_no"]["pii_class"] == "aadhaar"
    )
    assert got["loan_id"] == ("redact", "fallback_default")
    assert columns["bank_account_no"]["pii_cleared"] is False
    for name in ("pan", "mobile", "customer_name", "email", "aadhaar_no", "bank_account_no"):
        cells = masked.get_column(name).to_list()
        assert all(re.fullmatch(TOKEN, cell) for cell in cells), name
    assert set(masked.get_column("loan_id").to_list()) == {REDACTED}


def test_a_column_a_person_marks_as_pii_is_masked_even_though_detection_cleared_it(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Decision 6 and the rule for later slices: `pii_cleared` is no proof of safety."""
    source, out = canary(tmp_path), tmp_path / "out"
    inspect(source, out)
    drafted = json.loads((out / "columns.json").read_text())
    assert (
        drafted["loan_amount"]["pii_cleared"] is True
        and drafted["loan_amount"]["pii_class"] is None
    )

    def mark(columns: dict[str, dict]) -> None:
        columns["loan_amount"]["pii_class"] = "bank_account"
        columns["loan_id"]["pii_class"] = "name"

    done = apply(source, out, capfd, edit=mark)
    assert done.code == 0, last_error(done)
    amount = done.columns["loan_amount"]
    assert (amount["pii_class"], amount["pii_basis"], amount["pii_cleared"]) == (
        "bank_account",
        ["confirmed"],
        False,
    )
    assert (amount["masking_action"], amount["action_source"]) == ("token", "default")
    cells = done.masked().get_column("loan_amount").drop_nulls().to_list()
    assert len(cells) == 6 and all(cell.startswith("ACC_") for cell in cells)
    assert all(cell.startswith("NAM_") for cell in done.masked().get_column("loan_id").to_list())
    set_event = next(
        e
        for e in done.apply_events
        if e["operation"] == "action_set" and e["column"] == "loan_amount"
    )
    assert set_event["parameters"]["class_source"] == "confirmed"
    assert set_event["parameters"]["detected_class"] is None


def test_a_person_can_unclear_a_column(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    def unclear(columns: dict[str, dict]) -> None:
        columns["loan_amount"]["pii_cleared"] = False

    done = run_both(canary(tmp_path), tmp_path, capfd, edit=unclear)
    assert done.code == 0
    assert done.columns["loan_amount"]["pii_cleared"] is False
    summary = next(e for e in done.apply_events if e["operation"] == "review_summary")
    assert summary["parameters"]["uncleared"] == 1


# --- null cells, drop, order ---


NULLS_TAPE = "loan_id,pan,mobile,email,customer_name,sanctioned_amount\n" + "".join(
    f"L-{n:04d},{pan},{mobile},{mail},{name},{100000 + n}\n"
    for n, (pan, mobile, mail, name) in enumerate(
        [
            ("ZZZPA0001Z", "9000000011", "a.one@example.invalid", "Asha Zed"),
            ("NA", "-", "NULL", " "),
            ("", "", "", ""),
            (" zzzpa0001z", "+91 90000 00011", "A.ONE@example.invalid", "ASHA  ZED"),
            ("null", "na", "-", "NA"),
            ("ZZZPB0002Z", "9000000022", "b.two@example.invalid", "Bala Zed"),
        ]
        * 5
    )
)


@pytest.mark.parametrize("action", ["token", "redact", "drop", "default"])
def test_null_and_null_marker_cells_stay_empty_under_every_action(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], action: str
) -> None:
    def choose(columns: dict[str, dict]) -> None:
        for name in ("pan", "mobile", "email", "customer_name"):
            columns[name]["masking_action"] = None if action == "default" else action

    done = run_both(write_tape(tmp_path / "in", NULLS_TAPE), tmp_path, capfd, edit=choose)
    assert done.code == 0, last_error(done)
    masked = done.masked()
    assert masked.height == 30 and masked.columns[:2] == ["loan_id", "pan"]
    for name in ("pan", "mobile", "email", "customer_name"):
        cells = masked.get_column(name).to_list()
        empty = [i for i, cell in enumerate(cells) if cell is None]
        if action == "drop":
            assert len(empty) == 30
            continue
        assert empty == [i for i in range(30) if i % 6 in (1, 2, 4)], name
        # Rows 0 and 3 of each block are one value in two spellings: one token.
        assert cells[0] == cells[3], name
        assert action == "redact" or cells[0] != cells[5], name
        assert all(cell == REDACTED or re.fullmatch(TOKEN, cell) for cell in cells if cell), name
    assert masked.get_column("loan_id").to_list() == [f"L-{n:04d}" for n in range(30)], "row order"


def test_null_markers_are_never_tokenised_even_with_the_null_fix_switched_off(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Decision 3: null and null-marker cells stay as they are. With the fix on, the
    standardise step has emptied them before the mask step runs. This is the mask step's
    own guard: with the fix off, `NA` in a PAN column is still `NA`, not a token."""
    config = config_with(
        tmp_path, {"standardise/safe_fixes.yaml": [("nulls: true", "nulls: false")]}
    )
    source = write_tape(tmp_path / "in", NULLS_TAPE)
    done = run_both(source, tmp_path, capfd, config=config)
    assert done.code == 0, last_error(done)
    pans = done.dataset()  # the export would write a lone `-` with an apostrophe
    block = pans.get_column("pan").head(6).to_list()
    assert block[1] == "NA" and block[2] is None and block[4] == "null"
    assert block[0] == block[3] and re.fullmatch(TOKEN, block[0])
    assert pans.get_column("mobile").head(6).to_list()[1] == "-"
    assert done.columns["pan"]["mask_stats"]["nulls_unchanged"] == 15


# --- the residual scan (decision 10) ---


STRAY = "9000000033"
STRAY_TAPE = "loan_id,sanctioned_amount,tenure,product\n" + "".join(
    f"L-{n:04d},{STRAY if n == 17 else 1250000 + 1000 * (n % 13)},{12 + n % 5},{'PH'[n % 2]}L\n"
    for n in range(60)
)


def test_a_pattern_left_in_an_unmasked_column_is_counted_and_the_cell_is_redacted(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """A mobile number typed into an amount column. Detection leaves a typed column with
    one stray cell alone, so only the residual scan stands between it and the export.
    Changed in fix round 1 (D33): the cell that hit is redacted, not the whole column."""
    source = write_tape(tmp_path / "in", STRAY_TAPE)
    done = run_both(source, tmp_path / "a", capfd)
    assert done.code == 0, last_error(done)
    amount = done.columns["sanctioned_amount"]
    assert amount["pii_class"] is None, "detection did not class the column"
    assert (amount["masking_action"], amount["action_source"]) == ("keep", "not_pii")
    assert amount["mask_stats"]["residual_pattern_cells"] == 1
    assert amount["mask_stats"]["cells_redacted"] == 1
    shown = done.masked().get_column("sanctioned_amount").to_list()
    assert shown[17] == REDACTED and shown.count(REDACTED) == 1 and shown[0] == "1250000"
    assert "9000000033" not in every_text(done)
    scan = next(e for e in done.apply_events if e["operation"] == "mask_residual_scan")
    assert scan["parameters"]["cells_redacted_one_by_one"] == 1
    assert scan["parameters"]["masked_columns_with_hits"] == 0

    # With a typed reason the person's keep stands. The hit is still counted and reported.
    def keep(columns: dict[str, dict]) -> None:
        columns["sanctioned_amount"].update(masking_action="keep", keep_reason="Checked by hand")

    kept = run_both(source, tmp_path / "b", capfd, edit=keep)
    assert kept.code == 0
    meta = kept.columns["sanctioned_amount"]
    assert (meta["masking_action"], meta["action_source"]) == ("keep", "user")
    assert meta["mask_stats"]["residual_pattern_cells"] == 1
    assert "9000000033" in kept.masked().get_column("sanctioned_amount").to_list()
    scan = next(e for e in kept.apply_events if e["operation"] == "mask_residual_scan")
    assert scan["parameters"]["hits_in_kept_columns"] == 1


def test_a_masked_column_that_still_holds_a_pattern_fails_the_run_and_writes_no_masked_file(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control of the residual scan, and scenario 10: a mask action that does nothing.
    Without the scan this run would end well and export every mobile number."""

    def does_nothing(frame: pl.DataFrame, name: str, *args: object) -> Masked:
        return Masked(frame.get_column(name))

    monkeypatch.setattr(mask_module, "token_column", does_nothing)
    done = run_both(canary(tmp_path), tmp_path, capfd)
    assert done.code == 1 and "[RESIDUAL_PII_FOUND]" in last_error(done)
    assert done.stdout == ""
    left = sorted(p.name for p in done.out.iterdir())
    assert not {"masked.csv", "dataset.parquet"} & set(left)
    drafted = json.loads((done.out / "columns.json").read_text())
    assert drafted["pan"]["masking_action"] is None, "the draft of Inspect was not replaced"
    assert not find_sentinels([done.stdout, done.stderr, done.out])


MANY_PANS = "loan_id,pan,sanctioned_amount\n" + "".join(
    f"L-{n:04d},ZZZP{chr(65 + n % 26)}{n:04d}Z,{1000 + n}\n" for n in range(200)
)


def test_a_token_collision_stops_the_run(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Forced with a one-character token: 200 values, 32 possible tokens."""
    import dataclasses

    real = mask_module.load_masking_settings
    monkeypatch.setattr(
        mask_module,
        "load_masking_settings",
        lambda config: dataclasses.replace(real(config), length=1),
    )
    done = run_both(write_tape(tmp_path / "in", MANY_PANS), tmp_path, capfd)
    assert done.code == 1 and "[TOKEN_COLLISION]" in last_error(done)
    assert not (done.out / "masked.csv").exists() and not (done.out / "dataset.parquet").exists()


# --- L: lineage (spec AC 11) ---


class SilentMask(MaskStep):
    """The mutant of criterion L: masks, and writes no event for one column."""

    def run(self, ctx: RunContext) -> RunContext:
        real_emit = ctx.lineage.emit

        def emit(**event: object) -> dict[str, object]:
            if event.get("column") == "email":
                return {}
            return real_emit(**event)  # type: ignore[arg-type]

        ctx.lineage.emit = emit  # type: ignore[method-assign]
        try:
            return super().run(ctx)
        finally:
            ctx.lineage.emit = real_emit  # type: ignore[method-assign]


def swap(pipeline_step: object) -> object:
    pipeline = default_pipeline()
    place = next(
        i for i, s in enumerate(pipeline._steps) if s.name == "mask" and s.phase is Phase.APPLY
    )
    pipeline._steps[place] = pipeline_step  # type: ignore[call-overload]
    return pipeline


def test_masking_a_column_without_a_lineage_event_fails_the_run(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    done = run_both(canary(tmp_path), tmp_path, capfd, pipeline=swap(SilentMask()))  # type: ignore[arg-type]
    assert done.code == 1 and "[LINEAGE_VIOLATION] at step mask" in last_error(done)
    assert not (done.out / "masked.csv").exists() and not (done.out / "dataset.parquet").exists()


def test_every_changed_column_has_an_event_and_rows_affected_is_the_cells_that_differ(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    frames: dict[str, pl.DataFrame] = {}

    class Snap:
        phase = Phase.APPLY

        def __init__(self, name: str) -> None:
            self.name = name

        def run(self, ctx: RunContext) -> RunContext:
            assert ctx.frame is not None
            frames[self.name] = ctx.frame.clone()
            return ctx

    pipeline = default_pipeline()
    pipeline.insert_after("check_before", Snap("raw"))
    pipeline.insert_after("standardise", Snap("fixed"))
    pipeline.insert_after("mask", Snap("masked"))
    done = run_both(canary(tmp_path), tmp_path, capfd, pipeline=pipeline)
    assert done.code == 0, last_error(done)
    for step, before, after in (("standardise", "raw", "fixed"), ("mask", "fixed", "masked")):
        events = [e for e in done.apply_events if e["step"] == step and e["column"] is not None]
        named = {e["column"] for e in events}
        for name in frames[before].columns:
            differ = int(frames[before][name].ne_missing(frames[after][name]).sum())
            if differ:
                assert name in named, (step, name)
            if step == "mask":
                assert [e["rows_affected"] for e in events if e["column"] == name] == [differ]
            elif name in named:
                # A cell may be fixed twice (trimmed, then read as a number). Never less.
                assert sum(e["rows_affected"] for e in events if e["column"] == name) >= differ > 0
    fixes = {
        (e["column"], e["operation"]): e["rows_affected"]
        for e in done.apply_events
        if e["step"] == "standardise"
    }
    assert fixes[("pan", "std_trim")] == 2 and fixes[("loan_amount", "std_null")] == 1
    assert fixes[("loan_amount", "std_number")] == 1
    # No cell value in any parameter: every string parameter is a word of code or config.
    words = json.dumps([e["parameters"] for e in done.apply_events])
    assert not find_sentinels([words])
    assert frames["raw"].height == frames["masked"].height == 7


def test_shape_guard_fires() -> None:
    frame = pl.DataFrame({"a": ["1", "2"], "b": ["x", "y"]})
    assert_same_shape(frame, frame.with_columns(pl.col("a").str.to_uppercase()))
    for broken in (
        frame.head(1),
        frame.drop("b"),
        frame.select("b", "a"),
        frame.with_columns(pl.col("a").cast(pl.Int64)),
    ):
        with pytest.raises(EngineError) as caught:
            assert_same_shape(frame, broken)
        assert caught.value.code is ErrorCode.SHAPE_CHANGED


# --- K: formula escaping (decision 9) ---


def test_cells_and_headers_a_spreadsheet_reads_as_a_formula_are_escaped_and_numbers_are_not() -> (
    None
):
    cells = [
        "=1+1",
        "+cmd|x",
        "-2+3",
        "@SUM(A1)",
        "-5",
        "+91",
        "-1,25,000.50",
        "-12.75",
        "- 5",
        "plain",
        None,
        "a=b",
        "'=x",
        "+91 90000 00011",
        "-1E5",
    ]
    frame = pl.DataFrame({"note": cells, "=evil": ["x"] * len(cells)})
    out, counts, headers = escaped_frame(frame)
    assert out.columns == ["note", "'=evil"] and headers == 1
    assert out.get_column("note").to_list() == [
        "'=1+1", "'+cmd|x", "'-2+3", "'@SUM(A1)", "-5", "+91", "-1,25,000.50", "-12.75",
        "'- 5", "plain", None, "a=b", "'=x", "'+91 90000 00011", "'-1E5",
    ]  # fmt: skip
    assert counts == {"note": 7}
    assert frame.get_column("note").to_list() == cells, "the frame handed in is not changed"


FORMULAS = ["=HYPERLINK(1)", "@home", "+plus", "-minus", "PL"]
FORMULA_TAPE = "loan_id,product,sanctioned_amount,tenure\n" + "".join(
    f"L-{n:04d},{FORMULAS[n % 5]},{-5 if n == 3 else 1000 + n},{n % 7 + 1}\n" for n in range(40)
)


def test_the_masked_export_escapes_formula_cells_and_counts_them_in_lineage(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    def keep_product(columns: dict[str, dict]) -> None:
        # Fix round 1 (D34): text the engine cannot classify is redacted by default. The
        # escaping is about cells that are exported, so a person keeps the column here.
        columns["product"].update(masking_action="keep", keep_reason="Product codes only")

    source = write_tape(tmp_path / "in", FORMULA_TAPE)
    done = run_both(source, tmp_path, capfd, edit=keep_product)
    assert done.code == 0, last_error(done)
    masked = done.masked()
    assert masked.get_column("product").to_list()[:5] == [
        "'=HYPERLINK(1)",
        "'@home",
        "'+plus",
        "'-minus",
        "PL",
    ]
    assert masked.get_column("sanctioned_amount").to_list()[3] == "-5", "a negative number stays"
    escaped = [e for e in done.apply_events if e["operation"] == "export_formula_escaped"]
    assert [(e["column"], e["rows_affected"]) for e in escaped] == [("product", 32)]
    written = next(e for e in done.apply_events if e["operation"] == "export_written")
    assert written["parameters"]["cells_escaped"] == 32
    # The dataset for the next step is not escaped: no spreadsheet opens it.
    assert done.dataset().get_column("product").to_list()[0] == "=HYPERLINK(1)"


# --- J: determinism ---


def test_same_file_config_and_key_give_the_same_bytes(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source = canary(tmp_path)
    first = run_both(source, tmp_path / "a", capfd)
    second = run_both(source, tmp_path / "b", capfd)
    for name in ("masked.csv", "columns.json", "findings_before.json", "findings_after.json"):
        assert (first.out / name).read_bytes() == (second.out / name).read_bytes(), name
    assert first.dataset().equals(second.dataset())
    assert (first.out / "dataset.parquet").read_bytes() == (
        second.out / "dataset.parquet"
    ).read_bytes()
    other = run_both(source, tmp_path / "c", capfd, ws="ws-other")
    ours, theirs = first.masked(), other.masked()
    for name in ("pan", "mobile", "email", "customer_name", "aadhaar_no", "bank_account_no"):
        assert not set(ours.get_column(name).to_list()) & set(theirs.get_column(name).to_list()), (
            name
        )
    assert ours.get_column("ifsc_code").equals(theirs.get_column("ifsc_code"))


# --- Apply is held to what Inspect saw ---


def test_apply_with_a_changed_config_is_refused_before_anything_is_written(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source, out = canary(tmp_path), tmp_path / "out"
    inspect(source, out)
    before = snapshot(out)
    changed = config_with(
        tmp_path, {"standardise/safe_fixes.yaml": [("trim: true", "trim: false")]}
    )
    done = apply(source, out, capfd, config=changed)
    assert done.code == 1 and "[APPLY_CONFIG_CHANGED]" in last_error(done)
    assert snapshot(out) == before


def test_apply_onto_an_edited_draft_or_with_an_unknown_column_is_refused(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source, out = canary(tmp_path), tmp_path / "out"
    inspect(source, out)

    def stranger(columns: dict[str, dict]) -> None:
        columns["not_a_column"] = dict(columns["pan"])

    done = apply(source, out, capfd, edit=stranger)
    assert done.code == 1 and "[REVIEWED_COLUMNS_INVALID]" in last_error(done)
    # The draft inside the bundle is not the place to edit. The manifest holds its hash.
    draft = out / "columns.json"
    draft.write_text(draft.read_text().replace('"pii_class": "pan"', '"pii_class": null'))
    done = apply(source, out, capfd)
    assert done.code == 1 and "[APPLY_INPUTS_CHANGED]" in last_error(done)


def test_detection_that_differs_from_inspect_stops_the_run(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    source, out = canary(tmp_path), tmp_path / "out"
    inspect(source, out)
    import prepgate_engine.cli as cli_module

    real = cli_module._apply_review

    def other_classes(*args: object) -> object:
        at_inspect, review = real(*args)  # type: ignore[arg-type]
        review.inspect_classes["pan"] = None
        review.inspect_classes["loan_id"] = "name"
        return at_inspect, review

    monkeypatch.setattr(cli_module, "_apply_review", other_classes)
    done = apply(source, out, capfd)
    assert done.code == 1 and "[APPLY_DETECTION_CHANGED]" in last_error(done)
    assert "another class than Inspect recorded" in last_error(
        done
    ) and " 2 column(s)" in last_error(done)
    assert not (out / "masked.csv").exists()


# --- G, the fast half: the canary through Apply (spec AC 14) ---


def test_sentinels_absent_from_everything_apply_writes(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Every column masked by its default, the remarks redacted. Redact is the one choice
    away that spec section 6 names for free text."""
    done = run_both(canary(tmp_path), tmp_path, capfd, edit=redact_remarks)
    assert done.code == 0, last_error(done)
    written = every_text(done)
    assert "NAM_" in written and '"event": "masked"' in written and "mask_redact" in written
    assert find_sentinels([written]) == []
    assert len(find_sentinels([CANARY_FIXTURE])) == len(SENTINELS), "the control: the raw tape"


def test_the_canary_catches_one_unmasked_cell(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for the test above: a mask step that lets one cell of one column through."""
    real = mask_module.token_column

    def leaks_one_cell(frame: pl.DataFrame, name: str, *args: object) -> Masked:
        made = real(frame, name, *args)  # type: ignore[arg-type]
        if name == "customer_name":
            made.series = made.series.scatter([2], frame.get_column(name).gather([2]))
        return made

    monkeypatch.setattr(mask_module, "token_column", leaks_one_cell)
    done = run_both(canary(tmp_path), tmp_path, capfd, edit=redact_remarks)
    assert done.code == 0, "a name has no pattern, so the residual scan cannot see this"
    hits = find_sentinels([every_text(done)])
    assert {name for _, name in hits} == {"name"}


def test_what_stays_in_free_text_under_the_default_action_is_exactly_the_stated_limit(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Spec section 6, stated limit: with found IDs replaced in place, what no pattern
    finds stays in a remark. This pins what that is on the canary tape, so that a change
    in it is seen: a name, a PAN typed with spaces, a 12-digit number that fails the
    Aadhaar checksum and the same number in scientific notation. Nothing else."""
    done = run_both(canary(tmp_path), tmp_path, capfd)
    masked = done.masked()
    remarks = "\n".join(masked.get_column("collector_remarks").to_list())
    left = {name for _, name in find_sentinels([remarks])}
    assert left == {"name", "pan_spaced", "twelve_digit_id_spaced", "twelve_digit_id_scientific"}
    others = "\n".join(
        cell
        for name in masked.columns
        if name != "collector_remarks"
        for cell in masked.get_column(name).to_list()
        if cell is not None
    )
    assert find_sentinels([others]) == []
    with_bundle = every_text(done).replace(remarks, "")
    assert {name for _, name in find_sentinels([with_bundle])} <= left


# --- D, the fast half: export fidelity (spec AC 10) ---


HARD_TAPE = (
    "loan_id,branch_code,sanctioned_amount,disbursal_date,product,collector_remarks\r\n"
    + "".join(
        f'{loan},{branch},"{amount}",{day},{product},"{remark}"\r\n'
        for loan, branch, amount, day, product, remark in [
            ("0000123", "007", "1,25,000", "25/03/2026", "PL", "Paid in full, thank you"),
            (
                "1234567890123456789",
                "1E5",
                "Rs. 90,000",
                "03/04/2026",
                "HL",
                'He said ""later"" twice',
            ),
            ("L-3", "TRUE", "75000.50", "14-Aug-2026", "PL", "first line\nsecond line"),
            ("L-4", "=1+1", "NA", "2026-01-31", "HL", "வணக்கம் customer called"),
            (" L-5 ", "00", "-", "31/12/2025", "pl", "semi;colon and, comma"),
            ("L-6", "0", "12,5000", "13/13/2026", "PL", "plain remark here"),
        ]
        * 6
    )
)


def test_csv_export_keeps_rows_columns_order_and_every_untouched_cell(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source = write_tape(tmp_path / "in", HARD_TAPE)

    def confirm_the_date(columns: dict[str, dict]) -> None:
        # Six spellings in one column: the header alone is a medium-band suggestion, and
        # a date fix needs a role a person confirmed or a high-band one.
        columns["disbursal_date"]["role"] = "disbursal_date"
        # Fix round 1 (D34): these odd columns are text the engine cannot classify, and
        # are redacted by default. This test is about cells that are exported.
        for name in ("loan_id", "branch_code", "product", "sanctioned_amount"):
            if columns[name]["pii_class"] is None:
                columns[name].update(masking_action="keep", keep_reason="Codes, checked")

    done = run_both(source, tmp_path, capfd, edit=confirm_the_date)
    assert done.code == 0, last_error(done)
    raw = (done.out / "masked.csv").read_bytes()
    assert raw.count(b"\r\n") >= 36 and b"\xef\xbb\xbf" not in raw[:3]
    upload = ingested(source, tmp_path / "up")
    export = ingested(done.out / "masked.csv", tmp_path / "ex")
    assert export.columns == upload.columns and export.height == upload.height == 36
    touched = {
        e["column"]
        for e in done.apply_events
        if e["step"] in ("standardise", "mask", "export") and e["rows_affected"] and e["column"]
    }
    differ = {
        name: int(upload[name].replace("", None).ne_missing(export[name].replace("", None)).sum())
        for name in upload.columns
    }
    assert {name for name, count in differ.items() if count} <= touched
    # What changed, cell by cell, and why.
    block = {name: export.get_column(name).to_list()[:6] for name in export.columns}
    assert block["loan_id"] == ["0000123", "1234567890123456789", "L-3", "L-4", "L-5", "L-6"]
    assert block["branch_code"] == ["007", "1E5", "TRUE", "'=1+1", "00", "0"], (
        "zeros kept, formula escaped"
    )
    assert block["sanctioned_amount"] == ["125000", "90000", "75000.50", None, None, "12,5000"]
    assert block["disbursal_date"] == [
        "2026-03-25",
        "2026-04-03",
        "2026-08-14",
        "2026-01-31",
        "2025-12-31",
        "13/13/2026",
    ]
    assert block["product"] == ["PL", "HL", "PL", "HL", "pl", "PL"]
    assert block["collector_remarks"][1] == 'He said "later" twice'
    assert block["collector_remarks"][2] == "first line\nsecond line"
    assert block["collector_remarks"][3].startswith("வணக்கம்")
    # Changed in fix round 1 (S5): one number in three carries a mark, under the share
    # that sets a unit (0.5). The unit stays empty and lineage counts the marked cells.
    assert done.columns["sanctioned_amount"]["unit"] is None
    number = next(
        e
        for e in done.apply_events
        if e["operation"] == "std_number" and e["column"] == "sanctioned_amount"
    )
    assert number["parameters"]["cells_with_currency_mark"] == 6
    assert done.columns["sanctioned_amount"]["fixes"] == ["std_null", "std_number"]


def test_the_export_step_removes_its_files_when_a_write_fails(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario 10: the dataset is written, then the export fails. Neither is left."""
    from prepgate_engine.storage import LocalFolderStorage

    real = LocalFolderStorage.write_bytes
    wrote: list[str] = []

    def fails_on_the_export(self: LocalFolderStorage, key: str, data: bytes, **kw: bool) -> None:
        if key == "masked.csv":
            raise OSError(f"disk full while writing {data[:200]!r}")
        wrote.append(key)
        real(self, key, data, **kw)

    monkeypatch.setattr(LocalFolderStorage, "write_bytes", fails_on_the_export)
    done = run_both(canary(tmp_path), tmp_path, capfd)
    assert done.code == 1 and "[UNEXPECTED_ERROR] at step export (OSError)" in last_error(done)
    assert "dataset.parquet" in wrote, "the first file was written before the failure"
    assert not {"masked.csv", "dataset.parquet"} & {p.name for p in done.out.iterdir()}
    drafted = json.loads((done.out / "columns.json").read_text())
    assert drafted["pan"]["masking_action"] is None, "the draft of Inspect is still there"
    assert not find_sentinels([done.stdout, done.stderr])
    assert ExportStep.name == "export"
