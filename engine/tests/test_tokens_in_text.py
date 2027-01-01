# SPDX-License-Identifier: Apache-2.0
"""Slice 6, fix round 1, item 1: a token inside a text must not stop Apply, and the residual
scan must not get weaker for it. Made-up values only.

`spoke on 9000000001 12/03/2026` becomes `spoke on MOB_abcdefgh7654 12/03/2026` in shape. The
scan joins digits over separators, so the token's own last digits and the date read as one
number. The mask step says where it wrote a token, and the scan reads those places as a mark
no number runs through. Everything else is read as before."""

import random
from pathlib import Path

import polars as pl
import pytest
import xlsxwriter
from prepgate_synth.ids import verhoeff_check_digit

from apply_helpers import run_both, set_key
from helpers import REPO_CONFIG
from prepgate_engine.apply import mask as mask_module
from prepgate_engine.config import load_config
from prepgate_engine.pii.actions import REPLACE_FOUND, SOURCE_DEFAULT, TOKEN, ColumnPlan, Masked
from prepgate_engine.pii.config import load_recognisers
from prepgate_engine.pii.normalise import NORMALISERS
from prepgate_engine.pii.text_scanner import NativeScanner
from prepgate_engine.pii.tokens import Tokeniser, load_masking_settings
from prepgate_engine.settings import load_parsing_settings

CONFIG = load_config(REPO_CONFIG)
SETTINGS = load_masking_settings(CONFIG)
RECOGNISERS = load_recognisers(CONFIG)
PARSING = load_parsing_settings(CONFIG)
SCANNER = NativeScanner(RECOGNISERS)
KEYS = 12
SEPARATORS = [" ", ", ", "/", "-", ".", ":", " - ", "\n", "\t", "; ", " (", ") ", "+", "", "@", "_"]
AROUND = [
    "12/03/2026", "1/3/26", "2026-03-12", "10:45", "600042", "600 042", "1,25,000", "4500.50",
    "2", "15", "call back", "a/c", "x", "Rs", "0", "91", "98765", "4321 98", "EMI 3 of 36", "",
]  # fmt: skip


def one_id(pii_class: str, rng: random.Random) -> str:
    """One made-up ID as a person types it. None of them is a real one."""
    digits = "".join(rng.choice("0123456789") for _ in range(20))
    letters = "".join(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(8))
    if pii_class == "mobile":
        solid = rng.choice("6789") + digits[:9]
        grouped = f"{solid[:5]} {solid[5:]}"
        return rng.choice([solid, grouped, "+91 " + solid, "0" + solid, f"(+91) {grouped}"])
    if pii_class == "aadhaar":
        body = rng.choice("23456789") + digits[:10]
        whole = body + verhoeff_check_digit(body)
        return rng.choice([whole, f"{whole[:4]} {whole[4:8]} {whole[8:]}"])
    if pii_class == "pan":
        return letters[:3] + "P" + letters[3] + digits[:4] + letters[4]
    if pii_class == "email":
        return f"{letters[:5].lower()}{digits[:3]}@example.invalid"
    if pii_class == "ifsc":
        return letters[:4] + "0" + digits[:6]
    return "a/c " + digits[: rng.randint(9, 18)]


CLASSES = ["mobile", "aadhaar", "pan", "email", "ifsc", "bank_account"]


def plan(action: str, pii_class: str | None) -> ColumnPlan:
    return ColumnPlan(0, "t", pii_class, None, action, SOURCE_DEFAULT)


def masked(cells: list[str], key: bytes, action: str = REPLACE_FOUND, pii_class="free_text"):
    frame = pl.DataFrame({"t": cells}, schema={"t": pl.String})
    maker = Tokeniser(key, "ws", SETTINGS)
    made = mask_module._mask_one(
        frame, plan(action, pii_class), maker, SCANNER, RECOGNISERS, SETTINGS, PARSING
    )
    assert made is not None
    return made


def hit_rows(series: pl.Series, written: dict | None = None) -> list[int]:
    frame = pl.DataFrame({"t": series})
    _, found = mask_module.residual_hits(
        frame, "t", RECOGNISERS, SCANNER, mask_module.Written(written or {}, SETTINGS)
    )
    return found.arg_true().to_list()


def remarks(rng: random.Random, count: int) -> list[str]:
    out = []
    for _ in range(count):
        parts = [rng.choice(AROUND), rng.choice(SEPARATORS), one_id(rng.choice(CLASSES), rng)]
        parts += [rng.choice(SEPARATORS), rng.choice(AROUND)]
        if rng.random() < 0.4:
            parts += [rng.choice(SEPARATORS), one_id(rng.choice(CLASSES), rng), rng.choice(AROUND)]
        out.append("".join(parts))
    return out


# --- a token joined to the text around it ---


@pytest.mark.parametrize("shape", ["spoke on {} 12/03/2026", "{}, 600042", "{}/12 45 78 1"])
def test_a_remark_with_an_id_beside_a_date_a_pin_code_or_a_number_can_be_masked(shape: str) -> None:
    """The reviewer's own case, over 20,000 numbers: the control says the old reading stops."""
    cells = [shape.format(9000000000 + n) for n in range(20_000)]
    made = masked(cells, bytes(range(32)))
    assert len(hit_rows(made.series)) > 0, "the control: read as raw text, some join into an ID"
    assert hit_rows(made.series, made.written) == []


def test_any_text_the_mask_step_wrote_passes_the_scan_over_many_keys() -> None:
    rng = random.Random(20261227)
    joined = 0
    for _ in range(KEYS):
        cells = remarks(rng, 4000)
        made = masked(cells, rng.randbytes(32))
        stopped = hit_rows(made.series, made.written)
        assert stopped == [], [(cells[r], made.series[r]) for r in stopped[:5]]
        joined += len(hit_rows(made.series))
    assert joined > 0, "the control: without the places, some of these stop the run"


@pytest.mark.parametrize("pii_class", sorted(NORMALISERS))
def test_a_column_of_tokens_passes_the_scan_as_raw_text_too(pii_class: str) -> None:
    """A whole cell is one token, so there is no text around it and no place to pass on."""
    rng = random.Random(pii_class)
    for _ in range(4):
        cells = [str(rng.randrange(10**11, 10**12)) for _ in range(5000)]
        made = masked(cells, rng.randbytes(32), TOKEN, pii_class)
        assert made.written == {} and hit_rows(made.series) == []


def test_a_masked_text_that_grew_over_the_cap_is_hidden_and_does_not_stop_the_run() -> None:
    """A token is longer than most IDs, so a cell just under the cap goes over it."""
    made = masked(["9000000001 " + "x" * (RECOGNISERS.max_cell_chars - 12)], bytes(32))
    assert made.series.to_list() == [SETTINGS.redact_marker]
    assert hit_rows(made.series, made.written) == []


def test_an_id_that_shows_only_once_another_is_masked_hides_the_cell() -> None:
    """Found by the property test. The digits of the IFSC joined a grouped mobile glued to a
    word, so the first scan read neither. With the IFSC masked the mobile shows."""
    made = masked(["12/03/2026.QGNL0830677.x\t74048 34803EMI 3 of 36", "QGNL0830677 ok"], bytes(32))
    assert made.series.to_list() == [SETTINGS.redact_marker, "QGNL0****** ok"]
    assert made.stats["cells_redacted_odd_spelling"] == 1 and made.stats["spans_ifsc"] == 1


def test_an_account_cue_does_not_reach_over_a_token() -> None:
    """It never did: the token's letters were in the way. The mark must be in the way too."""
    made = masked(["a/c ZZZPZ9999Z 123456789"], bytes(32))
    assert made.series[0].startswith("a/c PAN_") and hit_rows(made.series, made.written) == []


# --- the scan is no weaker ---


@pytest.mark.parametrize("pii_class", CLASSES)
@pytest.mark.parametrize("side", ["before", "after"])
def test_an_id_beside_a_token_is_still_found(pii_class: str, side: str) -> None:
    """A real ID planted next to a token, on either side, touching it or not."""
    rng = random.Random(pii_class + side)
    source = [one_id(rng.choice(["mobile", "email", "pan"]), rng) for _ in range(300)]
    made = masked(source, rng.randbytes(32))
    for separator in [" ", ", ", "/", "-", ".", "\n", ""]:
        cells, written = [], {}
        for row, token in enumerate(made.series.to_list()):
            planted = one_id(pii_class, rng)
            before = planted + separator if side == "before" else ""
            after = separator + planted if side == "after" else ""
            cells.append(before + token + after)
            written[row] = [(len(before) + a, len(before) + b) for a, b in made.written[row]]
        found = hit_rows(pl.Series("t", cells), written)
        assert len(found) == len(cells), (
            separator,
            [c for r, c in enumerate(cells) if r not in found][:3],
        )


def test_what_is_found_without_the_places_and_needs_no_token_is_found_with_them() -> None:
    """Raw text around tokens, many shapes: blank the token by hand, and compare."""
    rng = random.Random(7)
    cells, written, plain = [], {}, []
    for row in range(6000):
        token = "MOB_" + "".join(rng.choice("abcdefghijklmnopqrstuvwxyz234567") for _ in range(12))
        left = rng.choice([one_id(rng.choice(CLASSES), rng), *AROUND]) + rng.choice(SEPARATORS)
        right = rng.choice(SEPARATORS) + rng.choice([one_id(rng.choice(CLASSES), rng), *AROUND])
        cells.append(left + token + right)
        written[row] = [(len(left), len(left) + len(token))]
        plain.append(left + " wwwwwwww " + right)
    missed = set(hit_rows(pl.Series("t", plain))) - set(hit_rows(pl.Series("t", cells), written))
    assert missed == set(), [cells[row] for row in list(missed)[:5]]


def test_text_that_only_looks_like_a_token_is_read_as_raw_text() -> None:
    typed = pl.Series(
        "t", ["MOB_7654327654ab", "ref MOB_7654327654ab ok", "MOB_abcdefghij76 12/03/2026"]
    )
    assert hit_rows(typed) == [0, 1, 2]
    # In the pipeline: a person's own look-alike beside a real number is hidden or stops the run.
    made = masked(["MOB_7654327654ab and 9000000001"], bytes(32))
    assert "7654327654" not in made.series[0]


def test_a_place_that_holds_anything_but_a_token_is_read_as_raw_text() -> None:
    """Were the mask step to write the value itself, or a piece of it, its own word for it
    must not help."""
    cells = [
        "call 9000000001 now",
        "call MOB_9000000001 now",
        "x MOB_7654327654ab",
        "on 9000000001",
    ]
    written = {0: [(5, 15)], 1: [(5, 19)], 2: [(2, 18)], 3: [(3, 9)]}
    assert hit_rows(pl.Series("t", cells), written) == [0, 1, 2, 3]


def test_an_email_another_id_took_the_front_of_hides_the_whole_cell() -> None:
    """`91 98765 43210@hp.example`: the mobile is the longer find, and `@hp.example` was left
    beside its token. That read as an email and stopped the run. The cell is hidden."""
    made = masked(["x +91 90000 00001@h.in", "9000000001@ybl ok"], bytes(32))
    assert made.series[0] == SETTINGS.redact_marker
    assert made.series[1].endswith("@ybl ok") and made.series[1].startswith("MOB_")
    assert hit_rows(made.series, made.written) == []


# --- the whole engine, both formats ---


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_apply_ends_well_on_remarks_that_stopped_it(
    kind: str, tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    head = ["loan_no", "mobile_no", "remarks"]
    words = ["customer asked for a call back", "spoke to the customer", "promised to pay"]
    rows = [
        [
            f"LN{n:06d}",
            str(9000000000 + n),
            f"{words[n % 3]} on {9000000000 + n} 12/03/2026",
        ]
        for n in range(3000)
    ]
    source = tmp_path / f"in.{kind}"
    if kind == "csv":
        text = "\n".join(",".join([*row[:2], f'"{row[2]}"']) for row in rows)
        source.write_text(",".join(head) + "\n" + text + "\n", encoding="utf-8")
    else:
        with xlsxwriter.Workbook(source) as book:
            sheet = book.add_worksheet("Loans")
            for number, row in enumerate([head, *rows]):
                sheet.write_row(number, 0, row)
    set_key(monkeypatch)
    done = run_both(source, tmp_path, capfd)
    assert done.code == 0, done.stderr.splitlines()[-1]
    out = done.masked()
    assert done.columns["remarks"]["masking_action"] == "replace_found"
    in_text = out.get_column("remarks").str.extract(r"(MOB_[a-z2-7]{12})").to_list()
    assert in_text == out.get_column("mobile_no").to_list(), "one value, one token"
    assert done.columns["remarks"]["mask_stats"]["cells_redacted_odd_spelling"] == 0
    # The control: with the places forgotten, this very file loses some of its remarks.
    monkeypatch.setattr(mask_module.Written, "apart", lambda self, column: (column, pl.DataFrame()))
    again = run_both(source, tmp_path / "b", capfd)
    assert again.columns["remarks"]["mask_stats"]["cells_redacted_odd_spelling"] > 0


def test_a_text_mask_that_does_nothing_still_stops_the_run(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last guard stays one: a mask that says it wrote tokens and wrote nothing."""
    rows = [f"LN{n:06d},spoke to the customer today on {9000000000 + n}" for n in range(200)]
    source = tmp_path / "in.csv"
    source.write_text("loan_no,remarks\n" + "\n".join(rows) + "\n", encoding="utf-8")

    def does_nothing(frame: pl.DataFrame, name: str, spans: dict, *args: object) -> Masked:
        places = {row: [(span.start, span.end) for span in found] for row, found in spans.items()}
        return Masked(frame.get_column(name), written=places)

    monkeypatch.setattr(mask_module, "replace_found_column", does_nothing)
    set_key(monkeypatch)
    done = run_both(source, tmp_path, capfd)
    assert done.code == 1 and "[RESIDUAL_PII_FOUND]" in done.stderr.splitlines()[-1]
    assert not (done.out / "masked.csv").exists()


@pytest.mark.parametrize("leak", ["beside the token", "in the token's place"])
def test_the_last_scan_reads_a_column_with_token_places_by_itself(
    leak: str,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scan inside `_mask_one` hides a cell it finds an ID in, so it could cover for the
    last one. Here the ID comes in after it: only the scan of what would be written is left."""
    rows = [f"LN{n:06d},spoke to the customer today on {9000000000 + n}" for n in range(200)]
    source = tmp_path / "in.csv"
    source.write_text("loan_no,remarks\n" + "\n".join(rows) + "\n", encoding="utf-8")
    real, leaked = mask_module._mask_one, []

    def leaks_later(frame: pl.DataFrame, plan: ColumnPlan, *args: object) -> Masked | None:
        made = real(frame, plan, *args)
        if plan.name != "remarks":
            return made
        assert made is not None and len(made.written) == 200, "every cell has a token place"
        cells = made.series.to_list()
        start, end = made.written[7][0]
        if leak == "beside the token":
            cells[7] += " or 9000000007"
        else:
            cells[7] = cells[7][:start] + "9000000007".ljust(end - start) + cells[7][end:]
        leaked.append(cells[7])
        return Masked(pl.Series("remarks", cells), made.stats, made.written)

    monkeypatch.setattr(mask_module, "_mask_one", leaks_later)
    set_key(monkeypatch)
    done = run_both(source, tmp_path, capfd)
    assert len(leaked) == 1
    assert done.code == 1 and "[RESIDUAL_PII_FOUND]" in done.stderr.splitlines()[-1]
    assert not (done.out / "masked.csv").exists()
