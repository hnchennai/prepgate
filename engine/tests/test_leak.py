# SPDX-License-Identifier: Apache-2.0
"""Spec AC 4, criterion C of slice 2a-i: no cell value in any output or log of Inspect.

For every fixture of the generator's `ci` set: collect each data cell of 6 or more
characters, run a real Inspect through the CLI, and search every string and every
number the run wrote (profile, columns, run inputs, lineage, manifest, stdout, stderr)
for any of them. This catches a field that starts carrying values, not only the fields
we thought of.

Header text is file content too (fix round 1, B1). It is exempt from the search only
when the generator's own manifest says the header is a safe one. The text of a header
the generator planted as unsafe is searched for like a cell, and so is every cell of
the first record of a file with no header row.

Numbers (fix round 1, S2). The decimal text of every JSON number is searched for every
digit-only cell of 8 or more digits, with and without its leading zeros. A mobile
number written out as a JSON number is found that way. Byte sizes and row counts are
left out by key, and `SIZES_AND_ROW_COUNTS` names each one.

Slice 2a-ii: `findings.json` and the log line of the check step are searched like the
rest. The names of the checks are words of `config/checks/checks.yaml`. They are in
every `findings.json` whatever the file holds, so they are exempt, as whole strings
only. One of them, the name of STR-007, happens to hold two words that a collector also
types into a remark.

Slice 3a-1, decision 12: the cleared tier is switched on. PII detection now clears
columns, and a cleared column shows values on purpose: top values, minimum, maximum and
quantiles in `profile.json`, and three check details in `findings.json` (the outlier
median and spread, the latest date and its lag, the list of empty months). The test is
rebuilt around that, in three parts:
- No column the generator's MANIFEST marks as PII, a quasi-identifier or free text is in
  the cleared tier. A column beyond the header counts as one of those.
- Everything outside the cleared payloads is searched exactly as before, for every cell
  of every column, clean ones included. So a value of a clean column appears only in the
  cleared payload, and only when the engine cleared that column.
- The cleared payloads are searched for every value of every PII, quasi-identifier and
  free-text column, as text and as a JSON number, and for every date of such a column
  written out in ISO form (a date of birth typed 04/03/1961 would leak as 1961-03-04).
  A hit is excused only when the same text is also a cell of the cleared column itself:
  then it is that column's own value, and nothing can tell the two apart. Each such
  excuse is counted and printed.

Slice 3a-2, fix round 1 (S6): an Apply runs onto each Inspect, with keep and a typed
reason on one column. `findings_before.json` and `findings_after.json` are searched like
`findings.json`, with the same fences, and `columns.json`, lineage, the manifest, stdout
and stderr of Apply like the rest. The keep reason is in lineage and `columns.json`, so
it is searched there. A control types a cell of the file into a reason, and the search
finds it. The masked export and the dataset hold kept values by design; the Apply tests
search them by position and by value against the generator's manifest.

A limit, stated plainly: a six-digit PIN code written as a JSON number cannot be told
from a count or an amount, so the number search starts at 8 digits. What guards a PIN
column is the first part: it is never in the cleared tier.

What is not searched, and why:
- Header names the generator's manifest lists as safe. They may appear in the bundle
  (never in logs).
- 64-character digests, the run id and time stamps. A digest of the whole file is not
  a cell value, and a run of six hex digits would match six-digit cells by chance.
- JSON numbers under 8 digits. They are counts, shares and scores. A count can equal a
  short amount by chance, and a number that short pins nothing.
- Own-shape cells, in the string search only. A cell made only of the digit 9, the
  letter a and the punctuation the profile keeps, such as an amount of 9999.99, reads
  the same as its own shape. The profile lists shapes on purpose, behind the group-size
  guard, so that string in an output is a shape shared by at least ten distinct values
  and says nothing about which one a row holds. The exemption hides nothing else: a
  cell with any other digit or letter is searched, the same cell written as a JSON
  number is searched (a shape is never a number), and a column name or a log line that
  held such a cell would still be caught by the header and log checks below.
"""

import csv
import io
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest
import python_calamine

from helpers import REPO_CONFIG, read_manifest
from prepgate_engine import cli
from prepgate_engine.config import load_config
from prepgate_engine.settings import load_check_catalogue
from test_header_safety import DATA_LIKE_HEADERS, NAMES_FILE, squashed

MIN_CHARS = 6
MIN_DIGITS = 8
# JSON numbers that are a byte size or a row count. Only these keys are left out of the
# number search. Every other number in every output is searched.
SIZES_AND_ROW_COUNTS = {
    "size": "manifest.json: bytes of one bundle file",
    "size_bytes": "lineage.jsonl, file_loaded: bytes of the raw file",
    "raw_bytes": "profile.json: bytes of the raw file",
    "rows": "profile.json: data rows of a column",
    "data_rows": "profile.json and lineage.jsonl: data rows of the file",
    "rows_affected": "lineage.jsonl: rows an event covers",
}
CI_FILES = (
    "defects_2k.csv",
    "clean_small_utf8.csv",
    "clean_small_utf8_bom.csv",
    "clean_small_cp1252.csv",
    "clean_small_semicolon.csv",
    "messy_layout.xlsx",
    *(f"corpus_{number:02d}.csv" for number in range(1, 11)),
)
_NOT_SEARCHED = re.compile(
    r"[0-9a-f]{64}|[0-9a-f]{32}|\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(\+00:00)?"
)
# A lower-cased cell that reads the same as its shape: only 9, a and kept punctuation.
_OWN_SHAPE = re.compile(r"[9a \-/.,:@+()_#&'?]+")


def one_line(text: str) -> str:
    return " ".join(text.split()).lower()


def safe_headers(manifest: dict) -> set[str]:
    """Header names the generator says are safe to show, as the engine would show them."""
    unsafe = set(manifest["structure"]["unsafe_headers"])
    return {
        one_line(column["header"])
        for column in manifest["columns"]
        if column["position"] not in unsafe and column["header"].strip()
    }


def check_names() -> set[str]:
    """The names of the checks, as written in config. Fixed words, the same for every file."""
    catalogue = load_check_catalogue(load_config(REPO_CONFIG))
    return {entry.name.lower() for entry in catalogue.entries}


def unsafe_headers(manifest: dict) -> set[str]:
    unsafe = set(manifest["structure"]["unsafe_headers"])
    return {one_line(c["header"]) for c in manifest["columns"] if c["position"] in unsafe}


def cells_by_position(source: Path, manifest: dict) -> dict[int, set[str]]:
    """Every data cell, lower-cased and trimmed, by the 1-based position of its column.
    Read without the engine."""
    facts = manifest["file"]
    by_position: dict[int, set[str]] = {}
    if facts["format"] == "csv":
        text = source.read_bytes().decode("utf-8-sig" if facts["bom"] else facts["encoding"])
        records = list(csv.reader(io.StringIO(text, newline=""), delimiter=facts["delimiter"]))
        for record in records[facts["data_start_row"] - 1 :]:
            for position, cell in enumerate(record, start=1):
                by_position.setdefault(position, set()).add(cell.strip().lower())
    else:
        sheet = python_calamine.CalamineWorkbook.from_path(str(source)).get_sheet_by_name(
            facts["sheet"]
        )
        rows = sheet.to_python(skip_empty_area=False)[facts["data_start_row"] - 1 :]
        for row in rows:
            for position, cell in enumerate(row, start=1):
                found = by_position.setdefault(position, set())
                if isinstance(cell, float):
                    found.update({repr(cell), str(int(cell)) if cell.is_integer() else repr(cell)})
                elif cell != "":
                    text = cell if isinstance(cell, str) else cell.isoformat()
                    found.add(text.strip().lower())
    return by_position


def cell_values(source: Path, manifest: dict) -> set[str]:
    """Every data cell of 6 or more characters, lower-cased, and every unsafe header."""
    values = set().union(*cells_by_position(source, manifest).values())
    return searchable(values) - safe_headers(manifest) | searchable(unsafe_headers(manifest))


HIDDEN_KINDS = ("pii", "quasi", "free_text")
FENCED_CHECKS = ("OUT-001", "TIM-001", "TIM-003")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_NUMERIC_DATE = re.compile(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})")
_NAMED_DATE = re.compile(r"(\d{1,2})-([a-z]{3})-(\d{4}|\d{2})")


def iso_forms(cell: str) -> set[str]:
    """A date cell written out as ISO dates, day first, and every century a two-digit
    year could stand for. The cleared tier writes dates in ISO form."""
    numeric, named = _NUMERIC_DATE.fullmatch(cell), _NAMED_DATE.fullmatch(cell)
    if numeric:
        day, month, year = numeric.groups()
    elif named and named.group(2) in _MONTHS:
        day, month, year = named.group(1), str(_MONTHS.index(named.group(2)) + 1), named.group(3)
    else:
        return set()
    years = [year] if len(year) == 4 else ["19" + year, "20" + year]
    return {f"{y}-{int(month):02d}-{int(day):02d}" for y in years}


def hidden_positions(manifest: dict, width: int) -> set[int]:
    """Columns that must never be shown: PII, quasi-identifiers, free text, and any
    column beyond the ones the manifest describes."""
    truth = {column["position"]: column["truth"]["kind"] for column in manifest["columns"]}
    return {
        position for position in range(1, width + 1) if truth.get(position, "pii") in HIDDEN_KINDS
    }


def cleared_payloads(texts: dict[str, str]) -> tuple[dict[str, str], dict[int, list[str]]]:
    """Split the outputs: what the cleared tier wrote on purpose, by column position, and
    everything else. The payloads are cut out of the documents, so the rest holds none."""
    profile = json.loads(texts["profile.json"])
    findings = json.loads(texts["findings.json"])
    payloads: dict[int, list[str]] = {}
    position_of = {column["name"]: column["position"] for column in profile["columns"]}
    for column in profile["columns"]:
        if column["tier"] == "cleared":
            payloads.setdefault(column["position"], []).append(json.dumps(column.pop("values")))
    for item in findings["findings"]:
        if item["check_id"] in FENCED_CHECKS and item["detail"]:
            detail = json.dumps(item["detail"])
            item["detail"] = {}
            for name in item["columns"]:
                payloads.setdefault(position_of[name], []).append(detail)
    rest = dict(texts)
    rest["profile.json"], rest["findings.json"] = json.dumps(profile), json.dumps(findings)
    return rest, payloads


def payload_leaks(
    payload: str, hidden_values: set[str], own_values: set[str]
) -> tuple[list[tuple[str, int]], int]:
    """Values of hidden columns found in one cleared payload, as text or as a number, and
    how many hits were excused because the cleared column holds the same cell itself."""
    hits = leaks(hidden_values, {"payload.json": payload}, set())
    own = own_values | set().union(*(iso_forms(cell) for cell in own_values))
    own_digits = digit_cells(own_values)
    strings = output_strings({"payload.json": payload})["payload.json"]
    numbers = [number_text(n) for _, n in output_numbers({"payload.json": payload})["payload.json"]]
    excused = sum(bool(windows(text, MIN_CHARS) & hidden_values & own) for text in strings) + sum(
        bool(windows(text, MIN_DIGITS) & digit_cells(hidden_values) & own_digits)
        for text in numbers
    )
    real = leaks(hidden_values - own, {"payload.json": payload}, set())
    digits_real = digit_cells(hidden_values) - own_digits
    real = [hit for hit in real if "(number)" not in hit[0]]
    for text in numbers:
        real.extend(
            ("payload.json (number)", len(f)) for f in windows(text, MIN_DIGITS) & digits_real
        )
    assert len(real) <= len(hits)
    return real, excused


@dataclass
class Audit:
    hidden_cleared: list[int]
    rest_hits: list[tuple[str, int]]
    payload_hits: list[tuple[int, str, int]]
    excused: int
    cleared: int


def audit(source: Path, manifest: dict, texts: dict[str, str], allowed: set[str]) -> Audit:
    """The three parts of the rebuilt leak test, for one run."""
    by_position = cells_by_position(source, manifest)
    profile = json.loads(texts["profile.json"])
    hidden = hidden_positions(manifest, len(profile["columns"]))
    cleared = {c["position"] for c in profile["columns"] if c["tier"] == "cleared"}
    columns = json.loads(texts["columns.json"])
    assert cleared == {m["position"] for m in columns.values() if m["pii_cleared"]}
    rest, payloads = cleared_payloads(texts)
    assert set(payloads) <= cleared, "a payload was written for a column that is not cleared"
    facts = manifest["file"]
    values = cell_values(source, manifest)
    rest_hits = leaks(values - {facts["as_of_date"]}, rest, allowed)
    hidden_values: set[str] = set()
    for position in hidden:
        cells = by_position.get(position, set())
        hidden_values |= cells | set().union(*(iso_forms(cell) for cell in cells))
    hidden_values = searchable(hidden_values) - {facts["as_of_date"]}
    payload_hits: list[tuple[int, str, int]] = []
    excused = 0
    for position, documents in sorted(payloads.items()):
        for document in documents:
            # A hidden column has no values of its own to excuse: all of them are the leak.
            own_cells = set() if position in hidden else by_position.get(position, set())
            found, own = payload_leaks(document, hidden_values, own_cells)
            payload_hits.extend((position, where, size) for where, size in found)
            excused += own
    return Audit(sorted(hidden & cleared), rest_hits, payload_hits, excused, len(cleared))


def searchable(values: set[str]) -> set[str]:
    long_enough = {value for value in values if len(value) >= MIN_CHARS}
    return {value for value in long_enough if not _OWN_SHAPE.fullmatch(value)}


def digit_cells(values: set[str]) -> set[str]:
    """Digit-only cells of 8 or more digits, as written and without leading zeros."""
    digits = {value for value in values if value.isdigit()}
    digits |= {value.lstrip("0") for value in digits}
    return {value for value in digits if len(value) >= MIN_DIGITS}


def numbers_in(node: object, key: str | None = None) -> list[tuple[str | None, int | float]]:
    """Every number of a JSON document, with the key it sits under."""
    if isinstance(node, bool):
        return []
    if isinstance(node, int | float):
        return [(key, node)]
    if isinstance(node, dict):
        return [found for name, value in node.items() for found in numbers_in(value, name)]
    if isinstance(node, list):
        return [found for value in node for found in numbers_in(value, key)]
    return []


def number_text(value: int | float) -> str:
    """The number written out in full, with no exponent."""
    return format(Decimal(repr(value)), "f").lstrip("-")


def strings_in(node: object) -> list[str]:
    """Every string of a JSON document: keys and values alike."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [text for key, value in node.items() for text in (key, *strings_in(value))]
    if isinstance(node, list):
        return [text for value in node for text in strings_in(value)]
    return []


def output_strings(texts: dict[str, str]) -> dict[str, set[str]]:
    """The strings each output holds. A line that is not JSON counts as one string."""
    found: dict[str, set[str]] = {}
    for where, text in texts.items():
        strings: set[str] = set()
        if where.endswith(".json"):
            strings.update(strings_in(json.loads(text)))
        else:
            for line in text.splitlines():
                try:
                    strings.update(strings_in(json.loads(line)))
                except ValueError:
                    strings.add(line)
        found[where] = {s.lower() for s in strings if not _NOT_SEARCHED.fullmatch(s)}
    return found


def output_numbers(texts: dict[str, str]) -> dict[str, list[tuple[str | None, int | float]]]:
    """The JSON numbers each output holds. A line that is not JSON holds none."""
    found: dict[str, list[tuple[str | None, int | float]]] = {}
    for where, text in texts.items():
        documents = [text] if where.endswith(".json") else text.splitlines()
        numbers: list[tuple[str | None, int | float]] = []
        for document in documents:
            try:
                numbers.extend(numbers_in(json.loads(document)))
            except ValueError:
                continue
        found[where] = numbers
    return found


def windows(text: str, shortest: int) -> set[str]:
    return {
        text[start:end]
        for start in range(len(text) - shortest + 1)
        for end in range(start + shortest, len(text) + 1)
    }


def leaks(values: set[str], texts: dict[str, str], allowed: set[str]) -> list[tuple[str, int]]:
    """(where, length of the leaked value) for every cell value found inside an output
    string, and for every digit-only cell found inside the text of an output number."""
    hits: list[tuple[str, int]] = []
    for where, strings in output_strings(texts).items():
        for text in strings - allowed:
            hits.extend((where, len(found)) for found in windows(text, MIN_CHARS) & values)
    digits = digit_cells(values)
    for where, numbers in output_numbers(texts).items():
        for key, number in numbers:
            if key in SIZES_AND_ROW_COUNTS:
                continue
            found_digits = windows(number_text(number), MIN_DIGITS) & digits
            hits.extend((where + " (number)", len(found)) for found in found_digits)
    return hits


def test_the_search_finds_a_planted_value_whole_or_inside_a_longer_string() -> None:
    """The harness itself. A leak test that cannot fail proves nothing."""
    values = {"asha rao", "9000000001"}
    clean = {"profile.json": '{"rows": 9000000001, "name": "loan_id"}', "stderr": '{"rows": 3}'}
    assert leaks(values, clean, set()) == []
    for where, text in (
        ("profile.json", '{"top": [{"value": "Asha Rao"}]}'),
        ("columns.json", '{"Asha Rao": {"type": "text"}}'),
        ("lineage.jsonl", '{"parameters": {"sample": "seen 9000000001 twice"}}'),
        ("stderr", "prepgate-engine: failed: could not parse `Asha Rao`"),
        ("findings.json", '{"findings": [{"detail": {"most_common": "Asha Rao"}}]}'),
        ("findings.json", '{"findings": [{"column": "asha rao", "columns": ["asha rao"]}]}'),
        ("stderr", '{"event": "findings_written", "check_id": "Asha Rao"}'),
    ):
        assert leaks(values, {where: text}, set()), where
    assert leaks(values, {"columns.json": '{"Asha Rao": {}}'}, {"asha rao"}) == []
    assert _OWN_SHAPE.fullmatch("9999.99") and not _OWN_SHAPE.fullmatch("9999.98")


def test_the_search_finds_a_cell_written_out_as_a_json_number() -> None:
    """Fix round 1, S2. A mutant that wrote a cell's digits as a number passed before."""
    values = {"9000000001", "000412345678", "99999999", "asha rao"}
    for where, text in (
        ("profile.json", '{"columns": [{"values": {"max": 9000000001}}]}'),
        ("profile.json", '{"columns": [{"values": {"max": 9000000001.0}}]}'),
        ("profile.json", '{"top": [412345678]}'),  # the cell without its leading zeros
        ("profile.json", '{"sum": 19000000001}'),  # inside a longer number
        ("profile.json", '{"shape_like": 99999999}'),  # an own-shape cell, as a number
        ("lineage.jsonl", '{"parameters": {"sample": 9000000001}}'),
        ("findings.json", '{"findings": [{"detail": {"largest": 9000000001}}]}'),
        ("findings.json", '{"findings": [{"sample_rows": [3, 9000000001]}]}'),
        ("stdout", '{"status": "ok", "seen": -9000000001}'),
        ("stderr", '{"event": "step_failed", "value": 9.000000001e9}'),
    ):
        found = leaks(values, {where: text}, set())
        assert [place for place, _ in found] == [where + " (number)"], text
    # Sizes and row counts are skipped by key, and only by those keys.
    for key in SIZES_AND_ROW_COUNTS:
        assert leaks(values, {"profile.json": json.dumps({"file": {key: 9000000001}})}, set()) == []
    assert leaks(values, {"profile.json": '{"distinct_count": 9000000001}'}, set())
    # A number under 8 digits is a count or a score, and true and false are not numbers.
    assert leaks({"1234567"}, {"profile.json": '{"n": 1234567, "ok": true}'}, set()) == []
    assert number_text(1.5e-7) == "0.00000015" and number_text(-12) == "12"


def run_inspect(
    source: Path, manifest: dict, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> dict[str, str]:
    """A real Inspect through the CLI. Every file it wrote, and what it printed."""
    facts = manifest["file"]
    name = source.name
    (tmp_path / "in").mkdir(parents=True)
    (tmp_path / "in" / name).write_bytes(source.read_bytes())
    arguments = [
        "run",
        *("--input", str(tmp_path / "in" / name)),
        *("--out", str(tmp_path / "out")),
        *("--config", str(REPO_CONFIG)),
        *("--phase", "inspect"),
        *("--workspace", "ws-leak"),
        *("--as-of", facts["as_of_date"]),
    ]
    if facts["sheet"]:
        arguments += ["--sheet", facts["sheet"]]
    if facts["outcome"]:
        arguments += ["--outcome", facts["outcome"]["column"]]
        arguments += ["--outcome-meaning", facts["outcome"]["meaning"]]
    assert cli.main(arguments) == 0
    captured = capfd.readouterr()
    texts = {path.name: path.read_text() for path in sorted((tmp_path / "out").iterdir())}
    assert sorted(texts) == [
        "columns.json",
        "findings.json",
        "lineage.jsonl",
        "manifest.json",
        "profile.json",
        "run_inputs.json",
    ]
    texts["stdout"], texts["stderr"] = captured.out, captured.err
    return texts


@pytest.mark.parametrize("name", CI_FILES)
def test_profile_no_cell_value_string_appears_in_any_output(
    ci_dir: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str], name: str
) -> None:
    source = ci_dir / name
    manifest = read_manifest(source)
    facts = manifest["file"]
    values = cell_values(source, manifest)
    assert len(values) > 1000, "the fixture gives the search something to look for"
    texts = run_inspect(source, manifest, tmp_path, capfd)
    # A header the generator lists as safe is metadata. One it planted as unsafe is not,
    # and neither is anything else the engine shows as a name. The as-of date and the
    # sheet name were typed by the caller.
    columns = json.loads(texts["columns.json"])
    allowed = safe_headers(manifest) | {facts["as_of_date"], (facts["sheet"] or "").lower()}
    # The checks ran, and their findings are in the search. Their names are config text.
    findings = json.loads(texts["findings.json"])["findings"]
    assert sum(item["status"] == "ok" for item in findings) > 100
    assert '"event": "findings_written"' in texts["stderr"]
    assert '"event": "pii_detected"' in texts["stderr"]
    allowed |= check_names()
    result = audit(source, manifest, texts, allowed)
    print(
        f"MEASURED leak {name}: {result.cleared} columns in the cleared tier, "
        f"{result.excused} own-value excuse(s)"
    )
    assert result.hidden_cleared == [], "a PII, quasi-identifier or free-text column is shown"
    found = result.rest_hits
    assert found == [], f"{len(found)} cell value(s) found outside the cleared tier of {name}"
    shown = result.payload_hits
    assert shown == [], f"{len(shown)} value(s) of hidden columns in the cleared tier of {name}"
    if not name.startswith("corpus_"):
        # The corpus tapes are nearly all PII columns. The loan tapes have many clean ones.
        # Fix round 1: only columns with a role of the allow-list are cleared now, so the
        # bound fell from 20. The loan tapes clear 15 to 17.
        assert result.cleared >= 12, "the cleared tier is on, so the search looked at values"

    # Every name the engine shows is a safe header, its numbered copy, or a position name.
    profile = json.loads(texts["profile.json"])
    for column in profile["columns"]:
        shown = column["name"].lower()
        if column["header_shown"]:
            assert re.sub(r"__\d+$", "", shown) in safe_headers(manifest), column["position"]
        else:
            assert shown == f"column_{column['position']:03d}"
    for position in manifest["structure"]["unsafe_headers"]:
        assert profile["columns"][position - 1]["header_shown"] is False

    # Logs never name a column, not even a safe one.
    logged = output_strings({"stderr": texts["stderr"]})["stderr"]
    assert not logged & {column.lower() for column in columns if len(column) >= 4}


def inspect(tmp_path: Path, capfd: pytest.CaptureFixture[str], data: bytes) -> tuple[int, dict]:
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "tape.csv").write_bytes(data)
    code = cli.main(
        [
            "run",
            *("--input", str(tmp_path / "in" / "tape.csv")),
            *("--out", str(tmp_path / "out")),
            *("--config", str(REPO_CONFIG)),
            *("--phase", "inspect", "--workspace", "ws-leak", "--as-of", "2026-10-31"),
        ]
    )
    captured = capfd.readouterr()
    out = tmp_path / "out"
    texts = {path.name: path.read_text() for path in sorted(out.iterdir())} if out.exists() else {}
    texts["stdout"], texts["stderr"] = captured.out, captured.err
    return code, texts


@pytest.mark.parametrize("case", sorted(DATA_LIKE_HEADERS))
def test_a_data_like_header_cell_is_searched_for_like_any_cell_and_is_found_nowhere(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], case: str
) -> None:
    """Fix round 1, B1. Header text is not exempt when the header is unsafe."""
    text, needle = DATA_LIKE_HEADERS[case]
    safe = ["loan_id", "sanction_amount", "branch", "status"]
    headers = [*safe[:2], text, *safe[2:]]
    lines = [",".join(f'"{header}"' for header in headers)]
    lines += [f"L-{n:05d},{1000 + n},X{n:05d}Y,B{n % 7},open" for n in range(1, 151)]
    code, texts = inspect(tmp_path, capfd, ("\n".join(lines) + "\n").encode("utf-8"))
    assert code == 0
    names = [column["name"] for column in json.loads(texts["profile.json"])["columns"]]
    assert names == [*safe[:2], "column_003", *safe[2:]]
    assert sorted(json.loads(texts["columns.json"])) == sorted(names)
    every_string = " ".join(s for strings in output_strings(texts).values() for s in strings)
    assert text.lower() not in every_string
    assert needle not in squashed(every_string)
    assert leaks({text.lower(), needle}, texts, set(safe)) == []


def test_a_file_with_no_header_row_is_refused_and_its_first_record_is_found_nowhere(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Fix round 1, B1. The names file of the security review, with nothing exempt."""
    code, texts = inspect(tmp_path, capfd, NAMES_FILE * 50)
    assert code == 1
    assert sorted(texts) == ["stderr", "stdout"], "nothing was stored"
    records = csv.reader(io.StringIO(NAMES_FILE.decode("ascii")))
    cells = {cell.lower() for record in records for cell in record}
    words = {word for cell in cells for word in cell.split()}
    every_string = " ".join(s for strings in output_strings(texts).values() for s in strings)
    assert not [word for word in words if word in every_string]
    assert leaks({cell for cell in cells if len(cell) >= MIN_CHARS}, texts, set()) == []


# --- slice 3a-1, criterion F: the rebuilt test catches a PII value in the cleared tier ---


def test_the_payload_search_finds_a_hidden_value_as_text_as_a_number_and_as_an_iso_date() -> None:
    """The harness itself."""
    hidden = searchable({"asha rao", "9000000001", "000412345678"} | iso_forms("04/03/1961"))
    own = {"home loan", "250000", "9000000001"}
    clean = '{"top_values": [{"value": "Home Loan", "count": 40}], "numeric": {"max": 250000.0}}'
    assert payload_leaks(clean, hidden, own) == ([], 0)
    for payload, kind in (
        ('{"top_values": [{"value": "Asha Rao", "count": 12}]}', "payload.json"),
        ('{"numeric": {"min": 412345678.0, "max": 5}}', "payload.json (number)"),
        ('{"numeric": {"max": 412345678}}', "payload.json (number)"),
        ('{"dates": {"min": "1961-03-04", "max": "2026-01-01"}}', "payload.json"),
        ('{"median_amount_rounded": 412345678}', "payload.json (number)"),
    ):
        found, excused = payload_leaks(payload, hidden, {"home loan"})
        assert [where for where, _ in found] == [kind] and excused == 0, payload
    # The same cell in the cleared column itself: its own value, excused and counted.
    assert payload_leaks('{"numeric": {"max": 9000000001}}', hidden, own) == ([], 1)
    assert iso_forms("4-mar-61") == {"1961-03-04", "2061-03-04"} and iso_forms("asha") == set()


def test_cleared_payloads_are_cut_out_of_the_rest() -> None:
    texts = {
        "profile.json": json.dumps(
            {
                "columns": [
                    {"name": "a", "position": 1, "tier": "cleared", "values": {"top": ["x"]}},
                    {"name": "b", "position": 2, "tier": "value_free"},
                ]
            }
        ),
        "findings.json": json.dumps(
            {
                "findings": [
                    {"check_id": "TIM-001", "columns": ["a"], "detail": {"lag_days": 3}},
                    {
                        "check_id": "VAL-010",
                        "columns": ["b"],
                        "detail": {"possible_fraction": True},
                    },
                ]
            }
        ),
    }
    rest, payloads = cleared_payloads(texts)
    assert payloads == {1: ['{"top": ["x"]}', '{"lag_days": 3}']}
    assert "values" not in rest["profile.json"] and "lag_days" not in rest["findings.json"]
    assert "possible_fraction" in rest["findings.json"]


def test_control_a_run_that_clears_every_column_is_caught_as_text(
    ci_dir: Path,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Criterion F, end to end. The clearing rule is broken on purpose: every column that
    is not scanned as text comes out cleared. The audit must see the cleared flags and the
    values, here a date of birth in ISO form and a gender word."""
    from prepgate_engine.pii import step

    real = step.classify

    def clears_everything(column: object, recognisers: object) -> object:
        decision = real(column, recognisers)  # type: ignore[arg-type]
        decision.cleared = True
        return decision

    monkeypatch.setattr(step, "classify", clears_everything)
    source = ci_dir / "corpus_08.csv"
    manifest = read_manifest(source)
    texts = run_inspect(source, manifest, tmp_path, capfd)
    allowed = safe_headers(manifest) | {manifest["file"]["as_of_date"]} | check_names()
    result = audit(source, manifest, texts, allowed)
    assert len(result.hidden_cleared) > 15
    assert {where for _, where, _ in result.payload_hits} == {"payload.json"}
    # A top value of a hidden column. Fix round 1, B4: the cleared tier writes months and
    # no day, so the dates of birth this control used to find in ISO form are not there
    # to be found any more. The first catch, the cleared flags above, is unchanged.
    assert len(result.payload_hits) >= 1, "values of hidden columns were found as text"
    assert result.rest_hits == [], "outside the cleared tier nothing changed"


def test_control_a_cleared_mobile_column_is_caught_as_a_json_number(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion F, the number half, end to end. Twenty made-up mobile numbers repeat down
    a column, so it reads as whole numbers. Cleared by a broken rule, its minimum and
    maximum are mobile numbers written as JSON numbers. No fixture of the `ci` set has a
    hidden column that would show a number of 8 or more digits, so this one is built here."""
    from prepgate_engine.pii import step

    numbers = [str(9000000100 + 37 * n) for n in range(20)]
    lines = ["loan_id,mobile_no,sanctioned_amount"]
    lines += [f"L{n:05d},{numbers[n % 20]},{(n % 9 + 1) * 25000}" for n in range(300)]
    source = tmp_path / "made" / "tape.csv"
    source.parent.mkdir()
    source.write_text("\n".join(lines) + "\n", encoding="utf-8")
    manifest = {
        "file": {
            "format": "csv",
            "bom": False,
            "encoding": "utf-8",
            "delimiter": ",",
            "data_start_row": 2,
            "as_of_date": "2026-10-31",
            "sheet": None,
            "outcome": None,
        },
        "structure": {"unsafe_headers": []},
        "columns": [
            {"position": 1, "header": "loan_id", "truth": {"kind": "clean"}},
            {"position": 2, "header": "mobile_no", "truth": {"kind": "pii", "class": "mobile"}},
            {"position": 3, "header": "sanctioned_amount", "truth": {"kind": "clean"}},
        ],
    }
    allowed = safe_headers(manifest) | {"2026-10-31"} | check_names()

    honest = audit(source, manifest, run_inspect(source, manifest, tmp_path / "a", capfd), allowed)
    assert (honest.hidden_cleared, honest.rest_hits, honest.payload_hits) == ([], [], [])
    assert honest.cleared == 1

    real = step.classify

    def clears_everything(column: object, recognisers: object) -> object:
        decision = real(column, recognisers)  # type: ignore[arg-type]
        decision.cleared = True
        return decision

    monkeypatch.setattr(step, "classify", clears_everything)
    texts_of_b = run_inspect(source, manifest, tmp_path / "b", capfd)
    broken = audit(source, manifest, texts_of_b, allowed)
    assert broken.hidden_cleared == [2], "the audit sees the cleared flag of a PII column"
    # Fix round 1, B4. This control used to find the minimum and the maximum of the
    # mobile column as JSON numbers. The cleared tier no longer writes either, and what
    # it writes has two significant figures, so even with the rule broken no mobile
    # number is in the payload. The number search itself is held by the harness tests
    # above (`test_the_payload_search_finds_a_hidden_value_...`).
    assert broken.payload_hits == []
    values = json.loads(texts_of_b["profile.json"])["columns"][1]["values"]["numeric"]
    assert set(values) == {"quantiles"}, "fix round 2, R2: no mean either"


# --- slice 3a-2, fix round 1, S6: the search covers what Apply writes ---

# A reason a person types for keeping a column. It goes to lineage and to `columns.json`,
# so the search reads it there with everything else.
KEEP_REASON = "Kept after review by the data team"
APPLY_SEARCHED = (
    "columns.json",
    "findings_before.json",
    "findings_after.json",
    "lineage.jsonl",
    "manifest.json",
    # Slice 4a: readiness per use case.
    "scores.json",
)


# --- slice 5a: the evidence pack is searched too (criterion E) ---

PACK_NAME = "evidence_pack.pdf"
# Digests and the run id are not data. A run of hex digits would match short cells.
_PACK_NOT_SEARCHED = re.compile(r"[0-9a-f]{64}|[0-9a-f]{32}")


def pack_text(out: Path, exempt: set[str]) -> str:
    """The text of the pack as one line, lower case, with digests, the run id and every
    exempt string (safe headers, check names, the keep reason) cut out. A PDF breaks a
    name across lines and prints a header inside a longer line, so the text is folded to
    one line first and the exempt strings are cut out as substrings."""
    from pack_helpers import one_line, pages

    text = one_line(" ".join(pages((out / PACK_NAME).read_bytes()))).lower()
    text = _PACK_NOT_SEARCHED.sub(" ", text)
    for item in sorted(exempt, key=len, reverse=True):
        if item:
            text = text.replace(one_line(item).lower(), " ")
    return text


_PLAIN_NUMBER = re.compile(r"[0-9.,\-]+")


def pack_values(source: Path, manifest: dict) -> tuple[set[str], set[str]]:
    """What must never be in the pack, as (strings, hidden numbers). The pack prints no
    cell of any column by construction: it reads no data file.

    Strings, searched anywhere in the text: every cell of a hidden column (PII, quasi-
    identifier, free text) with its ISO date forms, and every cell of any column that
    holds a digit, but not a plain number of fewer than 8 digits.

    Hidden numbers (fix round 1, S8): a plain number of 6 or 7 digits from a hidden
    column, such as a PIN code (D21). Searched with number boundaries: not inside a
    longer run of digits, and not after a decimal point or a grouping comma, so that a
    share such as 0.600041 or a count such as 6,00,041 is not taken for one.

    Two limits, stated plainly:
    - A cell of a clean column made of letters only (a status such as `Closed`) is not
      searched: the pack's own words can equal it.
    - A plain number of fewer than 8 digits from a clean column is not searched, the
      rule the JSON number search has used since slice 2a-i. The pack prints counts,
      shares and scores, and a share such as 0.988000 holds an amount such as 988000 by
      chance. A number that short pins nothing about a clean column."""
    by_position = cells_by_position(source, manifest)
    hidden = hidden_positions(manifest, max(by_position))
    values: set[str] = set()
    hidden_numbers: set[str] = set()
    for position, cells in by_position.items():
        if position in hidden:
            values |= cells | set().union(*(iso_forms(cell) for cell in cells))
            hidden_numbers |= {cell for cell in cells if cell.isdigit() and len(cell) >= 6}
        else:
            values |= {cell for cell in cells if any(char.isdigit() for char in cell)}
    short_numbers = {
        cell
        for cell in values
        if _PLAIN_NUMBER.fullmatch(cell) and sum(char.isdigit() for char in cell) < MIN_DIGITS
    }
    strings = searchable(values - short_numbers) - {manifest["file"]["as_of_date"]}
    return strings, {cell for cell in hidden_numbers if len(cell) < MIN_DIGITS}


def pack_leaks(source: Path, manifest: dict, out: Path, exempt: set[str]) -> list:
    """(where, length) for every searched cell found in the pack's text."""
    from pack_helpers import one_line

    text = pack_text(out, exempt)
    strings, numbers = pack_values(source, manifest)
    found = {one_line(value) for value in strings}
    hits = [(PACK_NAME, len(value)) for value in sorted(found) if value and value in text]
    hits += [(PACK_NAME, len(number)) for number in sorted(numbers) if number_found(number, text)]
    return hits


def number_found(number: str, text: str) -> bool:
    """The number as a number of its own: not inside a longer run of digits, and not after
    a point or a comma that follows a digit (a decimal point or a grouping comma). A comma
    after a word, as in `pune,411001`, does not hide it (fix round 2, R3)."""
    boundary = r"(?<![0-9])(?<![0-9][.,])"
    return re.search(boundary + re.escape(number) + r"(?![0-9])", text) is not None


def run_apply(
    source: Path,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    reason: str = KEEP_REASON,
) -> dict[str, str]:
    """A real Apply onto the Inspect of `run_inspect`, with keep and a typed reason on the
    first column that has a class. The masked export and the dataset hold kept values by
    design and are searched by the Apply tests. Everything else Apply wrote is here."""
    out = tmp_path / "out"
    columns = json.loads((out / "columns.json").read_text())
    named = sorted(
        (meta["position"], name) for name, meta in columns.items() if meta["pii_class"] is not None
    )
    assert named, "the fixture has a column with a class to keep"
    columns[named[0][1]].update(masking_action="keep", keep_reason=reason)
    reviewed = tmp_path / "reviewed.json"
    reviewed.write_text(json.dumps(columns), encoding="utf-8")
    arguments = [
        "run",
        *("--input", str(tmp_path / "in" / source.name)),
        *("--out", str(out)),
        *("--config", str(REPO_CONFIG)),
        *("--phase", "apply", "--workspace", "ws-leak", "--columns", str(reviewed)),
    ]
    code = cli.main(arguments)
    captured = capfd.readouterr()
    assert code == 0, captured.err.splitlines()[-1]
    texts = {name: (out / name).read_text() for name in APPLY_SEARCHED}
    texts["stdout"], texts["stderr"] = captured.out, captured.err
    return texts


def audit_apply(
    source: Path, manifest: dict, inspected: dict[str, str], applied: dict[str, str]
) -> list[Audit]:
    """The three parts of the audit, once per findings file of Apply. The cleared payloads
    of each are fenced by the profile Inspect wrote, as for `findings.json`."""
    allowed = (
        safe_headers(manifest)
        | {manifest["file"]["as_of_date"], (manifest["file"]["sheet"] or "").lower()}
        | check_names()
    )
    results = []
    for findings in ("findings_before.json", "findings_after.json"):
        texts = {key: text for key, text in applied.items() if not key.startswith("findings")}
        texts.update(
            {"profile.json": inspected["profile.json"], "findings.json": applied[findings]}
        )
        results.append(audit(source, manifest, texts, allowed))
    return results


@pytest.mark.parametrize("name", CI_FILES)
def test_apply_no_cell_value_is_in_its_findings_lineage_columns_or_keep_reasons(
    ci_dir: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str], name: str
) -> None:
    source = ci_dir / name
    manifest = read_manifest(source)
    inspected = run_inspect(source, manifest, tmp_path, capfd)
    applied = run_apply(source, tmp_path, capfd)
    for findings in ("findings_before.json", "findings_after.json"):
        items = json.loads(applied[findings])["findings"]
        assert sum(item["status"] == "ok" for item in items) > 100, findings
    assert KEEP_REASON in applied["columns.json"] and KEEP_REASON in applied["lineage.jsonl"]
    for result in audit_apply(source, manifest, inspected, applied):
        assert result.hidden_cleared == [], "a PII, quasi-identifier or free-text column is shown"
        assert result.rest_hits == [], f"{len(result.rest_hits)} cell value(s) in Apply's output"
        assert result.payload_hits == [], f"{len(result.payload_hits)} hidden value(s) shown"
    # Slice 5a, criterion E: the evidence pack holds no cell value either.
    exempt = safe_headers(manifest) | check_names() | {KEEP_REASON.lower()}
    assert pack_leaks(source, manifest, tmp_path / "out", exempt) == []


def test_control_a_keep_reason_that_holds_a_cell_value_is_caught(
    ci_dir: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """The control of the test above. A person types a cell of the file into a keep
    reason. It holds no ID pattern, so the engine takes it, and the search finds it in
    `columns.json` and in lineage."""
    source = ci_dir / "defects_2k.csv"
    manifest = read_manifest(source)
    by_position = cells_by_position(source, manifest)
    clean = [c["position"] for c in manifest["columns"] if c["truth"]["kind"] == "clean"]
    typed = next(
        cell
        for position in clean
        for cell in sorted(by_position[position])
        if 6 <= len(cell) <= 20
        and re.fullmatch(r"[a-z][a-z0-9 \-]+", cell)
        and not re.search(r"[0-9]{6}", cell)
        and cell not in safe_headers(manifest)
    )
    inspected = run_inspect(source, manifest, tmp_path, capfd)
    applied = run_apply(source, tmp_path, capfd, reason=f"Same as {typed}, checked")
    found = {
        where
        for result in audit_apply(source, manifest, inspected, applied)
        for where, _ in result.rest_hits
    }
    assert {"columns.json", "lineage.jsonl"} <= found


# --- slice 4a: scores.json is searched with everything else Apply writes ---


def test_control_a_cell_value_in_scores_json_is_caught(
    ci_dir: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control for criterion H of slice 4a. A broken scorer writes a cell of the file
    into scores.json. The search over Apply's outputs finds it there."""
    from prepgate_engine.readiness import score

    source = ci_dir / "defects_2k.csv"
    manifest = read_manifest(source)
    by_position = cells_by_position(source, manifest)
    clean = [c["position"] for c in manifest["columns"] if c["truth"]["kind"] == "clean"]
    typed = next(
        cell
        for position in clean
        for cell in sorted(by_position[position])
        if 6 <= len(cell) <= 20
        and re.fullmatch(r"[a-z][a-z0-9 \-]+", cell)
        and not re.search(r"[0-9]{6}", cell)
        and cell not in safe_headers(manifest)
    )
    inspected = run_inspect(source, manifest, tmp_path, capfd)
    monkeypatch.setattr(score, "WHAT_THIS_IS", typed)
    applied = run_apply(source, tmp_path, capfd)
    found = {
        where
        for result in audit_apply(source, manifest, inspected, applied)
        for where, _ in result.rest_hits
    }
    assert found == {"scores.json"}


def test_control_a_cell_value_drawn_into_the_pack_is_caught(
    ci_dir: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control for criterion E of slice 5a. A broken pack prints a cell of a hidden
    column on its cover. The search over the pack's text finds it."""
    from prepgate_engine.pack import build

    source = ci_dir / "defects_2k.csv"
    manifest = read_manifest(source)
    by_position = cells_by_position(source, manifest)
    hidden = hidden_positions(manifest, max(by_position))
    typed = next(
        cell
        for position in sorted(hidden)
        for cell in sorted(by_position.get(position, set()))
        if cell in pack_values(source, manifest)[0] and 8 <= len(cell) <= 30
    )
    run_inspect(source, manifest, tmp_path, capfd)
    monkeypatch.setattr(build, "TITLE", "Evidence pack " + typed)
    run_apply(source, tmp_path, capfd)
    exempt = safe_headers(manifest) | check_names() | {KEEP_REASON.lower()}
    found = pack_leaks(source, manifest, tmp_path / "out", exempt)
    assert {where for where, _ in found} == {PACK_NAME}


def test_s8_control_a_pin_code_drawn_into_the_pack_is_caught(
    ci_dir: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix round 1 of slice 5a, S8. A six-digit PIN code of a quasi-identifier column (D21)
    is printed on the cover by a broken pack. The search over the pack finds it."""
    from prepgate_engine.pack import build

    source = ci_dir / "defects_2k.csv"
    manifest = read_manifest(source)
    by_position = cells_by_position(source, manifest)
    pin = next(c["position"] for c in manifest["columns"] if c["truth"].get("class") == "pin_code")
    typed = sorted(cell for cell in by_position[pin] if re.fullmatch(r"[1-9][0-9]{5}", cell))[0]
    run_inspect(source, manifest, tmp_path, capfd)
    monkeypatch.setattr(build, "TITLE", "Evidence pack, branch " + typed)
    run_apply(source, tmp_path, capfd)
    exempt = safe_headers(manifest) | check_names() | {KEEP_REASON.lower()}
    assert pack_leaks(source, manifest, tmp_path / "out", exempt) == [(PACK_NAME, 6)]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("branch pune,411001 opened", True),
        ("pin 411001.", True),
        ("(411001)", True),
        ("share 0.411001 of rows", False),
        ("count 1,411001", False),
        ("run 94110012", False),
        ("hash a411001b", True),
    ],
)
def test_r3_a_hidden_number_is_found_after_a_comma_that_is_not_between_digits(
    text: str, found: bool
) -> None:
    assert number_found("411001", text) is found


# --- Slice 0b-1: Inspect through the local HTTP API ---


@pytest.mark.parametrize("name", ["defects_2k.csv", "messy_layout.xlsx"])
def test_inspect_through_the_http_api_puts_no_cell_value_in_a_response_job_or_log(
    ci_dir: Path, tmp_path: Path, name: str
) -> None:
    """Every response body, job.json and the server's own output are searched for every
    cell of the file, as strings and as numbers. They should hold none."""
    from serve_helpers import new_run, run_folder, server_process

    source = ci_dir / name
    manifest = read_manifest(source)
    facts = manifest["file"]
    values = cell_values(source, manifest)
    assert len(values) > 1000
    inputs: dict[str, object] = {"as_of_date": facts["as_of_date"]}
    if facts["sheet"]:
        inputs["sheet_name"] = facts["sheet"]
    if facts["outcome"]:
        inputs["outcome_column"] = facts["outcome"]["column"]
        inputs["outcome_meaning"] = facts["outcome"]["meaning"]
    home = tmp_path / "home"
    home.mkdir()
    with server_process(home) as running:
        client = running.client
        run_id = new_run(home, source, inputs)
        assert client.request("POST", f"/runs/{run_id}/inspect").status == 202
        record = client.wait_for_job(run_id)
        assert record["state"] == "done", record
        out, err, _ = running.stop()
    assert (run_folder(home, run_id) / "bundle" / "findings.json").is_file()
    texts = {
        "responses": "\n".join(body.decode("utf-8") for body in client.seen),
        "job.json": (run_folder(home, run_id) / "job.json").read_text(encoding="utf-8"),
        "stdout": out,
        "stderr": err,
    }
    assert '"event": "job_done"' in err
    assert leaks(values, texts, set()) == []
