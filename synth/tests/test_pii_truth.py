# SPDX-License-Identifier: Apache-2.0
"""Criterion B for PII. Cells are re-classified by shape, spans are re-read by position."""

from collections import Counter
from pathlib import Path

import pytest

import oracle
from conftest import CI_FILES
from test_truth import read

PATTERN = ("pan", "aadhaar", "mobile", "email", "ifsc", "bank_account", "pin_code")
LOOKALIKE_SHAPES = {
    "ticket_12_digits": r"[2-8]\d{11}",
    "loan_id_in_text": r"[2-8]\d{11}",
    "reference_10_digits_starting_1_to_5": r"[1-5]\d{9}",
    "reference_10_digits_starting_6_to_9": r"[6-9]\d{9}",
    "amount_lakh_commas": r"\d{1,2}(,\d{2})*,\d{3}",
    "date_followed_by_number": r"\d{2}-\d{2}-\d{4} \d{4} \d{4}",
    "number_13_to_16_digits": r"\d{13,16}",
    "gstin": r"\d{2}[A-Z]{5}\d{4}[A-Z]\dZ[A-Z0-9]",
}


def check_columns(path: Path) -> Counter:
    sheet, m, _ = read(path)
    t = oracle.Table(sheet, m)
    seen: Counter = Counter()
    for col in m["columns"]:
        p = col["position"]
        cells = t.column(p)
        markers = sum(1 for x in cells if oracle.is_marker(x))
        missing = sum(1 for x in cells if oracle.is_missing(x))
        assert col["cells"] == {
            "non_null": len(cells) - missing,
            "null": missing - markers,
            "null_markers": markers,
        }, (path.name, p)
        truth = col["truth"]
        cls = truth.get("class")
        seen[(truth["kind"], cls)] += 1
        if truth["kind"] not in ("pii", "quasi") or cls not in PATTERN:
            if truth["kind"] == "pii":
                assert sum(col["variants"].values()) == col["cells"]["non_null"], (path.name, p)
                odd = sum(1 for x in cells if not x.isascii())
                marked = sum(col["variants"].get(k, 0) for k in ("non_ascii", "latin_accent"))
                if cls == "name":
                    assert odd == marked, (path.name, p)
                    assert not any(ch.isdigit() for x in cells for ch in x), (path.name, p)
            continue
        counts: dict[str, Counter] = {
            "variants": Counter(),
            "damaged": Counter(),
            "invalid": Counter(),
        }
        for i, x in enumerate(cells):
            if oracle.is_missing(x):
                continue
            kind = t.kinds[i][p - 1] if t.kinds else ""
            group, variant = oracle.classify(cls, x, kind)
            counts[group][variant] += 1
        assert dict(counts["variants"]) == col.get("variants", {}), (path.name, p)
        assert dict(counts["damaged"]) == col.get("damaged", {}), (path.name, p)
        assert sum(counts["invalid"].values()) == sum(col.get("invalid", {}).values()), (
            path.name,
            p,
        )
        if cls == "aadhaar":
            solid = [x.strip() for x in cells if x.strip().isdigit() and len(x.strip()) == 12]
            bad = sum(col.get("invalid", {}).get(k, 0) for k in ("bad_checksum", "starts_0_or_1"))
            assert sum(1 for x in solid if not oracle.verhoeff_valid(x)) <= bad
    return seen


def check_spans(path: Path) -> Counter:
    sheet, m, _ = read(path)
    t = oracle.Table(sheet, m)
    spans = oracle.load_side(path, ".spans.jsonl")
    assert len(spans) == m["totals"]["spans"]
    free_text = {c["position"]: c for c in m["columns"] if c["truth"]["kind"] == "free_text"}
    labelled: dict[tuple[int, int], list[tuple[int, int]]] = {}
    gated_cells: dict[tuple[int, str], set[int]] = {}
    seen: Counter = Counter()
    for s in spans:
        assert s["col"] in free_text
        cell = t.rows[s["row"] - t.first][s["col"] - 1]
        text = cell[s["start"] : s["end"]]
        assert 0 <= s["start"] < s["end"] <= len(cell)
        labelled.setdefault((s["row"], s["col"]), []).append((s["start"], s["end"]))
        if s.get("kind") == "lookalike":
            seen[("lookalike", s["lookalike_kind"])] += 1
            assert oracle.re.fullmatch(LOOKALIKE_SHAPES[s["lookalike_kind"]], text)
            if "checksum_passes" in s:
                digits = oracle.re.sub(r"\D", "", text)[-12:]
                assert s["checksum_passes"] == oracle.verhoeff_valid(digits)
        elif s["gated"]:
            seen[(s["class"], s["variant"])] += 1
            assert oracle.CLASS_FULL[s["class"]].fullmatch(text), (path.name, s["class"])
            exact = [x.span() for x in oracle.CLASS_TEXT[s["class"]].finditer(cell)]
            if s["class"] == "mobile" and text.startswith(("+", "(")):
                exact += [x.span() for x in oracle.TEXT_MOBILE_PLUS_RE.finditer(cell)]
            assert (s["start"], s["end"]) in exact, (path.name, s["class"], s["variant"])
            if s["class"] == "aadhaar":
                assert oracle.aadhaar_valid(text)
            gated_cells.setdefault((s["col"], s["class"]), set()).add(s["row"])
        else:
            seen[("not_gated", s["class"])] += 1
            assert text.strip() == text and text
    # Nothing PII-shaped sits in free text outside a labelled span.
    for p in free_text:
        for i, cell in enumerate(t.column(p)):
            covered = labelled.get((t.src(i), p), [])
            for pattern in oracle.CLASS_TEXT.values():
                for hit in pattern.finditer(cell):
                    assert any(a < hit.end() and hit.start() < b for a, b in covered), (
                        path.name,
                        "unlabelled match at row",
                        t.src(i),
                    )
        embedded = free_text[p]["embedded"]
        for cls, entry in embedded["by_class"].items():
            assert entry["cells"] == len(gated_cells.get((p, cls), ())), (path.name, cls)
        total = sum(e["spans"] for e in embedded["by_class"].values())
        assert embedded["spans_total"] == total
    return seen


@pytest.mark.parametrize("name", CI_FILES)
def test_column_truth_matches_a_recount_by_shape(ci_dir: Path, name: str) -> None:
    check_columns(ci_dir / name)


def test_ci_set_covers_every_class_variant_and_negative(ci_dir: Path) -> None:
    columns: Counter = Counter()
    spans: Counter = Counter()
    variants: dict[str, set[str]] = {}
    lookalike_columns = set()
    undecidable = 0
    for name in CI_FILES:
        columns += check_columns(ci_dir / name)
        spans += check_spans(ci_dir / name)
        for col in oracle.load_manifest(ci_dir / name)["columns"]:
            truth = col["truth"]
            if truth["kind"] == "lookalike":
                lookalike_columns.add(truth["lookalike_kind"])
            undecidable += bool(truth.get("undecidable"))
            for group in ("variants", "invalid", "damaged"):
                variants.setdefault(truth.get("class", ""), set()).update(col.get(group, {}))
    for cls in ("pan", "aadhaar", "mobile", "email", "bank_account", "ifsc", "name", "address"):
        assert columns[("pii", cls)] >= 1, cls
    for cls in ("dob", "pin_code", "gender"):
        assert columns[("quasi", cls)] >= 1, cls
    assert {"upper", "lower", "lower_trailing_space", "upper_leading_space"} <= variants["pan"]
    assert {"solid", "spaced_4_4_4", "hyphen_4_4_4", "sci_notation", "float_suffix"} <= variants[
        "aadhaar"
    ]
    assert {
        "plain", "plus91", "plus91_space", "plus91_hyphen", "paren_plus91", "prefix_91",
        "prefix_0", "split_5_5", "split_3_3_4", "split_4_3_3", "sci_notation", "float_suffix",
    } <= variants["mobile"]  # fmt: skip
    assert {"solid", "leading_zeros", "spaced", "sci_notation", "float_suffix"} <= variants[
        "bank_account"
    ]
    assert {"lower", "upper", "mixed_case"} <= variants["email"]
    assert {"upper", "lower"} <= variants["ifsc"]
    assert "non_ascii" in variants["name"] and "non_ascii" in variants["address"]
    for cls in ("pan", "aadhaar", "mobile", "email", "ifsc"):
        assert sum(n for (c, _), n in spans.items() if c == cls) >= 200, cls
    assert sum(n for (c, _), n in spans.items() if c == "lookalike") >= 200
    for kind in LOOKALIKE_SHAPES:
        assert spans[("lookalike", kind)] > 0, kind
    for kind in (
        "name_in_text", "address_in_text", "bank_account_bare_in_text",
        "pan_with_inner_spaces", "landline", "upi_id",
    ):  # fmt: skip
        assert spans[("not_gated", kind)] > 0, kind
    assert spans[("mobile", "upi_handle")] > 0
    assert {
        "loan_number_12_digits_random", "upi_reference_12_digits",
        "customer_id_10_digits_sequential_starting_6_to_9", "number_10_digits_starting_1_to_5",
        "receipt_number_under_non_account_header", "application_number_under_non_account_header",
        "code_10_chars_fourth_letter_outside_holder_set", "code_11_chars_non_zero_fifth",
        "class_named_flag", "organisation_name", "branch_name", "city_name", "state_name",
        "reference_10_digits_starting_6_to_9",
    } <= lookalike_columns  # fmt: skip
    assert undecidable >= 2


def test_non_ascii_text_sits_in_remarks_and_names(ci_dir: Path) -> None:
    sheet, m, _ = read(ci_dir / "defects_2k.csv")
    t = oracle.Table(sheet, m)
    for role in ("collector_remarks", "customer_name"):
        cells = t.column(t.by_role(role))
        odd = sum(1 for x in cells if not x.isascii())
        assert 0 < odd < len(cells) // 4, role
