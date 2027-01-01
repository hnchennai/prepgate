# SPDX-License-Identifier: Apache-2.0
"""Fix round 1, B1: a header cell that is really data is never shown.

Three rules, each tested here with fixtures written in the test:
- Cell rule. A header cell is shown only if, with separators removed and case folded,
  it holds at most 4 digits, holds no PAN or IFSC pattern, has no `@` and is short.
- Row rule. A row is the header only if enough of its cells hold a word of the role
  dictionary. A file whose first full row is all names is refused.
- Unicode format characters (zero width, bidi overrides) are stripped from header text.

Every value below is synthetic.
"""

import csv
import io
import json
import unicodedata
from pathlib import Path

import pytest

from helpers import AS_OF, REPO_CONFIG, config_with, ingest_context, lineage_events, read_manifest
from prepgate_engine import cli
from prepgate_engine.config import load_config
from prepgate_engine.context import RunContext
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.ingest.safety import is_safe_label, one_line
from prepgate_engine.ingest.step import IngestStep, ingest_report
from prepgate_engine.ingest.structure import header_word_share, is_header_row
from prepgate_engine.pii.step import DetectPiiStep
from prepgate_engine.roles import header_vocabulary
from prepgate_engine.run_inputs import RunInputs
from prepgate_engine.settings import (
    INGEST_FILE,
    load_dictionary,
    load_ingest_settings,
    load_parsing_settings,
)

CONFIG = load_config(REPO_CONFIG)
INGEST = load_ingest_settings(CONFIG)
PARSING = load_parsing_settings(CONFIG)
VOCABULARY = header_vocabulary(load_dictionary(CONFIG))

# More columns than one batch of the profile holds, so two columns a fixture sets apart are
# read by different queries.
HEADER_WORDS = [
    "branch",
    "product",
    "tenure",
    "rate",
    "emi",
    "balance",
    "bounces",
    "zone",
    "region",
]

# Built from code points, so the source file itself holds no look-alike character.
FULL_WIDTH_DIGITS = str.maketrans("0123456789", "".join(chr(0xFF10 + n) for n in range(10)))
FULL_WIDTH_AT = chr(0xFF20)

# Header cells the security review saw shown. All synthetic. The last column says what
# must never be found in an output, with separators removed and case folded.
DATA_LIKE_HEADERS = {
    "mobile_5_5_with_a_space": ("98765 43210", "9876543210"),
    "mobile_with_country_code": ("+91 98765 43210", "9876543210"),
    "aadhaar_4_4_4_with_spaces": ("2345 6789 0123", "234567890123"),
    "account_number_with_hyphens": ("0012-3456-7890", "001234567890"),
    "pan_in_lower_case": ("zzzpz9999z", "zzzpz9999z"),
    "pan_with_spaces": ("ZZZPZ 9999 Z", "zzzpz9999z"),
    "pan_after_a_word": ("pan ZZZPZ9999Z", "zzzpz9999z"),
    "ifsc": ("ZZZZ0AB12CD", "zzzz0ab12cd"),
    "ifsc_in_lower_case_with_a_hyphen": ("zzzz-0ab12cd", "zzzz0ab12cd"),
    "mobile_with_zero_width_spaces": ("98765\u200b43210", "9876543210"),
    "mobile_in_full_width_digits": ("98765 43210".translate(FULL_WIDTH_DIGITS), "9876543210"),
    "email_with_a_full_width_at": (f"asha.rao{FULL_WIDTH_AT}example.invalid", "asharao"),
    "five_digits_in_two_runs": ("123 45", "12345"),
}


def squashed(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(char for char in folded if char.isalnum())


def everything_written(ctx: RunContext) -> str:
    """Columns, lineage and the report as one text, with no character escaped."""
    events = "".join(json.dumps(event, ensure_ascii=False) for event in lineage_events(ctx))
    columns = json.dumps(ctx.columns_json(), ensure_ascii=False)
    return columns + events + repr(ingest_report(ctx))


def tape(headers: list[str], rows: int = 3) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(headers)
    for number in range(1, rows + 1):
        writer.writerow([f"v{number}"] * len(headers))
    return buffer.getvalue().encode("utf-8")


def load(tmp_path: Path, source: Path | bytes, **kwargs: object) -> RunContext:
    return IngestStep().run(ingest_context(tmp_path, source, **kwargs))  # type: ignore[arg-type]


def refused(tmp_path: Path, source: Path | bytes, **kwargs: object) -> ErrorCode:
    with pytest.raises(EngineError) as caught:
        load(tmp_path, source, **kwargs)
    return caught.value.code


# --- the cell rule ---


@pytest.mark.parametrize("case", sorted(DATA_LIKE_HEADERS))
def test_cell_rule_a_data_like_header_cell_is_replaced_and_its_text_is_kept_nowhere(
    tmp_path: Path, case: str
) -> None:
    text, needle = DATA_LIKE_HEADERS[case]
    ctx = load(tmp_path, tape(["loan_id", "amount", text, "branch", "status"]))
    assert ctx.frame is not None
    assert ctx.frame.columns == ["loan_id", "amount", "column_003", "branch", "status"]
    assert ingest_report(ctx).unsafe_headers == [3]
    written = everything_written(ctx)
    assert text not in written
    assert needle not in squashed(written)
    loaded = [e for e in lineage_events(ctx) if e["operation"] == "column_loaded"]
    assert loaded[2]["column"] == "column_003"
    assert loaded[2]["parameters"] == {"position": 3, "renamed_because": "unsafe"}


@pytest.mark.parametrize("text", ["^status$", "^.*$", "^$", "*", " ^status$ "])
def test_cell_rule_a_header_polars_reads_as_a_pattern_gets_a_position_name(
    tmp_path: Path, text: str
) -> None:
    """`^status$` names the column `status` to Polars. Under its own name this column was
    read as that one, so the mobiles in it were never seen."""

    def mobile(n: int) -> str:
        return str((6 + n % 4) * 10**9 + 7654321 * (n + 1))

    headers = ["status", *HEADER_WORDS, text]
    rows = [["open", *["1"] * len(HEADER_WORDS), mobile(n)] for n in range(40)]
    body = "".join(",".join(row) + "\n" for row in [headers, *rows])
    ctx = DetectPiiStep().run(load(tmp_path, body.encode("utf-8")))
    name = f"column_{len(headers):03d}"
    assert ctx.frame is not None and ctx.frame.columns == ["status", *HEADER_WORDS, name]
    assert ingest_report(ctx).unsafe_headers == [len(headers)]
    assert ctx.columns[name].pii_class == "mobile"
    assert ctx.columns["status"].pii_class is None


@pytest.mark.parametrize("text", ["^status", "status$", "a*", "amount ($)", "**"])
def test_cell_rule_keeps_a_header_that_only_holds_such_a_mark(tmp_path: Path, text: str) -> None:
    ctx = load(tmp_path, tape(["loan_id", "amount", text, "branch", "status_2"]))
    assert ctx.frame is not None and ctx.frame.columns[2] == text


@pytest.mark.parametrize(
    "label",
    [
        "loan_id",
        "Loan Amount (Rs)",
        "DPD 30",
        "emi_2024",  # four digits is the limit
        "col_12",
        "Field28",
        "add1",
        "Sanction Date",
        "UDF 5",
        "D.O.B",
        "M/F",
    ],
)
def test_cell_rule_keeps_an_ordinary_label(label: str) -> None:
    assert is_safe_label(one_line(label), INGEST, PARSING)


@pytest.mark.parametrize("label", ["overdue_0_30_days", "bucket_31_60_days", "dpd_0_30"])
def test_cell_rule_shows_day_bucket_headers(tmp_path: Path, label: str) -> None:
    """Decided after fix round 1: the IFSC pattern is matched on the whole cell only.
    Day buckets are common in lender MIS tapes. Searched for anywhere, the pattern took
    `overdue_0_30_days` for an IFSC: four letters, a zero, six more characters."""
    assert is_safe_label(one_line(label), INGEST, PARSING)
    ctx = load(tmp_path, tape(["loan_id", "amount", label, "branch"]))
    assert ctx.frame is not None
    assert ctx.frame.columns == ["loan_id", "amount", label, "branch"]
    assert ingest_report(ctx).unsafe_headers == []


@pytest.mark.parametrize(
    "cell",
    ["ZZZZ0ABCDEF", "zzzz0abcdef", "ZZZZ 0ABCDE F", "zzzz-0ab-cde1", "ZZZZ0AB12CD"],
)
def test_cell_rule_still_hides_a_bare_ifsc_shaped_cell(cell: str) -> None:
    """Letter-heavy branch parts are what the pattern is for. A branch part that is mostly
    digits is already over the limit of four digits."""
    assert is_safe_label(one_line(cell), INGEST, PARSING) is False


@pytest.mark.parametrize(
    "cell",
    [
        "PAN ZZZPZ9999Z",
        "pan_zzzpz9999z",
        "holder zzzpz 9999 z kyc",
        "ZZZPZ9999Z/primary",
        "PAN ABCDE1234F",  # the placeholder everyone types. Its fourth letter is no holder type
        "pan abcde-1234-f",
        "ZZZPZ 99 99 Z",  # digits typed apart, and a real holder type letter
        "pan zzzpz 9 9 9 9 z",
    ],
)
def test_cell_rule_still_hides_a_pan_anywhere_in_the_cell(cell: str) -> None:
    """The PAN is searched for anywhere in the cell: a PAN after a word is still a PAN.

    Two patterns do it, because `bucket_31_60_days` folds to five letters, four digits
    and a letter too. The PAN shape needs its four digits written together. A PAN as it
    is issued (the fourth letter names the holder type) is found however it is spaced.
    """
    assert is_safe_label(one_line(cell), INGEST, PARSING) is False


def test_cell_rule_header_patterns_come_from_config_in_three_lists() -> None:
    assert [len(patterns) for patterns in (
        INGEST.header_forbid_anywhere,
        INGEST.header_forbid_digits_together,
        INGEST.header_forbid_whole_cell,
    )] == [1, 1, 1]  # fmt: skip


def test_cell_rule_counts_digits_in_the_whole_cell_not_per_run() -> None:
    assert is_safe_label("q1 2024", INGEST, PARSING) is False, "five digits"
    assert is_safe_label("bucket 1 2 3 4", INGEST, PARSING) is True, "four digits"
    assert is_safe_label("bucket 1 2 3 4 5", INGEST, PARSING) is False
    assert is_safe_label("12-34-5", INGEST, PARSING) is False, "separators do not split a number"


def test_cell_rule_limits_and_patterns_come_from_config(tmp_path: Path) -> None:
    strict = config_with(tmp_path, {INGEST_FILE: [("max_digits: 4", "max_digits: 1")]})
    settings = load_ingest_settings(load_config(strict))
    assert is_safe_label("DPD 30", settings, PARSING) is False
    assert is_safe_label("add1", settings, PARSING) is True


# --- Unicode format characters ---


def test_format_characters_are_stripped_from_header_text_before_any_use(tmp_path: Path) -> None:
    zero_width, bidi_override, soft_hyphen = "\u200b", "\u202e", "\u00ad"
    headers = [
        f"loan{zero_width}_id",
        f"{bidi_override}amount",
        f"bra{soft_hyphen}nch",
        "status",
    ]
    ctx = load(tmp_path, tape(headers))
    assert ctx.frame is not None
    assert ctx.frame.columns == ["loan_id", "amount", "branch", "status"]
    written = everything_written(ctx)
    for char in (zero_width, bidi_override, soft_hyphen):
        assert char not in written


def test_a_header_that_is_only_format_characters_is_blank(tmp_path: Path) -> None:
    ctx = load(tmp_path, tape(["loan_id", "\u200b\u200d", "amount"]))
    assert ctx.frame is not None
    assert ctx.frame.columns == ["loan_id", "column_002", "amount"]
    assert ingest_report(ctx).blank_headers == [2]


# --- the row rule ---

NAMES_FILE = (
    "Asha Rao,Pune,Maharashtra,Farmer\n"
    "Ravi Iyer,Chennai,Tamil Nadu,Teacher\n"
    "Meena Das,Kochi,Kerala,Weaver\n"
).encode("ascii")


def test_row_rule_a_headerless_file_of_names_is_refused(tmp_path: Path) -> None:
    """The reproduced case: a name, a city, a state and an occupation, all plain words."""
    assert refused(tmp_path, NAMES_FILE) is ErrorCode.HEADER_NOT_FOUND


def test_row_rule_a_wide_headerless_file_of_words_is_refused(tmp_path: Path) -> None:
    row = "Asha Rao,Ravi Iyer,Pune,Maharashtra,Farmer,Hindu,Married,Graduate,Owned,Rural\n"
    assert refused(tmp_path, (row * 3).encode()) is ErrorCode.HEADER_NOT_FOUND


def test_row_rule_a_header_row_named_by_the_caller_must_pass_it_too(tmp_path: Path) -> None:
    data = b"cust_name,city,state,occupation\n" + NAMES_FILE
    assert load(tmp_path / "ok", data).frame is not None
    for row in (2, 3):
        inputs = RunInputs(as_of_date=AS_OF, header_row=row)
        assert refused(tmp_path / str(row), data, inputs=inputs) is ErrorCode.HEADER_NOT_FOUND


def test_row_rule_the_share_is_exact_at_its_starting_value_of_35_percent(tmp_path: Path) -> None:
    """Twenty cells. Seven made of dictionary words is 0.35 and passes. Six is 0.30 and
    does not. The other cells are words the dictionary does not know. Twelve data rows,
    so the small-file rule is not in play."""
    known = ["loan_id", "sanction_amount", "branch", "status", "product", "tenure", "emi"]
    unknown = [f"zq{letter}" for letter in "abcdefghijklmn"]
    seven = [*known, *unknown[:13]]
    six = [*known[:6], *unknown]
    assert INGEST.header_word_share_min == 0.35
    assert load(tmp_path / "seven", tape(seven, rows=12)).frame is not None
    assert refused(tmp_path / "six", tape(six, rows=12)) is ErrorCode.HEADER_NOT_FOUND
    looser = config_with(
        tmp_path, {INGEST_FILE: [("header_word_share_min: 0.35", "header_word_share_min: 0.30")]}
    )
    assert load(tmp_path / "looser", tape(six, rows=12), config_dir=looser).frame is not None


def test_row_rule_a_cell_counts_only_if_it_is_a_safe_label_that_holds_a_dictionary_word() -> None:
    def passes(cells: list[str]) -> bool:
        return is_header_row(tuple(cells), INGEST, PARSING, VOCABULARY)

    # One cell of two is 0.50. (These rows had three cells until the share went to 0.35.)
    assert passes(["cust_nm", "eml"]), "an alias of a dictionary word counts"
    assert passes(["Loan  A/c No.", "x"])
    assert not passes(["cust_nm", "add1", "eml"]), "one of three is 0.33, under 0.35"
    assert not passes(["x", "y", "z"])
    assert not passes(["loan 98765 43210", "x", "y"]), "a dictionary word beside a number"
    assert not passes(["of", "the", "rs"]), "stop words and unit words are not header words"
    assert not passes(["", "", ""])


# --- small files: fewer than ten data rows give the recurrence rule nothing to find ---

LONE_SIX = "Asha Rao,Pune,Home Loan,Closed,Male,Business\n"  # 2 of 6 cells: 0.333
LONE_FIVE = "Asha Rao,Home Loan,Closed,Pune,Business\n"  # 2 of 5 cells: 0.40


@pytest.mark.parametrize("record", [LONE_SIX, LONE_FIVE], ids=["six_columns", "five_columns"])
def test_small_file_a_lone_record_with_two_dictionary_cells_is_refused(
    tmp_path: Path, record: str
) -> None:
    """Decided after fix round 2. A file with fewer than 10 data rows under its header
    needs a word share of 0.60. The five-column record scores 0.40, over the usual 0.35."""
    assert refused(tmp_path / "lone", record.encode("ascii")) is ErrorCode.HEADER_NOT_FOUND
    unique = record + "Ravi Iyer,Chennai,Car Loan,Active,Female,Salaried\n"
    assert refused(tmp_path / "two", unique.encode("ascii")) is ErrorCode.HEADER_NOT_FOUND


def test_small_file_rule_ends_at_ten_data_rows_and_both_numbers_are_config(
    tmp_path: Path,
) -> None:
    """Five cells, two of them dictionary words: 0.40. Enough with ten data rows under
    the header, not with nine."""
    headers = ["loan_id", "amount", "zqa", "zqb", "zqc"]
    assert (INGEST.small_file_data_rows, INGEST.small_file_header_word_share_min) == (10, 0.60)
    assert load(tmp_path / "ten", tape(headers, rows=10)).frame is not None
    assert refused(tmp_path / "nine", tape(headers, rows=9)) is ErrorCode.HEADER_NOT_FOUND
    three_of_five = ["loan_id", "amount", "branch", "zqb", "zqc"]  # 0.60 exactly
    assert load(tmp_path / "three", tape(three_of_five, rows=1)).frame is not None
    edits = [
        ("small_file_data_rows: 10", "small_file_data_rows: 9"),
        ("small_file_header_word_share_min: 0.60", "small_file_header_word_share_min: 0.70"),
    ]
    fewer = config_with(tmp_path / "rows", {INGEST_FILE: edits[:1]})
    assert load(tmp_path / "a", tape(headers, rows=9), config_dir=fewer).frame is not None
    stricter = config_with(tmp_path / "share", {INGEST_FILE: edits[1:]})
    stopped = refused(tmp_path / "b", tape(three_of_five, rows=1), config_dir=stricter)
    assert stopped is ErrorCode.HEADER_NOT_FOUND


def test_small_file_with_a_proper_header_still_loads(tmp_path: Path) -> None:
    """The canary tape: seven records under twelve headers, each a dictionary phrase.
    Slice 3a-1 added four columns to it, for the new sentinels."""
    from canary.sentinels import CANARY_FIXTURE

    ctx = load(tmp_path, CANARY_FIXTURE)
    assert ctx.frame is not None and ctx.frame.shape == (7, 12)
    header = tuple(CANARY_FIXTURE.read_text(encoding="utf-8").splitlines()[0].split(","))
    assert header_word_share(header, INGEST, PARSING, VOCABULARY) == 1.0
    assert is_header_row(header, INGEST, PARSING, VOCABULARY, data_rows=7)


# --- fix round 2, R1: whole-cell words, placeholder headers, recurrence ---

# Headerless customer records the security re-review got through the row rule. Synthetic.
EIGHT_COLUMNS = (
    "Asha Rao,Pune,Maharashtra,Home Loan,Closed,Male,Shivaji Nagar Branch,Business\n"
    "Ravi Iyer,Chennai,Tamil Nadu,Home Loan,Active,Male,Anna Salai Branch,Salaried\n"
    "Meena Das,Kochi,Kerala,Home Loan,Closed,Female,Fort Road Branch,Business\n"
    "Kiran Bose,Kolkata,West Bengal,Car Loan,Closed,Male,Park Street Branch,Farmer\n"
)
PERSONAL_LOAN = (
    "Ravi Iyer,Chennai,Tamil Nadu,Personal Loan,Closed,Male,Anna Salai Branch,Salaried\n"
    "Asha Rao,Pune,Maharashtra,Personal Loan,Closed,Female,Shivaji Nagar Branch,Business\n"
    "Meena Das,Kochi,Kerala,Home Loan,Active,Female,Fort Road Branch,Business\n"
)
GOLD_LOAN = (
    "Meena Das,Kochi,Kerala,Gold Loan,Closed,Female,Fort Road Branch,Farmer\n"
    "Kiran Bose,Kolkata,West Bengal,Gold Loan,Closed,Male,Park Street Branch,Farmer\n"
    "Asha Rao,Pune,Maharashtra,Home Loan,Active,Female,Shivaji Nagar Branch,Business\n"
)
SIX_COLUMNS = (
    "Asha Rao,Pune,Home Loan,Closed,Male,Business\n"
    "Ravi Iyer,Chennai,Home Loan,Closed,Male,Salaried\n"
    "Meena Das,Kochi,Car Loan,Active,Female,Business\n"
)


@pytest.mark.parametrize(
    "records",
    [EIGHT_COLUMNS, PERSONAL_LOAN, GOLD_LOAN, SIX_COLUMNS],
    ids=["eight_columns", "personal_loan", "gold_loan", "six_columns"],
)
def test_row_rule_a_headerless_customer_record_is_refused(tmp_path: Path, records: str) -> None:
    """Fix round 2, R1. The eight-column record held a dictionary word in three of its
    cells (`Home Loan`, `Closed`, a branch name), which was 0.375 against 0.30."""
    assert refused(tmp_path, records.encode("ascii")) is ErrorCode.HEADER_NOT_FOUND


@pytest.mark.parametrize("records", [EIGHT_COLUMNS, PERSONAL_LOAN, GOLD_LOAN])
def test_row_rule_a_lone_headerless_record_is_refused_by_the_share_alone(
    tmp_path: Path, records: str
) -> None:
    """One record and nothing under it to compare with: the word share must do it."""
    first = records.splitlines()[0]
    assert not is_header_row(tuple(first.split(",")), INGEST, PARSING, VOCABULARY)
    assert refused(tmp_path, (first + "\n").encode("ascii")) is ErrorCode.HEADER_NOT_FOUND


def test_row_rule_counts_a_cell_only_when_every_word_in_it_is_a_dictionary_word() -> None:
    def words(cells: list[str]) -> int:
        return sum(VOCABULARY.is_header_phrase(cell) for cell in cells)

    assert words(["cust_nm", "Loan ID", "sanc_amt", "Loan Amount (Rs)", "date of birth"]) == 5
    assert words(["address_1", "Phone 2", "emi_12"]) == 3, "a number beside the words is fine"
    assert words(["Shivaji Nagar Branch", "Asha Rao Loan", "Loan Sharma", "x loan"]) == 0
    assert words(["12", "of the", "rs", ""]) == 0, "no dictionary word at all"


def test_row_rule_unique_values_with_too_few_dictionary_words_are_refused(tmp_path: Path) -> None:
    """No value repeats down a column, so the recurrence test has nothing to find. One
    cell of five is a dictionary word: 0.20, under the share."""
    records = (
        "Asha Rao,Pune,Closed,Kothrud,Weaver\n"
        "Ravi Iyer,Chennai,Active,Adyar,Teacher\n"
        "Meena Das,Kochi,Dormant,Fort,Farmer\n"
    )
    assert refused(tmp_path, records.encode("ascii")) is ErrorCode.HEADER_NOT_FOUND


def test_row_rule_a_real_header_whose_labels_are_also_category_words_loads(
    tmp_path: Path,
) -> None:
    data = (
        "loan_id,gender,status,product,branch,amount\n"
        "L-1,Male,Closed,Home Loan,Shivaji Nagar Branch,100\n"
        "L-2,Female,Active,Home Loan,Fort Road Branch,200\n"
        "L-3,Male,Closed,Car Loan,Park Street Branch,300\n"
    )
    ctx = load(tmp_path, data.encode("ascii"))
    assert ctx.frame is not None
    assert ctx.frame.columns == ["loan_id", "gender", "status", "product", "branch", "amount"]


def test_row_rule_placeholder_headers_are_neutral(tmp_path: Path) -> None:
    """`col_12` says nothing either way. It is left out of both sides of the share."""

    def passes(cells: list[str]) -> bool:
        return is_header_row(tuple(cells), INGEST, PARSING, VOCABULARY)

    placeholders = ["col_12", "Field28", "column_7", "Unnamed: 3", "UDF 5", "COL 1", "field_0042"]
    assert passes(["loan_id", *placeholders]), "one dictionary cell of one that counts"
    assert passes(["loan_id", "zq", "amount", *placeholders]), "two of three"
    assert not passes(["loan_id", "zq", "zr", "zs", *placeholders]), "one of four"
    assert not passes(["Asha Rao", "Pune", *placeholders]), "none of two"
    assert passes(placeholders), "a row of placeholders shows nothing a person typed"
    assert not passes(["col_12345", "colour_1", "fields 2", "Asha Rao"]), "not placeholders"
    ctx = load(tmp_path, tape(["loan_id", "col_2", "Field3", "Unnamed: 4"]))
    assert ctx.frame is not None
    assert ctx.frame.columns == ["loan_id", "col_2", "Field3", "Unnamed: 4"]


HEADER_SEVEN = "loan_id,customer_name,status,product,branch,amount,note\n"


def test_recurrence_a_header_word_that_comes_back_once_in_its_column_still_loads(
    tmp_path: Path,
) -> None:
    """One cell of seven recurs: under two cells, and under 20%."""
    data = (
        HEADER_SEVEN
        + "L-1,Asha Rao,Closed,Home Loan,Fort,100,a\n"
        + "L-2,Ravi Iyer, STATUS ,Home Loan,Fort,200,b\n"
        + "L-3,Meena Das,Active,Car Loan,Adyar,300,c\n"
    )
    ctx = load(tmp_path, data.encode("ascii"))
    assert ctx.frame is not None and ctx.frame.height == 3


def test_recurrence_two_cells_or_a_fifth_of_the_cells_make_the_row_data(tmp_path: Path) -> None:
    two = (
        HEADER_SEVEN
        + "L-1,Asha Rao,Closed,Home Loan,Fort,100,a\n"
        + "L-2,Ravi Iyer,Status,Product,Fort,200,b\n"
    )
    assert refused(tmp_path / "two", two.encode("ascii")) is ErrorCode.HEADER_NOT_FOUND
    # One cell of four is 25%.
    fifth = "loan_id,status,product,amount\nL-1,Closed,Home Loan,1\nL-2,status,Car Loan,2\n"
    assert refused(tmp_path / "fifth", fifth.encode("ascii")) is ErrorCode.HEADER_NOT_FOUND
    # The limits are config. With both raised, the same files load.
    loose = config_with(
        tmp_path,
        {
            INGEST_FILE: [
                ("header_recurrence_cells_min: 2", "header_recurrence_cells_min: 3"),
                ("header_recurrence_share_min: 0.20", "header_recurrence_share_min: 0.50"),
            ]
        },
    )
    assert load(tmp_path / "a", two.encode("ascii"), config_dir=loose).frame is not None
    assert load(tmp_path / "b", fifth.encode("ascii"), config_dir=loose).frame is not None


def test_recurrence_looks_at_the_first_thousand_data_rows_only(tmp_path: Path) -> None:
    rows = [f"L-{n},Asha Rao,Closed,Home Loan,Fort,{n},a" for n in range(1, 1003)]
    inside, outside = list(rows), list(rows)
    inside[999] = "L-1000,customer_name,Status,Home Loan,Fort,5,a"  # data row 1,000
    outside[1000] = "L-1001,customer_name,Status,Home Loan,Fort,5,a"  # data row 1,001
    for name, body, loads in (("inside", inside, False), ("outside", outside, True)):
        data = (HEADER_SEVEN + "\n".join(body) + "\n").encode("ascii")
        if loads:
            assert load(tmp_path / name, data).frame is not None
        else:
            assert refused(tmp_path / name, data) is ErrorCode.HEADER_NOT_FOUND


def test_recurrence_writes_nothing_but_the_refusal_code(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "records.csv").write_bytes(SIX_COLUMNS.encode("ascii"))
    code = cli.main(
        [
            "run",
            *("--input", str(tmp_path / "in" / "records.csv")),
            *("--out", str(tmp_path / "out")),
            *("--config", str(REPO_CONFIG)),
            *("--phase", "inspect", "--workspace", "ws-test", "--as-of", "2026-10-31"),
        ]
    )
    captured = capfd.readouterr()
    assert code == 1 and not (tmp_path / "out").exists()
    assert json.loads(captured.out) == {
        "status": "refused",
        "code": "HEADER_NOT_FOUND",
        "phase": "inspect",
    }
    everything = (captured.out + captured.err).casefold()
    for cell in ("asha", "pune", "home loan", "closed", "male", "business", "salaried"):
        assert cell not in everything


def test_row_rule_no_data_row_of_any_ci_fixture_would_pass_as_a_header(ci_dir: Path) -> None:
    """Measured on the synthetic tapes: the rule that accepts every real header row
    accepts none of their records."""
    checked = 0
    shares: dict[str, float] = {}
    for source in sorted(ci_dir.glob("*.csv")):
        facts = read_manifest(source)["file"]
        text = source.read_bytes().decode("utf-8-sig" if facts["bom"] else facts["encoding"])
        records = list(csv.reader(io.StringIO(text, newline=""), delimiter=facts["delimiter"]))
        header = records[facts["header_row"] - 1]
        assert is_header_row(tuple(header), INGEST, PARSING, VOCABULARY), source.name
        shares[source.name] = header_word_share(tuple(header), INGEST, PARSING, VOCABULARY)
        for position, record in enumerate(records[facts["data_start_row"] - 1 :][:400]):
            assert not is_header_row(tuple(record), INGEST, PARSING, VOCABULARY), (
                source.name,
                position,
            )
            checked += 1
    assert checked > 3000
    lowest = min(shares, key=lambda name: shares[name])
    print(f"MEASURED lowest header word share of a ci tape: {shares[lowest]:.3f} ({lowest})")
    # Fix round 2: the two most abbreviated tapes. These two numbers are why the share
    # is 0.35 and not 0.40. Pinned, so that a change in either shows here.
    assert lowest == "corpus_07.csv"
    assert shares["corpus_07.csv"] == pytest.approx(12 / 32) and round(12 / 32, 3) == 0.375
    assert shares["corpus_04.csv"] == pytest.approx(12 / 31) and round(12 / 31, 3) == 0.387
    assert sorted(shares.values())[2] > 0.45, "every other tape is well clear"
    assert INGEST.header_word_share_min == 0.35 < shares[lowest]


# --- through the CLI: nothing of a refused or renamed header reaches an output ---


def test_cli_headerless_names_file_is_refused_and_no_cell_is_written_anywhere(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "names.csv").write_bytes(NAMES_FILE)
    code = cli.main(
        [
            "run",
            *("--input", str(tmp_path / "in" / "names.csv")),
            *("--out", str(tmp_path / "out")),
            *("--config", str(REPO_CONFIG)),
            *("--phase", "inspect", "--workspace", "ws-test", "--as-of", "2026-10-31"),
        ]
    )
    captured = capfd.readouterr()
    assert code == 1
    assert "[HEADER_NOT_FOUND]" in captured.err.splitlines()[-1]
    out = tmp_path / "out"
    left = sorted(path.name for path in out.iterdir()) if out.exists() else []
    assert left == [], "a refused file leaves nothing in the output folder"
    everything = (captured.out + captured.err).casefold()
    for cell in ("asha", "rao", "pune", "maharashtra", "farmer", "ravi", "chennai"):
        assert cell not in everything


def test_sheets_command_prints_a_position_name_for_a_data_like_sheet_name(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    import xlsxwriter

    names = ["loans", "98765 43210", "zzzpz9999z", "ZZZZ0AB12CD", "notes\u200b", "x@y"]
    path = tmp_path / "book.xlsx"
    book = xlsxwriter.Workbook(str(path))
    for name in names:
        book.add_worksheet(name).write_string(0, 0, "loan_id")
    book.close()
    assert cli.main(["sheets", "--input", str(path), "--config", str(REPO_CONFIG)]) == 0
    captured = capfd.readouterr()
    listed = json.loads(captured.out)["sheets"]
    assert [(sheet["name"], sheet["name_shown"]) for sheet in listed] == [
        ("loans", True),
        ("sheet_2", False),
        ("sheet_3", False),
        ("sheet_4", False),
        ("sheet_5", False),
        ("sheet_6", False),
    ]
    for name in names[1:]:
        assert name not in captured.out and name not in captured.err
    assert "9876543210" not in squashed(captured.out)
