# PrepGate synthetic data generator

`prepgate-synth` writes loan tapes that look like the MIS extracts of Indian banks and NBFCs, and a manifest of ground truth beside each file. Every later test and the demo use these files. CI compares what the engine finds with what the manifest says was planted.

**All data is synthetic.** Every name, address, ID and remark is assembled at random from the generic word lists in `src/prepgate_synth/words.py`. IDs are format-valid by construction (PAN shape, Aadhaar with a correct Verhoeff check digit, 10-digit mobiles, IFSC shape). An IFSC uses a real bank prefix, which is a public code of a bank and not of a person. Its six-character branch part always holds at least one letter, so it does not match the all-digit branch codes most real branches have. Any match with a real number is chance, and no name or other detail is tied to a real identity. Emails use reserved domains only (`example.com`, `example.org`, `example.net`, `.test`).

The generator is independent of the engine. It imports nothing from `engine/` and reads nothing from `config/`. Its header names were written for it and are not copied from the engine's dictionaries.

## Commands (from `synth/`)

- `uv sync --frozen`
- `uv run prepgate-synth build --set ci --out out/ci` (about 1 second)
- `uv run prepgate-synth build --set demo --out out/demo` (about 9 seconds)
- `uv run prepgate-synth build --set ci --out out/ci --seed 42` (another seed, other files)
- `uv run prepgate-synth verify out/demo/nbfc_retail_100k.csv`
- `uv run pytest` and `uv run ruff check . && uv run ruff format --check .`

Generated data is never committed. Tests and later slices call the generator.

## The sets

| Set | File | What it is |
|---|---|---|
| ci | `defects_2k.csv` | 2,000 loans plus a total row, which no row or cell count holds. Every data defect planted, each row check with more than 20 rows in one column. Blank, duplicate and unsafe headers, an empty column, ragged records. |
| ci | `clean_small_utf8.csv`, `_utf8_bom`, `_cp1252`, `_semicolon` | The same clean 400-row tape in four encodings and delimiters. Holds `é` and a curly quote. |
| ci | `messy_layout.xlsx` | Title rows, a merged band, a total row at the foot, a second sheet. Numbers and two date columns stored natively. |
| ci | `corpus_01.csv` to `corpus_10.csv` | The column corpus. 2,000 rows each. Together 44 name columns, 42 address columns, 20 or more of each pattern class, 48 look-alike columns. Ten different header styles. |
| demo | `nbfc_retail_100k.csv` | 100,000 rows, 42 columns, 9 PII columns, outcome `converted_flag` (converted). The spec scenario facts hold. |
| demo | `psb_mis_extract.xlsx` | 20,000 rows, 43 columns. Exactly 1,800 Aadhaar cells stored as numbers. |

## Determinism

What is proven: the same generator version, seed, fixture name and Python minor version (3.12) give the same bytes for every CSV, manifest and side file. Two builds are compared in the tests. `tests/test_golden.py` pins the SHA-256 of three files for the default seed, so a change in Python or in the generator that shifts the bytes fails a test. The fix is then deliberate: bump the generator version and pin the new hashes. The version is part of every seed, so a new version gives new tapes: 0.1.2 changed what the manifest counts and reseeded every file.

Only whole-number arithmetic touches a value. Nothing reads the clock, module-level `random` state or the order of a set. Other machines and Python versions are expected to agree, and the pinned hashes are the check.

XLSX files are byte-identical on one machine (the workbook's created date and zip timestamps are fixed). Across machines the compressed bytes can differ if the zlib build differs. The cell contents and stored types are still the same, and the manifest is always written from the file beside it.

## Row and column numbers

For anyone reading a manifest or a side file:

- Every row number is a `source_row`: 1-based, counted from the first row of the file or sheet, title rows and the header row included. In a plain CSV the header is row 1 and the first data row is row 2.
- A zero-based data index is `source_row - data_start_row`. `file.header_row` and `file.data_start_row` are stated in each manifest.
- Every column number is a `position`: 1-based, left to right.
- This holds in `defects`, `overlaps`, `columns`, `structure`, `same_value_groups`, `.rows.jsonl` and `.spans.jsonl`. Span offsets are in Unicode code points inside the cell, start inclusive, end exclusive, counted from 0.
- The spec's "rows 17 and 9,204" are read as the 17th and 9,204th data rows. In `nbfc_retail_100k.csv` they are `source_row` 18 and 9,205. The `scenarios` entry gives both numbers.

## The manifest

One `<name>.manifest.json` per data file. It holds positions and counts only, never a cell value. Large row lists go to `<name>.rows.jsonl`. Free-text spans go to `<name>.spans.jsonl`.

- **Numbering.** `source_row` is the 1-based row as a person sees it in the file or sheet. `position` is the 1-based column. `file.header_row` and `file.data_start_row` are stated. A zero-based data index is `source_row - data_start_row`. Spans are in Unicode code points, start inclusive, end exclusive.
- **`file`**: name, bytes, SHA-256, encoding, BOM, delimiter, sheets, row counts, the as-of date to use, the outcome column and its meaning.
- **`columns`**: position, header, header kind, true role, true type, protected and leakage flags, and `truth`: `pii` with a class, `quasi`, `free_text`, `lookalike` (with what it resembles and why) or `clean`. Cell counts, valid format variants, invalid and damaged counts with their rows. For XLSX, how many cells are stored as text, number or date. Date columns carry `date_format` (the most common format) and `format_counts`. Gender columns carry counts under the ids `class_m`, `class_f` and `class_other`, never the cell text.
- **`structure`**: blank, duplicate and unsafe headers, empty columns, preamble rows, merged ranges, total rows, ragged records, other sheets.
- **`defects`**: one entry per check, column and variant, with the count, the denominator the check should use, and the rows. From generator 0.1.2 on, a row or cell check leaves out the rows listed under `structure.total_rows`.
- **`overlaps`**: cells that count for two checks, for example a text Aadhaar in scientific notation (EXD-001 and VAL-021). Null markers inside missing values are by definition and are not listed.
- **`expected_findings`**: check id, column, count and denominator for every check and column, zero counts included.
- **`same_value_groups`** and **`scenarios`**: where one ID appears in several formats or columns, and the spec scenario facts with their rows.

`match` is `exact` or `heuristic` (EXD-002, EXD-003, STR-004, OUT-001), as the 2a design proposes.

### How each count is defined

Check ids are those of the 2a design catalogue. The tests restate these rules on their own (`tests/oracle.py`) and recount every file.

- Total rows (spec decision D29, generator 0.1.2): a row listed under `structure.total_rows` stays in the file and in `file.data_rows`. STR-004 reports it, out of all data rows. No other row or cell check counts it: not in `count`, not in `denominator`, not in its rows. STR-007 leaves it out too. The header and column counts (STR-001 to STR-003, STR-005, STR-006, STR-008) read every row. The `cells` counts under `columns` and the PII truth still cover every data row. The sum cell of a total row is no longer listed as an outlier.
- Missing: empty, blank after trimming, or one of the spec's three markers after trimming, any case.
- Dates: day first. Eight formats (numeric with `-`, `/` or `.`, ISO, `dd-Mon-yyyy`, two-digit-year forms). Numbers: plain, or with valid Indian or Western grouping commas.
- VAL-001 is listed for boolean, date and number columns only. For other types it depends on the engine's own type inference.
- VAL-005 counts two-digit years, and every numeric date in a column that also holds month-first cells.
- VAL-025 passes 9 to 18 digits after spaces and hyphens are removed.
- EXD-002 applies when nine cells in ten share one length. EXD-003 counts all-digit cells whose digits after the 15th are zero: always for a cell of 17 or more digits, and for a 16-digit cell only when at least 30% of the column's 16-digit cells end in 0. One real 16-digit number in ten ends in 0 by chance, and the generator's clean 16-digit accounts do too. The defect tape and the demo tape hold a bank account column that Excel has truncated whole: every 16-digit account in it ends in 0. The variant gives the length.
- UNQ-003 counts rows whose valid mobile sits under more than one customer id. Its denominator is rows with a valid mobile and a customer id.
- A row copy and its source are equal rows. The later one is counted (UNQ-001, UNQ-002).

### Variants of names and addresses

Each cell has exactly one variant. The first rule that fits wins, so a plain count of "all upper case" cells is larger than the `upper_case` variant.

- Name: `non_ascii` (Devanagari or Tamil script), then `latin_accent`, then `with_honorific` (first word is Mr, Mrs, Ms, Shri, Smt, Kum or Mx), then `initials` (any one-letter word), then `upper_case`, then `title_case`.
- Address: `non_ascii`, then `care_of` (starts with C/o), then `upper_case`, then `line_2` (locality, city and PIN only), then `with_pin` (ends in a six-digit PIN), then `line_1` (at most one comma), then `without_pin`.

### Rules that no check covers

- Outstanding principal is never above the disbursed amount, unless a defect is planted in one of the two cells.

If a row would fail a check that nothing planted, the build stops with an error. The manifest is the oracle, so it must be true.
