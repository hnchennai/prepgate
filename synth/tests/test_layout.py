# SPDX-License-Identifier: Apache-2.0
"""File shapes: encodings, delimiter, the messy workbook, ragged records, the column corpus."""

from pathlib import Path

import oracle
from conftest import CI_FILES
from test_truth import read


def test_the_same_clean_tape_in_four_encodings(ci_dir: Path) -> None:
    want = {
        "clean_small_utf8.csv": ("utf-8", False, ","),
        "clean_small_utf8_bom.csv": ("utf-8", True, ","),
        "clean_small_cp1252.csv": ("windows-1252", False, ","),
        "clean_small_semicolon.csv": ("utf-8", False, ";"),
    }
    grids = []
    for name, (encoding, bom, delimiter) in want.items():
        sheet, got_encoding, got_bom, got_delimiter = oracle.read_csv(ci_dir / name)
        f = oracle.load_manifest(ci_dir / name)["file"]
        assert (got_encoding, got_bom, got_delimiter) == (encoding, bom, delimiter), name
        assert (f["encoding"], f["bom"], f["delimiter"]) == (encoding, bom, delimiter), name
        grids.append(sheet.rows)
    assert all(g == grids[0] for g in grids), "the four files must hold the same cells"
    raw = (ci_dir / "clean_small_cp1252.csv").read_bytes()
    assert b"\xe9" in raw and b"\x92" in raw, "needs an e-acute and a curly quote in cp1252"
    text = "\n".join(",".join(r) for r in grids[0])
    assert "\u00e9" in text and "\u2019" in text


def test_messy_workbook_layout(ci_dir: Path) -> None:
    path = ci_dir / "messy_layout.xlsx"
    sheets = oracle.read_xlsx(path)
    m = oracle.load_manifest(path)
    f, s = m["file"], m["structure"]
    assert list(sheets) == f["sheets"] and len(sheets) == 2 and s["other_sheets"] == 1
    main = sheets[f["sheet"]]
    assert f["header_row"] > 2 and s["preamble_rows"] == f["header_row"] - 1
    filled = [sum(1 for x in r if x.strip()) for r in main.rows[: f["header_row"]]]
    assert filled[-1] == f["columns"] and all(k < 5 for k in filled[:-1])
    assert len(main.merged) == s["merged_ranges_header"] >= 2
    assert all(
        int(ref.split(":")[0].lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ")) < f["header_row"]
        for ref in main.merged
    )
    assert [t["source_row"] for t in s["total_rows"]] == [f["last_data_row"]]
    assert len(main.rows) == f["last_data_row"]
    stored = {c["role"]: c["stored"] for c in m["columns"]}
    assert stored["sanctioned_amount"]["number"] > 0 and stored["disbursal_date"]["date"] > 0
    assert stored["loan_id"]["number"] == 0


def test_defect_tape_structure(ci_dir: Path) -> None:
    path = ci_dir / "defects_2k.csv"
    sheet, m, _ = read(path)
    s = m["structure"]
    header = sheet.rows[0]
    assert [p for p, h in enumerate(header, 1) if not h.strip()] == s["blank_headers"] != []
    assert len(s["duplicate_headers"]) == 1 and len(s["unsafe_headers"]) == 1
    assert len(s["empty_columns"]) == 1 and s["empty_columns"][0] == len(header)
    ragged = {r["source_row"]: r["variant"] for r in s["ragged_rows"]}
    assert len(ragged) > 20 and set(ragged.values()) == {"short_record", "long_record"}
    for i, row in enumerate(sheet.rows[1:], start=2):
        want = {"short_record": -1, "long_record": 1}.get(ragged.get(i), 0)
        assert len(row) - len(header) == want, i
    assert m["file"]["data_rows"] == len(sheet.rows) - 1 and m["file"]["data_rows"] > 2000


def test_column_corpus_is_wide_enough_and_headers_are_varied(ci_dir: Path) -> None:
    counts: dict[str, int] = {}
    kinds: dict[str, int] = {}
    headers: dict[str, set[str]] = {}
    lookalikes = 0
    corpus = [n for n in CI_FILES if n.startswith("corpus_")]
    assert len(corpus) == 10
    for name in corpus:
        m = oracle.load_manifest(ci_dir / name)
        assert m["file"]["data_rows"] == 2000
        for col in m["columns"]:
            truth = col["truth"]
            lookalikes += truth["kind"] == "lookalike"
            if truth["kind"] == "pii":
                counts[truth["class"]] = counts.get(truth["class"], 0) + 1
                headers.setdefault(truth["class"], set()).add(col["header"].strip().lower())
                kinds[col["header_kind"]] = kinds.get(col["header_kind"], 0) + 1
    assert counts["name"] >= 40 and counts["address"] >= 40
    for cls in ("pan", "aadhaar", "mobile", "email", "bank_account", "ifsc"):
        assert counts[cls] >= 20, cls
    assert lookalikes >= 20
    assert len(headers["name"]) >= 40 and len(headers["address"]) >= 40
    assert {"plain", "abbreviated", "odd_format", "meaningless"} <= set(kinds)
