# PrepGate slice 2a design: ingest, value-free profile, checks, column roles, Inspect CLI

> Status: design pass, 27 Nov 2026. Written before the build. Business questions in section 13 are open until the maintainer answers them; where this document and `docs/specs/v0.1.md` disagree, the spec wins.

Status: design only, for review. No production code. Written 27 Nov 2026 against `CONSTITUTION.md`, `docs/specs/v0.1.md`, the slice 0a brief, and the 0a branch as it stood at commit `4428c7a` (read only, to match names).
All measurements used synthetic data made for this design, on an Apple M4 (10 cores, 24 GB), Python 3.12.15, Polars 2.2.0.

## Summary: the ten main decisions

1. **Read everything as text.** CSV and XLSX both land in one all-string Polars frame. Nothing is cast in Inspect. IDs, leading zeros and scientific notation are observed, never coerced.
2. **No new package for CSV.** Encoding is found from the BOM, then a strict UTF-8 decode, then strict Windows-1252. The standard `csv` module pre-scans records, field counts and the row cap before Polars parses.
3. **One new package: `python-calamine` 0.9.1 (MIT, no dependencies).** It gives each cell's stored type, merged ranges, sheet names and a password error. `openpyxl` was 6 times slower. `fastexcel` hides whether a cell was text or a number.
4. **Encrypted workbooks are refused by file signature**, before any parser runs. Legacy `.xls` is refused the same way.
5. **Two profile tiers, set by one flag.** A column shows value statistics only when `pii_cleared` is true. In 2a alone, no column is cleared. Shapes are withheld for free text and for any shape that covers fewer than 10 rows or fewer than 10 distinct values.
6. **42 checks in one YAML catalogue.** 34 belong to 2a and 8 to 3a (ID formats and the shared-mobile check). All cell and row checks compile to Polars expressions and run in one pass. No Python per-cell code in checks.
7. **42 column roles with 473 header synonyms.** Matching is exact synonym, then token match, then type agreement. A prototype resolved 110 of 110 header variants I wrote. The engine suggests, a person confirms.
8. **Drop Pandera from 2a.** Its error report carries failing cell values (measured), it gives no denominators, and it adds 10 packages. Plain Polars did the same checks in 0.025 s on 500,000 rows.
9. **Performance is not the risk in 2a.** Inspect on the 100,000-row, 42-column CSV took 2.8 s on two threads and 0.41 GB. The XLSX read took 3.9 s and 0.63 GB. 2a's budget: 15 s for CSV and 30 s for XLSX on the demo container.
10. **Split into two PRs.** First: ingest, parsing, profile, roles, CLI. Second: check engine, catalogue, findings, manifest comparison, speed gate. One finding to act on now: a 42-column tape hits the 50 MB cap at about 130,000 rows, so the 500,000-row cap only binds for narrow files.

## Words used in this document

- **Text grid:** the all-string frame built by ingest. One row per file record, one column per file column.
- **Missing:** a cell that is empty, blank after trimming, or a null marker from config.
- **`source_row`:** the 1-based row number as a spreadsheet shows it. The first row of the file or sheet is 1. Preamble rows and the header row count. This is the only row number PrepGate shows.
- **Cleared:** `columns[name].pii_cleared` is true. Only PII detection (slice 3a) may set it.

## 1. Ingest

### 1.1 Shape of the step

- `ingest` is one step on the 0a protocol: `name = "ingest"`, `phase = "inspect"` (it also runs first in Apply, see 1.9).
- Input: the raw file key in the storage adapter, plus run inputs (1.8).
- Output: `ctx.frame` as the text grid with safe column names, column metadata started, an in-memory ingest report, and a lineage event for every column (1.10).
- Ingest never writes a file. The raw bytes never touch the engine's disk.

### 1.2 Order of work

1. **Size cap first.** Ask the storage adapter for the object size. Over `max_bytes` (50 MB): refuse with `FILE_TOO_LARGE`. Nothing is read.
2. **Bounded read.** Read at most `max_bytes + 1` bytes into memory. Compute SHA-256 while reading. An empty object is refused with `FILE_EMPTY`.
3. **Sniff the container from the first bytes, not the file name.**
   - `50 4B 03 04` (zip): must hold `[Content_Types].xml` and `xl/workbook.xml`. Then it is XLSX. A zip without them is refused (`UNSUPPORTED_FILE_TYPE`).
   - `D0 CF 11 E0 A1 B1 1A E1` (OLE2 compound file): read the directory sector. An entry named `EncryptedPackage` or `EncryptionInfo` means a password-protected workbook: refuse with `WORKBOOK_ENCRYPTED`. Otherwise it is a legacy `.xls` or other OLE2 file: refuse with `UNSUPPORTED_FILE_TYPE`.
   - UTF-16 BOM (`FF FE` or `FE FF`) or any NUL byte in the first 64 KB: refuse with `ENCODING_UNSUPPORTED`.
   - Anything else is treated as CSV text.
4. Parse by type (1.3 or 1.4) into the raw grid: all strings, no header, empty cells as null.
5. Structure analysis on the raw grid (1.5).
6. Cut the grid into header and data, name the columns safely (1.6), set `ctx.frame`.
7. Drop the raw bytes. Emit lineage.

Measured: the encrypted synthetic workbook I made starts with the OLE2 magic, and its directory lists `Root Entry`, `EncryptedPackage`, `DataSpaces`, `Version`. The signature test needs only `struct` from the standard library. `python-calamine` also raises `PasswordError` on it, which stays as a second guard.

### 1.3 CSV

**Encoding, with no new package:**
- Bytes `EF BB BF` at the start: UTF-8 with BOM. The BOM is stripped before parsing.
- Else try a strict UTF-8 decode of the whole buffer. Success: UTF-8.
- Else try a strict Windows-1252 decode. Success: Windows-1252. Python's codec rejects the five bytes that Windows-1252 leaves undefined (81, 8D, 8F, 90, 9D).
- Else refuse with `ENCODING_UNSUPPORTED`.
- Honest limit: almost any byte stream decodes as Windows-1252. The profile reports `encoding: "windows-1252", encoding_basis: "fallback"`. The decode is reversible, so no byte is lost even if the true encoding was another single-byte code page.
- A Windows-1252 file is turned into UTF-8 in memory (`decode` then `encode`) because Polars reads UTF-8 only. Measured cost: 0.05 s for 38 MB.

**Delimiter:**
- Candidates from config: comma, semicolon, tab, pipe.
- Read the first 50 records with the standard `csv` module once per candidate. Pick the candidate with more than one field, the most consistent field count, then the widest. Ties go to the earlier candidate in the config list.
- One field under every candidate: a one-column file, read as comma.
- The CLI can override with `--delimiter`.
- Quote character is `"` with doubled quotes inside. Not configurable in v0.1.
- Ingest keeps the dialect on the context for the export step, as 3a's draft asks: encoding, BOM, delimiter, quote character and line ending (`\r\n` or `\n`, with a flag if the file mixes them).

**Pre-scan (standard `csv` module, streaming, constant memory):**
- Counts records and counts fields per record. Stops and refuses with `ROW_CAP_EXCEEDED` once records pass `max_rows + header_scan_rows + 1`.
- Gives the grid width (the widest record) and the list of records with a different field count (for STR-007).
- Measured: 0.24 to 0.46 s for 38 to 50 MB. 1.7 s for 190 MB.

**Parse (Polars):**
- Prepend our own header line `c001,c002,...` of the grid width, then `pl.read_csv(..., has_header=True, infer_schema=False)`. Every column is a string. The file's own header row becomes grid row 0.
- Why the synthetic header: without it, Polars 2.2.0 raises on a record with more fields than the first (measured), and `truncate_ragged_lines=True` would drop the extra fields silently. With it, short records are padded with nulls and long records fit.
- Blank lines stay as all-null rows (measured). No row is dropped.
- **Safety check:** the Polars row count must equal the pre-scan record count. If not, refuse with `CSV_UNREADABLE`. This catches a quoting disagreement between the two parsers before it can merge or split rows.
- Every Polars call in ingest sits inside one `try` that maps any exception to an `EngineError` code. The exception text is never read. Measured reason: a strict cast or strict date parse in Polars 2.2.0 puts the failing cell value in the exception message.

### 1.4 XLSX

**Options compared on the same synthetic 100,000-row, 42-column workbook (30.8 MB):**

| | `python-calamine` 0.9.1 | `fastexcel` 0.21.0 | `openpyxl` 3.1.5 (read-only) |
|---|---|---|---|
| Read time | 3.9 s (chunked, with per-cell type) | 2.0 s | 25.3 s |
| Peak memory | 0.63 GB | 0.55 GB | 0.05 GB |
| Stored type per cell | Yes (str, float, bool, date) | No. Column type only. A mixed column becomes all text | Yes |
| Number format per cell | No | No | Yes |
| Merged ranges | Yes | Not in the API I inspected | Not in read-only mode |
| Sheet names without loading sheets | Yes, 0.01 s | Yes | Yes. But reading just 1,000 rows of a shared-strings workbook cost 6 s and 0.25 GB |
| Encrypted workbook | `PasswordError` | Generic `CalamineError` | Not tested |
| Pulls in | Nothing | Nothing (Arrow hand-off to Polars) | `et-xmlfile` |
| Licence | MIT | MIT | MIT |

**Choice: `python-calamine`.**
- The Excel damage checks need the stored type of each cell. Measured: `fastexcel` in string mode renders a numeric Aadhaar cell as `412345678901`, the same text as a clean cell, so the damage becomes invisible. `python-calamine` reported exactly 1,800 numeric cells in the Aadhaar column of the test workbook.
- `openpyxl` is the only one that gives the number format, and it is too slow for the 3-minute target.

**What we give up: the number format.**
- We cannot say "this cell is displayed as 4.12346E+11". We can say "this ID cell is stored as a number with 12 or more digits". Excel's General format shows such a number in scientific notation.
- So EXD-001 counts numeric-stored ID cells of 12 or more digits. A cell with a custom format such as `0` would display in full and is still counted, because the stored value is a number, not text. The pack says this in plain words.
- A percent format is also invisible: 12% is stored as 0.12. See question B6.

**Reading:**
- Open the workbook from the in-memory bytes (`CalamineWorkbook.from_filelike`).
- **Zip guard before parsing:** total uncompressed size from the zip directory must be at most `max_unpacked_mb` (1,024). The 30.8 MB test workbook unpacks to 216 MB. Over the guard: refuse with `WORKBOOK_UNPACKED_TOO_LARGE`.
- **Sheet listing:** worksheets only (chart sheets are skipped), in workbook order, each with index, name and a visible flag.
- **Sheet choice:** one worksheet: use it. More than one and no choice given: refuse with `SHEET_CHOICE_REQUIRED`. The caller lists sheets (`prepgate-engine sheets`) and asks the person. STR-006 then reports the other sheets as information.
- **Row cap:** read the `<dimension ref>` hint from the first 2 KB of the chosen sheet's XML when present (measured: instant). Over the cap: refuse before parsing. The hint can be absent or wrong, so the real row count is checked again after the sheet loads.
- The hint and the sheet's path inside the zip are found with regular expressions on a bounded read. No standard-library XML parser is run on file content, because those parsers can be made to expand a small file into a very large one.
- **Cells to text, in chunks of 20,000 rows:**

| Stored cell | Text in the grid | Kind code |
|---|---|---|
| Empty, or empty string | null | 0 |
| String | the string, untouched | 1 |
| Number | shortest round-trip decimal, written out in full. `412345678901.0` becomes `412345678901`. `1.23456789012345e+17` becomes `123456789012345000`. `12.5` stays `12.5` | 2 |
| Boolean | `TRUE` or `FALSE` | 3 |
| Date or date-time (Excel date format) | ISO text, `2026-10-31` or `2026-10-31T09:30:00` | 4 |
| Error (`#N/A`, `#DIV/0!`) | the error text | 5 |

- The kind codes form a `UInt8` side frame, same shape as the grid (4 MB for 100,000 by 42). It lives in `ctx.scratch["cell_kind"]` until the phase ends. The Excel damage checks read it. It is never written out.
- Rendering a stored number as digits is not a repair. It is the stored value. The digits Excel dropped stay dropped.
- Formulas: the cached value is read. Hidden rows and columns are read like any other.
- To verify in the build: how `python-calamine` returns error cells and formulas with no cached value. I did not test those two.

### 1.5 Structure analysis (value-free)

Runs on the raw grid. Looks at cells only to classify them (empty, label-like, number-like, date-like). Reports counts and row numbers, never text.

**Header row:**
- Scan the first `header_scan_rows` (30) rows.
- The header is the first row where filled cells are at least `header_fill_min` (0.7) of the grid width and at least `label_share_min` (0.8) of the filled cells look like labels. A label is 64 characters or fewer and does not parse as a number or a date.
- If the next row is also label-like and the row after is data-like, the lower row is the header and the upper row counts as a band row.
- Rows above the header are **preamble** (titles, merged bands). They are counted in STR-005.
- No header found: all columns get position names, every row is data, STR-008 reports it.
- The CLI can override with `--header-row N` (a `source_row` number).

**Merged cells (XLSX):** `merged_cell_ranges` from the reader. Ranges in the header zone and in the data zone are counted apart in STR-005.

**Total rows at the foot:** look at the last `foot_scan_rows` (5) non-blank rows. A row is a suspect when:
- a cell, trimmed and lower-cased, equals a word in `total_keywords` or starts with "total", or
- the row is sparse (filled cells at most half the usual count) and a number in it equals the sum of that column above it, within `sum_tolerance`.

Suspect rows are reported in STR-004 with their `source_row`. They are **not** removed. See question B3.

**Other facts collected:** blank headers, duplicate headers, empty columns, records with the wrong field count (CSV), fully blank rows.

Measured on the messy synthetic workbook: filled-cell counts for the first four rows were 1, 2, 42, 41 and for the last two rows 41, 2. The reader returned both merged ranges. The signals above separate the title row, the merged band, the header and the total row.

### 1.6 Column names and header safety

A header is file content. If a file has no header row, the first data row would become the "headers" and be shown on screen. So every header passes a safety test before it is used:

- 64 characters or fewer after trimming,
- no run of 9 or more digits,
- no `@`,
- does not parse as a number or a date,
- does not match the PAN shape (`AAAAA9999A`).

Outcomes:
- Safe header: the column takes the trimmed header text as its name.
- Blank header: named `column_007` (position, 1-based). Counted in STR-001.
- Duplicate header: later ones get `__2`, `__3`. Counted in STR-002.
- Unsafe header: named `column_007`. The header text is not kept anywhere. Counted in STR-008.

Sheet names pass the same test before they are listed. An unsafe sheet name is listed as its index only.

### 1.7 Caps

| Cap | Default | Enforced | Error code |
|---|---|---|---|
| File size | 50 MB | From the adapter's size, before any read. Again by the bounded read | `FILE_TOO_LARGE` |
| Data rows | 500,000 | CSV: in the streaming pre-scan, before Polars parses. XLSX: from the dimension hint before parsing, and from the real count after | `ROW_CAP_EXCEEDED` |
| Unpacked XLSX size | 1,024 MB | From the zip directory, before parsing | `WORKBOOK_UNPACKED_TOO_LARGE` |
| Columns | 1,000 | CSV pre-scan, XLSX sheet width | `TOO_MANY_COLUMNS` |

- All caps are config values in `config/ingest/ingest.yaml`. Tests use small caps and small files.
- The web app refuses an over-size upload before storage (slice 2b). The engine checks again because the CLI has no web app in front of it.
- **Measured fact about the two main caps:** my 42-column synthetic tape is 379 bytes a row. 100,000 rows are 37.9 MB. 500,000 rows are 190 MB. The 50 MB cap stops a 42-column tape at about 130,000 rows. See question B1.

### 1.8 Run inputs for Inspect

| Input | Needed | Notes |
|---|---|---|
| Raw file key | Yes | In the storage adapter |
| As-of date | Yes | ISO date. Timeliness checks read it |
| Sheet | When the workbook has more than one worksheet | By index or name |
| Outcome column and meaning | No | Meaning is one of converted, churned, topped_up, defaulted, other |
| Use cases | No | Recorded for 4a |
| Reviewed `columns.json` | No | The draft that Inspect wrote, edited on the review screen or by hand. 2a reads `role`, `outcome`, `protected` and `leakage_suspect` from it. 3a reads the masking fields from the same file. Without it, suggestions are used (section 6.4) |
| Delimiter, header row | No | Overrides for odd files |

Command line, on top of 0a's `prepgate-engine run --input --out --config --phase --workspace`:

| Flag | Meaning |
|---|---|
| `--as-of 2026-10-31` | As-of date. Required for `--phase inspect` |
| `--sheet NAME` or `--sheet-index N` | Sheet choice |
| `--outcome COLUMN --outcome-meaning converted` | Outcome column and meaning |
| `--use-case credit_model` (repeatable) | Use cases |
| `--columns reviewed_columns.json` | Reviewed column choices |
| `--delimiter ";"`, `--header-row N` | Overrides |

- New command: `prepgate-engine sheets --input FILE`. Prints the worksheet list as JSON and reads no cell.
- The existing one-line JSON result on standard output gains `profile` and `findings` file names. Nothing else is printed.

The outcome:
- The named column must exist. If not: `OUTCOME_COLUMN_NOT_FOUND`.
- The engine sets `outcome: true` on that column and stores the meaning. It never picks an outcome on its own. A dictionary match on a header like `converted_flag` is only a suggestion.

### 1.9 What is in memory, and for how long

| Thing | Size (100,000 by 42) | Lives from | Until |
|---|---|---|---|
| Raw file bytes | File size, at most 50 MB | The bounded read | The text grid is built. Then dropped |
| CSV pre-scan stream | A few KB | Pre-scan start | Pre-scan end |
| Windows-1252 transcode copy | 1 to 3 times the file size | Transcode | Parse end |
| Header line plus bytes copy for Polars | File size | Parse start | Parse end |
| XLSX workbook as parsed by calamine | The largest item. Peak process memory 0.63 GB | Sheet load | Last chunk converted. Then dropped |
| Text grid (`ctx.frame`) | 34 MB by Polars' estimate | Parse end | End of the phase |
| Cell kind frame (XLSX only) | 4 MB | Parse end | End of the phase |
| Parsed shadow columns (dates, numbers) | 11 MB | Start of `check` | End of `check` |
| First 30 and last 5 grid rows for structure analysis | Small | Structure analysis | Structure analysis end |

- Nothing above is written to disk, logged or returned.
- The engine is stateless between phases. **Apply ingests the raw file again**, the same way, because a saved working copy would be a third place where raw values live, which the constitution rules out. Same file and same config give the same grid.
- Peak process memory measured for the whole of 2a's work: 0.41 to 0.57 GB for the CSV, 0.63 GB for the XLSX read.

### 1.10 Lineage and errors

- 0a's `emit` names one column per event, and its runner demands an event for every column whose fingerprint changed. Ingest creates every column, so it emits one `column_loaded` event per column. Parameters: `position` and, when the header was replaced, `renamed_because` (`blank`, `duplicate` or `unsafe`).
- Plus one `file_loaded` event with no column. Parameters: `format`, `encoding`, `delimiter`, `sheet_index`, `header_row`, `data_start_row`, `data_rows`, `column_count`, `sha256`, `size_bytes`. All are numbers or fixed strings. None comes from a cell. It replaces the placeholder's `raw_file_registered` event and keeps its two parameters.
- `profile` and `check` change no data, so they write no transform events.
- New codes in 0a's `ErrorCode`, each with a fixed text in `MESSAGES` that ends "Nothing was stored.": `FILE_TOO_LARGE`, `FILE_EMPTY`, `ROW_CAP_EXCEEDED`, `TOO_MANY_COLUMNS`, `UNSUPPORTED_FILE_TYPE`, `WORKBOOK_ENCRYPTED`, `WORKBOOK_UNPACKED_TOO_LARGE`, `ENCODING_UNSUPPORTED`, `CSV_UNREADABLE`, `SHEET_CHOICE_REQUIRED`, `SHEET_NOT_FOUND`, `NO_DATA_ROWS`, `OUTCOME_COLUMN_NOT_FOUND`, `AS_OF_DATE_INVALID`.
- 0a's `EngineError` takes a code and whole numbers only. That fits: a message may carry a size and a limit ("This file is 70 MB. The limit is 50 MB."). It cannot carry file content.
- 0a's log events are a closed list. 2a adds its event names (step started, step finished, counts) to that list and logs nothing else.

### 1.11 Draft of `config/ingest/ingest.yaml`

```yaml
version: 0.1.0
caps:
  max_bytes: 52428800          # 50 MB
  max_rows: 500000             # data rows
  max_columns: 1000
  max_unpacked_mb: 1024        # XLSX zip guard
csv:
  encodings: [utf-8-sig, utf-8, windows-1252]   # tried in this order
  delimiters: [",", ";", "\t", "|"]
  sniff_records: 50
  quote_char: "\""
xlsx:
  chunk_rows: 20000
structure:
  header_scan_rows: 30
  header_fill_min: 0.7
  label_share_min: 0.8
  foot_scan_rows: 5
header_safety:
  max_chars: 64
  max_digit_run: 8
  forbid_chars: ["@"]
  forbid_shapes: ["AAAAA9999A"]
```

## 2. Type inference on text columns

### 2.1 Rules

- Inference never changes `ctx.frame`. It builds Polars expressions over a trimmed view and reads back counts only.
- All parsing uses `strict=False`. A cell that does not parse becomes null in the view. Nothing raises, so no exception can carry a value.
- The expression builders live in one small package, `prepgate_engine/parsing/`. Profile and checks use them to **read** a column. They never rewrite a cell.
- 3a's standardise **rewrites** cells and is stricter on purpose: its draft leaves two-digit years alone and rewrites an all-numeric date only when the column itself proves day or month first. So a cell can count as a readable date in a check and still be left as it was by standardise. That is consistent: a check measures, a fix changes.
- What must not differ is the vocabulary: one null-marker list, one date-format list, one grouping pattern, shared through config (question T11).

### 2.2 Candidate types

For each column, over its non-missing cells, compute the share that fits each candidate. Each test is an anchored regular expression or a non-strict parse.

| Type | A cell fits when |
|---|---|
| `boolean` | It is in the boolean token list (y, n, yes, no, true, false, 0, 1), and the column has at most 2 distinct values |
| `date` | It matches a configured date format's pattern and names a real day (2.3) |
| `integer` | Optional sign and digits, no leading zero (a lone `0` is fine) |
| `decimal` | Optional sign, digits, a point, digits |
| `amount` | An integer or decimal with valid grouping commas (Indian `1,00,000` or Western `100,000`), with an optional `Rs`, `Rs.`, `INR` or rupee sign in front |
| `id` | Digits or letters and digits with no spaces, where the column is high-cardinality (distinct over non-missing at least 0.5) and one length covers at least 90% of cells. Any all-digit column with leading zeros is `id`, never `integer` |
| `code` | No spaces, 12 characters or fewer, not `id` |
| `category` | At most 50 distinct values and distinct over non-missing at most 0.05 |
| `free_text` | Mean length above 30, or more than half the cells contain a space |
| `text` | Whatever is left |

Decision:
- The column's type is the first type in the order above whose share is at least `type_share_min` (0.95).
- No type reaches it: `mixed`, with the two largest shares reported.
- No non-missing cell: `empty`.
- `parse_share` = cells that fit the chosen type / non-missing cells. It is two counts. No value is involved in reporting it.

Two rules protect IDs:
- A column with leading zeros is never typed as a number, so standardise will never strip the zeros.
- A grouping comma is accepted only when the whole cell matches the grouping pattern. Measured reason: stripping commas blindly turns `1,2,3` into 123.

### 2.3 Dates

Formats are config. Each has a gate pattern and a parse format. Day comes first, as in India.

| Label | Example | Gate pattern | Parse format |
|---|---|---|---|
| `dmy_dash` | 27-11-2026 | `^\d{1,2}-\d{1,2}-\d{4}$` | `%d-%m-%Y` |
| `dmy_slash` | 27/11/2026 | `^\d{1,2}/\d{1,2}/\d{4}$` | `%d/%m/%Y` |
| `dmy_slash_yy` | 27/11/26 | `^\d{1,2}/\d{1,2}/\d{2}$` | `%d/%m/%y` |
| `dmy_dash_yy` | 27-11-26 | `^\d{1,2}-\d{1,2}-\d{2}$` | `%d-%m-%y` |
| `iso` | 2026-11-27 | `^\d{4}-\d{2}-\d{2}$` | `%Y-%m-%d` |
| `dmy_mon` | 27-Nov-2026 | `^\d{1,2}-[A-Za-z]{3}-\d{4}$` | `%d-%b-%Y` |
| `dmy_mon_yy` | 27-Nov-26 | `^\d{1,2}-[A-Za-z]{3}-\d{2}$` | `%d-%b-%y` |
| `dmy_dot` | 27.11.2026 | `^\d{1,2}\.\d{1,2}\.\d{4}$` | `%d.%m.%Y` |
| `iso_datetime` | 2026-10-31T09:30:00 | ISO date and time | from XLSX date cells |

Measured traps that the gate patterns exist to stop (Polars 2.2.0):
- `%Y` accepts a two-digit year. `27/11/26` parsed with `%d/%m/%Y` gives year 26. `27-11-26` even parses as ISO, giving the year 27.
- `%y` puts 00 to 69 in the 2000s. A date of birth written `27/11/65` becomes 2065.
- `%b` is case-blind (`27-NOV-2026` parses), which is what we want.
- `31-02-2026` and `11/27/2026` fail every format, as they should.

So:
- A cell is parsed only by the format whose gate pattern it matches. Patterns do not overlap.
- Two-digit years get their century from our own rule, not the library's (question T3).
- The column records how many cells each format matched. VAL-004 reports cells outside the most common format. VAL-005 reports two-digit years and day and month doubt.
- Day and month doubt uses the same evidence rule as 3a's draft. A first number above 12 proves day first. A second number above 12 proves month first. Checks read numeric dates day first, the Indian default. VAL-005 counts the numeric date cells in a column that has no proof, or proof both ways.

### 2.4 Draft of `config/parsing/parsing.yaml`

```yaml
version: 0.1.0
null_markers: ["na", "-", "null"]   # spec section 5, plus blank. Compared after trim and lower-case. See question B11
boolean_tokens: ["y", "n", "yes", "no", "true", "false", "0", "1"]
currency_prefixes: ["rs", "rs.", "inr", "₹"]
type_inference:
  type_share_min: 0.95
  id_distinct_ratio_min: 0.5
  id_modal_length_share_min: 0.90
  code_max_chars: 12
  category_max_distinct: 50
  category_max_distinct_ratio: 0.05
  free_text_mean_chars: 30
  free_text_space_share: 0.5
dates:
  day_first: true
  two_digit_year:
    window_past_years: 60      # see question T3
    birth_dates_never_future: true
  formats:
    - {label: dmy_dash,     gate: '^\d{1,2}-\d{1,2}-\d{4}$',            parse: "%d-%m-%Y"}
    - {label: dmy_slash,    gate: '^\d{1,2}/\d{1,2}/\d{4}$',            parse: "%d/%m/%Y"}
    - {label: dmy_slash_yy, gate: '^\d{1,2}/\d{1,2}/\d{2}$',            parse: "%d/%m/%y"}
    - {label: dmy_dash_yy,  gate: '^\d{1,2}-\d{1,2}-\d{2}$',            parse: "%d-%m-%y"}
    - {label: iso,          gate: '^\d{4}-\d{2}-\d{2}$',                parse: "%Y-%m-%d"}
    - {label: dmy_mon,      gate: '^\d{1,2}-[A-Za-z]{3}-\d{4}$',      parse: "%d-%b-%Y"}
    - {label: dmy_mon_yy,   gate: '^\d{1,2}-[A-Za-z]{3}-\d{2}$',      parse: "%d-%b-%y"}
    - {label: dmy_dot,      gate: '^\d{1,2}\.\d{1,2}\.\d{4}$',          parse: "%d.%m.%Y"}
type_compatibility:            # role expected_type: inferred types that agree
  id: [id, code, integer]
  code: [code, id, integer, category]
  category: [category, code, boolean, text]
  date: [date]
  amount: [amount, integer, decimal]
  number: [decimal, integer, amount]
  integer: [integer]
  boolean: [boolean, category]
  text: [text, free_text, category]
  free_text: [free_text, text]
```

## 3. `profile.json`

### 3.1 The gate between the two tiers

- The profile step reads one field per column: `pii_cleared` (default false).
- Only PII detection may set it. In 2a there is no detection, so every column is in the value-free tier.
- The cleared tier is built and tested in 2a by setting the flag in a test. No production path in 2a sets it.
- The two tiers are two separate JSON shapes. A value-free column has no key for a range, a quantile or a value. A test validates each column against its tier's schema with unknown keys forbidden.

### 3.2 Schema

One value-free column is shown. Counts are from the synthetic tape.

```json
{
  "schema_version": "1.0",
  "run_id": "r_0001",
  "file": {
    "format": "csv",
    "encoding": "utf-8",
    "encoding_basis": "strict_decode",
    "delimiter": ",",
    "bom": false,
    "line_ending": "\n",
    "sheet_index": null,
    "other_sheets": 0,
    "header_row": 1,
    "data_start_row": 2,
    "data_rows": 100000,
    "columns": 42,
    "preamble_rows": 0,
    "merged_ranges": 0,
    "raw_bytes": 37933688,
    "raw_sha256": "<64 hex>"
  },
  "run_inputs": {
    "as_of_date": "2026-10-31",
    "outcome_column": "converted_flag",
    "outcome_meaning": "converted",
    "use_cases": ["credit_model"]
  },
  "config": {
    "parsing": {"version": "0.1.0", "sha256": "<64 hex>"},
    "profile": {"version": "0.1.0", "sha256": "<64 hex>"},
    "dictionary": {"version": "0.1.0", "sha256": "<64 hex>"}
  },
  "columns": [
    {
      "name": "pan",
      "position": 26,
      "header_shown": true,
      "tier": "value_free",
      "rows": 100000,
      "missing": 0,
      "missing_rate": 0.0,
      "null_marker_count": 0,
      "non_missing": 100000,
      "distinct_count": 100000,
      "inferred_type": "id",
      "parse_share": 1.0,
      "type_shares": {"id": 1.0, "code": 1.0},
      "length": {"min": 10, "max": 10},
      "shapes": {
        "status": "listed",
        "top": [{"shape": "AAAAA9999A", "count": 100000}],
        "withheld_shapes": 0,
        "withheld_rows": 0
      },
      "date_formats": null,
      "xlsx_stored": null,
      "role_suggestion": {
        "role": "pan", "score": 0.98, "band": "high",
        "evidence": ["exact_synonym", "type_agrees"],
        "alternatives": [], "unit_hint": null
      },
      "outcome": false,
      "protected": false,
      "leakage_suspect": {"flag": false, "basis": null}
    }
  ]
}
```

**Value-free tier, per column:** `rows`, `missing`, `missing_rate`, `null_marker_count`, `non_missing`, `distinct_count`, `inferred_type`, `parse_share`, `type_shares`, `length.min`, `length.max`, `shapes`, `date_formats` (counts per format label), `xlsx_stored` (counts per stored kind), `role_suggestion`, `outcome`, `protected`, `leakage_suspect`.

**Cleared tier adds one object, `values`** (numbers here are made up to show the shape):

```json
"values": {
  "numeric": {
    "min": 7.0, "max": 36.0, "mean": 21.48,
    "quantiles": {"p01": 7.29, "p05": 8.45, "p25": 14.2, "p50": 21.5, "p75": 28.7, "p95": 34.5, "p99": 35.7}
  },
  "dates": {"min": "2019-01-01", "max": "2026-05-23"},
  "top_values": [{"value": "PL", "count": 12540}, {"value": "HL", "count": 12511}],
  "top_values_withheld": 0
}
```

- `numeric` for integer, decimal and amount columns. `dates` for date columns. `top_values` for boolean, category and code columns, at most 10, each with a count of at least `min_group_size`.
- A free-text column never gets `top_values`, cleared or not.
- Same file and same config give a byte-identical file: keys sorted, columns by position, shapes sorted by count then text, numbers rounded to 6 places, no clock time inside.

### 3.3 The risk: can shapes or distinct counts leak PII?

Yes, in four ways. Each has a guard.

**Risk 1. A shape can be a value in disguise.**
- A gender column holds `Male` and `Female`. Their shapes are `Aaaa` and `Aaaaaa`. Shape counts would show the gender split before the column is cleared. The same happens for caste codes (`AA`, `AAA`), a Y or N flag in mixed case, or any short code list.
- A one-digit code has the single shape `9`. Harmless alone, but the same logic applies.
- **Guard: a shape is listed only if it covers at least `min_group_size` (10) rows and at least `min_group_size` distinct values.** A shape that stands for one or a few values is withheld.
- Measured on the synthetic tape: `gender`, `product`, `marital_status` and `converted_flag` were withheld. `pan` listed `AAAAA9999A`. `mobile`, `pin_code`, `LAN`, the date columns and `email` were listed.

**Risk 2. A rare shape points at one row.**
- A name shape such as a 6-letter word, an 11-letter word and a 4-letter word may be unique. With outside knowledge it confirms that a known person is in the file.
- **Guard: the same row minimum.** Shapes under 10 rows are folded into `withheld_shapes` and `withheld_rows`.

**Risk 3. Shapes of free text.**
- A frequent canned remark has one shape with a large count, and its word lengths can give the phrase away. A name inside a remark shows as a capitalised word.
- **Guard: no shapes at all for free text.** A column with mean length above 30, or with a space in more than half its cells, reports `shapes.status: "withheld_free_text"` and only the length range. Full-name columns fall under this rule because they contain spaces.
- A one-word name column (first name alone) has no spaces, so its shapes are listed. They show word lengths over groups of ten or more rows and values, not names.
- **Guard: shape length cap.** A value longer than `max_shape_chars` (32) gets no shape.

**Risk 4. Characters that pass through.**
- A shape keeps punctuation. An unusual symbol could carry meaning.
- **Guard: a fixed alphabet.** Upper-case letters of any script become `A`. Lower-case and caseless letters and combining marks become `a`. Digits of any script become `9`. Space and `- / . , : @ + ( ) _ # & '` stay. Everything else becomes `?`. Tested with Tamil and Devanagari text.

**Distinct counts.**
- An exact distinct count says how many different values exist, not what they are. I keep it exact: the uniqueness checks and the outcome gate need it.
- It leaks nothing about a person on a file of normal size. On a tiny file every count is nearly personal.
- **Guard: small-file rule.** Below `min_rows_for_counts` (10 × `min_group_size` = 100 rows), the profile reports missing counts and types only, no shapes and no distinct counts.

**Lengths.** Minimum and maximum length are kept. They are coarse and are in the spec's value-free list.

**The cleared tier has its own risk.** An exact minimum or maximum is one person's value (the highest income in the file). The spec asks for ranges on cleared columns, so I keep them. See question B5 on quasi-identifiers.

### 3.4 Draft of `config/profile/profile.yaml`

```yaml
version: 0.1.0
privacy:
  min_group_size: 10           # rows, and distinct values, behind any listed shape or top value
  min_rows_for_counts: 100
  max_shape_chars: 32
  max_shapes_listed: 10
  max_top_values: 10
  shape_alphabet_keep: " -/.,:@+()_#&'"
cleared_tier:
  quantiles: [0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99]
```

## 4. The check catalogue

### 4.1 How checks run

- `check` is one step. It is also a plain function: `run_checks(view, columns, config, run_inputs, stage)`. Inspect calls it once. Apply calls it before and after standardise, for the two scores in 4a. `stage` is `inspect`, `before` or `after`.
- **The view.** At the start, the step builds a parsed shadow once: a date expression for every date column and a number expression for every number column, from the builders in `prepgate_engine/parsing/`. If a column is already typed (after standardise), the shadow is the column itself. Measured: 0.14 s for 17 columns of 100,000 rows on two threads.
- **Each check compiles to expressions.** A cell or row check gives, per target, a boolean `fail` expression and a boolean `examined` expression. The engine collects `fail.sum()`, `examined.sum()` and `fail.arg_true().head(sample_rows)` for every target into **one** lazy `select`. One pass over the data, in parallel.
- Column and file checks (structure, outcome classes, timeliness) compute their counts from the ingest report or from simple aggregates.
- **No Python per-cell code.** `map_elements`, `apply` and row loops are not used in checks or profile. A test scans the package for them.
- **Start-up validation.** Every catalogue entry must have code registered under its id, and every registered check must have an entry. A mismatch stops the engine with a config error. This is how "every check in config runs" (acceptance criterion 5) is enforced, not hoped for.
- **A check that cannot run still reports.** Its finding has `status: "not_run"` and a reason: `role_not_mapped`, `outcome_not_named`, `as_of_missing`, `not_xlsx`. Or `status: "not_evaluable"` with `denominator: 0`.
- Checks change no data, so the runner's fingerprint test passes without lineage events.

### 4.2 Denominators, stated once

- Completeness checks count over all data rows.
- Validity checks count over non-missing cells, so a missing cell is not punished twice.
- Domain checks count over cells that parsed. A cell that does not parse belongs to VAL-002 or VAL-003.
- Consistency checks count over rows where both sides parsed.
- `pass_share = 1 - count / denominator`, rounded to 6 places. `count` and `denominator` are always stored, so the share can be recomputed exactly.

### 4.3 Value-free outputs from checks

A finding is counts, row numbers and config values. Three checks could leak a statistic, so they are fenced:

- **OUT-001** computes a median and a spread from the data. They are never written for a column that is not cleared. Only the count is.
- **TIM-001** would reveal the latest date if it printed the lag in days. For a column that is not cleared it prints only pass or fail. For a cleared column it adds `lag_days`.
- **TIM-003** lists the empty months only for a cleared column. Otherwise it gives the count.

### 4.4 Counts

- 42 checks in the catalogue. 34 are 2a. 8 are 3a: UNQ-003 and VAL-020 to VAL-026.
- The spec says "about 30". 34 of the entries map to a bullet in spec section 5. 4 exist because a gate in section 8 needs a number (CMP-003, VAL-013, VAL-030, UNQ-003). 4 are additions of this design and can be cut: STR-007 (ragged CSV rows), STR-008 (header looks like data), VAL-005 (ambiguous dates), TIM-002 (dates after the as-of date).
- Excel damage is filed under the RBI dimension **validity**, with `family: excel_damage`.
- The YAML below was loaded with PyYAML and cross-checked: ids are unique, every role it names exists in the dictionary.

### 4.5 `config/checks/checks.yaml`

```yaml
# config/checks/checks.yaml
# The check catalogue. Every check here runs on every Inspect and reports
# id, column, count, denominator and pass share. A check that cannot run says why.
#
# Keys per check
#   id          stable id, never reused
#   name        short plain name
#   dimension   completeness | consistency | timeliness | validity   (RBI draft, para 15)
#               structure | uniqueness | outliers                    (PrepGate's own)
#   family      finer grouping for the screen and the pack
#   unit        what one count is: cell | row | column | file
#   measures    what is counted as a failure
#   pass_share  the formula. count = failures, denominator = units examined
#   severity    default only: gate_candidate | warning | info. Gates and weights live in config/readiness/.
#   roles       column roles the check needs. all_of must all be mapped. any_of: runs once per mapped role.
#   applies_to  file         one finding for the file
#               all_columns  one finding per column
#               roles        one finding per column (or column pair) mapped to the roles
#               types        one finding per column whose inferred type is in `types`,
#                            plus every column mapped to a role in roles.any_of
#   params      defaults. Values marked "starting value" need the maintainer's yes.
#   slice       2a or 3a (3a = needs PII classes or the PII normalisers).
#               Entries marked 3a are shown so the catalogue is complete. The 2a PR ships
#               without them. Slice 3a adds each entry together with its code, because a
#               config entry with no code behind it stops the engine at start-up.
#   origin      spec-5 (section 5 bullet) | spec-8 (needed by a gate in section 8) | design (added by this design)
version: 0.1.0

defaults:
  sample_rows: 20              # row numbers kept per finding. 0 turns samples off.
  role_min_band: high          # in Inspect, role-based checks use confirmed roles or suggestions in this band
  pass_share_decimals: 6

checks:
  # ---------------------------------------------------------------- structure
  - id: STR-001
    name: Blank headers
    dimension: structure
    family: structure
    unit: column
    measures: Columns whose header cell is empty after trimming.
    pass_share: "1 - count / columns"
    severity: warning
    applies_to: file
    roles: {}
    params: {}
    slice: 2a
    origin: spec-5

  - id: STR-002
    name: Duplicate headers
    dimension: structure
    family: structure
    unit: column
    measures: Columns whose header repeats an earlier header. Compared after trimming and lower-casing. The first one is not counted.
    pass_share: "1 - count / columns"
    severity: warning
    applies_to: file
    roles: {}
    params: {}
    slice: 2a
    origin: spec-5

  - id: STR-003
    name: Empty columns
    dimension: structure
    family: structure
    unit: column
    measures: Columns where every data cell is empty or a null marker.
    pass_share: "1 - count / columns"
    severity: info
    applies_to: file
    roles: {}
    params: {}
    slice: 2a
    origin: spec-5

  - id: STR-004
    name: Total rows at the foot
    dimension: structure
    family: structure
    unit: row
    measures: Rows among the last non-blank rows that look like totals. A total keyword in a cell, or a sparse row whose amount cell equals the sum of the column above it.
    pass_share: "1 - count / data_rows"
    severity: warning
    applies_to: file
    roles: {}
    params:
      foot_scan_rows: 5
      total_keywords: [total, totals, grand total, sub total, subtotal, sum, count]
      sparse_fill_max: 0.5       # share of the usual number of filled cells
      sum_tolerance: 0.5         # absolute, in the column's units
    slice: 2a
    origin: spec-5

  - id: STR-005
    name: Merged or multi-row header
    dimension: structure
    family: structure
    unit: file
    measures: Rows above the header row (titles, merged bands), a second label row under it, or merged cells anywhere in the sheet. Count is the number of such rows plus merged ranges.
    pass_share: "1 if count == 0 else 0"
    severity: warning
    applies_to: file
    roles: {}
    params:
      header_scan_rows: 30
      header_fill_min: 0.7       # share of the grid width that must be filled
      label_share_min: 0.8       # share of header cells that must look like labels
    slice: 2a
    origin: spec-5

  - id: STR-006
    name: Multiple sheets
    dimension: structure
    family: structure
    unit: file
    measures: Worksheets in the workbook other than the one chosen. Count is the number of other worksheets.
    pass_share: "1 if count == 0 else 0"
    severity: info
    applies_to: file
    roles: {}
    params: {}
    slice: 2a
    origin: spec-5

  - id: STR-007
    name: Rows with the wrong number of fields
    dimension: structure
    family: structure
    unit: row
    measures: CSV records with more or fewer fields than the header row. XLSX files always pass.
    pass_share: "1 - count / data_rows"
    severity: warning
    applies_to: file
    roles: {}
    params: {}
    slice: 2a
    origin: design

  - id: STR-008
    name: Header row looks like data
    dimension: structure
    family: structure
    unit: file
    measures: No row in the scan window looks like a header, or header cells fail the label safety test. Count is the number of header cells replaced by a position name.
    pass_share: "1 if count == 0 else 0"
    severity: warning
    applies_to: file
    roles: {}
    params: {}
    slice: 2a
    origin: design

  # ------------------------------------------------------------- completeness
  - id: CMP-001
    name: Missing values
    dimension: completeness
    family: nulls
    unit: cell
    measures: Cells that are empty, blank after trimming, or a null marker. One finding per column.
    pass_share: "1 - count / data_rows"
    severity: gate_candidate     # core fields 95% filled, DPD and outstanding 98% filled (section 8)
    applies_to: all_columns
    roles: {}
    params: {}
    slice: 2a
    origin: spec-5

  - id: CMP-002
    name: Null markers
    dimension: completeness
    family: nulls
    unit: cell
    measures: Cells that hold a null marker such as NA, -, NULL. A subset of CMP-001. Standardising unifies them.
    pass_share: "1 - count / data_rows"
    severity: warning
    applies_to: all_columns
    roles: {}
    params: {}                   # the marker list is shared with standardise: config/parsing/parsing.yaml
    slice: 2a
    origin: spec-5

  - id: CMP-003
    name: Outcome filled
    dimension: completeness
    family: outcome
    unit: cell
    measures: Missing cells in the column named as the outcome. Not run when no outcome is named.
    pass_share: "1 - count / data_rows"
    severity: gate_candidate     # 99% filled (section 8)
    applies_to: roles
    roles: {all_of: [outcome]}
    params: {}
    slice: 2a
    origin: spec-8

  # --------------------------------------------------------------- uniqueness
  - id: UNQ-001
    name: Exact duplicate rows
    dimension: uniqueness
    family: duplicates
    unit: row
    measures: Rows equal to an earlier row in every column, compared after trimming. The first one is not counted.
    pass_share: "1 - count / data_rows"
    severity: warning
    applies_to: file
    roles: {}
    params: {}
    slice: 2a
    origin: spec-5

  - id: UNQ-002
    name: Duplicate loan keys
    dimension: uniqueness
    family: duplicates
    unit: row
    measures: Rows whose loan id repeats an earlier row's loan id, compared after trimming and upper-casing. Rows with a missing loan id are left to CMP-001.
    pass_share: "1 - count / rows_with_loan_id"
    severity: gate_candidate     # 0.5% or fewer duplicates (section 8)
    applies_to: roles
    roles: {all_of: [loan_id]}
    params: {}
    slice: 2a
    origin: spec-5

  - id: UNQ-003
    name: Mobile shared across borrowers
    dimension: uniqueness
    family: duplicates
    unit: row
    measures: Rows whose normalised mobile number appears under more than one customer id.
    pass_share: "1 - count / rows_with_mobile"
    severity: gate_candidate     # 2% or less (section 8, collections)
    applies_to: roles
    roles: {all_of: [mobile, customer_id]}
    params: {}
    slice: 3a                    # needs the mobile normaliser that also feeds tokens
    origin: spec-8

  # ----------------------------------------------------------------- validity
  - id: VAL-001
    name: Type conformance
    dimension: validity
    family: types
    unit: cell
    measures: Non-missing cells that do not fit the column's type. The type is the confirmed role's expected type, else the inferred type.
    pass_share: "1 - count / non_missing_cells"
    severity: warning
    applies_to: all_columns
    roles: {}
    params: {}
    slice: 2a
    origin: spec-5

  - id: VAL-002
    name: Date parsing
    dimension: validity
    family: parsing
    unit: cell
    measures: Non-missing cells in a date column that match none of the configured date formats, or name a day that does not exist.
    pass_share: "1 - count / non_missing_cells"
    severity: warning
    applies_to: types
    types: [date]
    roles: {any_of: [sanction_date, disbursal_date, maturity_date, date_of_birth, reporting_date, last_payment_date, write_off_date, closure_date]}
    params: {}
    slice: 2a
    origin: spec-5

  - id: VAL-003
    name: Number parsing
    dimension: validity
    family: parsing
    unit: cell
    measures: Non-missing cells in a number or amount column that do not parse as a number.
    pass_share: "1 - count / non_missing_cells"
    severity: warning
    applies_to: types
    types: [integer, decimal, amount]
    roles: {any_of: [sanctioned_amount, disbursed_amount, outstanding_principal, total_outstanding, emi_amount, income, interest_rate, tenure, dpd, bureau_score]}
    params: {}
    slice: 2a
    origin: spec-5

  - id: VAL-004
    name: Mixed date formats
    dimension: validity
    family: parsing
    unit: cell
    measures: Parsed date cells written in a format other than the column's most common format.
    pass_share: "1 - count / parsed_date_cells"
    severity: info
    applies_to: types
    types: [date]
    roles: {}
    params: {}
    slice: 2a
    origin: spec-5              # section 7 plants mixed date styles

  - id: VAL-005
    name: Ambiguous dates
    dimension: validity
    family: parsing
    unit: cell
    measures: Parsed date cells with a two-digit year, or in a numeric day and month format inside a column that also holds cells readable only as month first.
    pass_share: "1 - count / parsed_date_cells"
    severity: info
    applies_to: types
    types: [date]
    roles: {}
    params: {}
    slice: 2a
    origin: design

  - id: VAL-010
    name: Interest rate in range
    dimension: validity
    family: domain
    unit: cell
    measures: Parsed interest rate cells below min or above max.
    pass_share: "1 - count / parsed_cells"
    severity: warning
    applies_to: roles
    roles: {all_of: [interest_rate]}
    params:
      min: 0                     # percent a year, inclusive (section 5)
      max: 60                    # percent a year, inclusive (section 5)
    slice: 2a
    origin: spec-5

  - id: VAL-011
    name: Tenure above zero
    dimension: validity
    family: domain
    unit: cell
    measures: Parsed tenure cells that are zero or negative.
    pass_share: "1 - count / parsed_cells"
    severity: warning
    applies_to: roles
    roles: {all_of: [tenure]}
    params:
      min_exclusive: 0           # section 5
    slice: 2a
    origin: spec-5

  - id: VAL-012
    name: DPD not negative
    dimension: validity
    family: domain
    unit: cell
    measures: Parsed DPD cells below zero.
    pass_share: "1 - count / parsed_cells"
    severity: gate_candidate     # collections gate (section 8)
    applies_to: roles
    roles: {all_of: [dpd]}
    params:
      min: 0                     # section 5
    slice: 2a
    origin: spec-5

  - id: VAL-013
    name: Outstanding amount not negative
    dimension: validity
    family: domain
    unit: cell
    measures: Parsed outstanding amount cells below zero. One finding per mapped role.
    pass_share: "1 - count / parsed_cells"
    severity: gate_candidate     # collections gate (section 8)
    applies_to: roles
    roles: {any_of: [outstanding_principal, total_outstanding]}
    params:
      min: 0
    slice: 2a
    origin: spec-8

  - id: VAL-020
    name: PAN format
    dimension: validity
    family: id_format
    unit: cell
    measures: Non-missing cells in a PAN column that fail the PAN pattern.
    pass_share: "1 - count / non_missing_cells"
    severity: warning
    applies_to: roles
    roles: {all_of: [pan]}
    params: {}
    slice: 3a
    origin: spec-5

  - id: VAL-021
    name: Aadhaar format
    dimension: validity
    family: id_format
    unit: cell
    measures: Non-missing cells in an Aadhaar column that fail length, first digit or checksum.
    pass_share: "1 - count / non_missing_cells"
    severity: warning
    applies_to: roles
    roles: {all_of: [aadhaar]}
    params: {}
    slice: 3a
    origin: spec-5

  - id: VAL-022
    name: Mobile format
    dimension: validity
    family: id_format
    unit: cell
    measures: Non-missing cells in a mobile column that are not a valid Indian mobile number.
    pass_share: "1 - count / non_missing_cells"
    severity: gate_candidate     # 90% valid (section 8, collections)
    applies_to: roles
    roles: {all_of: [mobile]}
    params: {}
    slice: 3a
    origin: spec-5

  - id: VAL-023
    name: Email format
    dimension: validity
    family: id_format
    unit: cell
    measures: Non-missing cells in an email column that fail the email pattern.
    pass_share: "1 - count / non_missing_cells"
    severity: warning
    applies_to: roles
    roles: {all_of: [email]}
    params: {}
    slice: 3a
    origin: spec-5

  - id: VAL-024
    name: IFSC format
    dimension: validity
    family: id_format
    unit: cell
    measures: Non-missing cells in an IFSC column that fail the IFSC pattern or the bank code list.
    pass_share: "1 - count / non_missing_cells"
    severity: warning
    applies_to: roles
    roles: {all_of: [ifsc]}
    params: {}
    slice: 3a
    origin: spec-5

  - id: VAL-025
    name: Bank account number format
    dimension: validity
    family: id_format
    unit: cell
    measures: Non-missing cells in a bank account column that are not 9 to 18 digits.
    pass_share: "1 - count / non_missing_cells"
    severity: warning
    applies_to: roles
    roles: {all_of: [bank_account_number]}
    params: {}
    slice: 3a
    origin: spec-5

  - id: VAL-026
    name: PIN code format
    dimension: validity
    family: id_format
    unit: cell
    measures: Non-missing cells in a PIN code column that are not six digits with a first digit of 1 to 9.
    pass_share: "1 - count / non_missing_cells"
    severity: warning
    applies_to: roles
    roles: {all_of: [pin_code]}
    params: {}
    slice: 3a
    origin: spec-5

  - id: VAL-030
    name: Outcome has both classes
    dimension: validity
    family: outcome
    unit: column
    measures: The outcome column does not hold exactly the required number of distinct values. Compared after trimming and lower-casing. Count is 0 or 1.
    pass_share: "1 if distinct_classes == classes_required else 0"
    severity: gate_candidate     # both classes present (section 8)
    applies_to: roles
    roles: {all_of: [outcome]}
    params:
      classes_required: 2
    slice: 2a
    origin: spec-8

  # -------------------------------------------------------------- consistency
  - id: CON-001
    name: Sanction date not after disbursal date
    dimension: consistency
    family: date_order
    unit: row
    measures: Rows where both dates parse and the sanction date is after the disbursal date.
    pass_share: "1 - count / rows_with_both"
    severity: warning
    applies_to: roles
    roles: {all_of: [sanction_date, disbursal_date]}
    params:
      allow_equal: true          # starting value. Same-day sanction and disbursal passes.
    slice: 2a
    origin: spec-5

  - id: CON-002
    name: Disbursal date before maturity date
    dimension: consistency
    family: date_order
    unit: row
    measures: Rows where both dates parse and the disbursal date is not before the maturity date.
    pass_share: "1 - count / rows_with_both"
    severity: warning
    applies_to: roles
    roles: {all_of: [disbursal_date, maturity_date]}
    params:
      allow_equal: false         # starting value
    slice: 2a
    origin: spec-5

  - id: CON-003
    name: Disbursed amount not above sanctioned amount
    dimension: consistency
    family: amount_order
    unit: row
    measures: Rows where both amounts parse and the disbursed amount is above the sanctioned amount by more than the tolerance.
    pass_share: "1 - count / rows_with_both"
    severity: warning
    applies_to: roles
    roles: {all_of: [disbursed_amount, sanctioned_amount]}
    params:
      tolerance: 0               # in the column's units
    slice: 2a
    origin: spec-5

  # ------------------------------------------------------------- Excel damage
  - id: EXD-001
    name: IDs in scientific notation
    dimension: validity
    family: excel_damage
    unit: cell
    measures: Cells in an id or code column written like 4.12346E+11. In XLSX, also id cells stored as a number with 12 or more digits, which Excel's General format shows that way. Nothing is repaired.
    pass_share: "1 - count / non_missing_cells"
    severity: warning
    applies_to: types
    types: [id, code, text, mixed]
    roles: {any_of: [loan_id, customer_id, aadhaar, mobile, bank_account_number, pan, pin_code, ifsc]}
    params:
      xlsx_numeric_min_digits: 12
    slice: 2a
    origin: spec-5

  - id: EXD-002
    name: Lost leading zeros
    dimension: validity
    family: excel_damage
    unit: cell
    measures: All-digit cells shorter than the column's usual length by 1 to max_missing_digits, in an id or code column where at least modal_share_min of cells share one length. In XLSX, also id cells stored as a number and shorter than that length.
    pass_share: "1 - count / non_missing_cells"
    severity: warning
    applies_to: types
    types: [id, code]
    roles: {any_of: [loan_id, customer_id, aadhaar, mobile, bank_account_number, pin_code, branch]}
    params:
      modal_share_min: 0.90      # starting value
      max_missing_digits: 3      # starting value
    slice: 2a
    origin: spec-5

  - id: EXD-003
    name: 15-digit truncation
    dimension: validity
    family: excel_damage
    unit: cell
    measures: All-digit cells of 16 or more digits whose digits after the 15th are all zero. Excel keeps 15 significant digits. For 16-digit values the check counts only when the share is above chance.
    pass_share: "1 - count / cells_with_16_or_more_digits"
    severity: warning
    applies_to: types
    types: [id, code, integer]
    roles: {any_of: [bank_account_number, loan_id, customer_id]}
    params:
      significant_digits: 15
      length_16_min_share: 0.30  # starting value. One in ten 16-digit numbers ends in 0 by chance.
    slice: 2a
    origin: spec-5

  - id: EXD-004
    name: Lakh commas stored as text
    dimension: validity
    family: excel_damage
    unit: cell
    measures: Cells in an amount column written with grouping commas, Indian (1,00,000) or Western (100,000). They are text, not numbers. Standardising parses them.
    pass_share: "1 - count / non_missing_cells"
    severity: info
    applies_to: types
    types: [amount, integer, decimal]
    roles: {any_of: [sanctioned_amount, disbursed_amount, outstanding_principal, total_outstanding, emi_amount, income]}
    params: {}
    slice: 2a
    origin: spec-5

  # ----------------------------------------------------------------- outliers
  - id: OUT-001
    name: Amount outliers
    dimension: outliers
    family: outliers
    unit: cell
    measures: Positive amount cells whose natural log is more than k robust deviations from the column median. Robust deviation is mad_scale x median absolute deviation. For review only.
    pass_share: "1 - count / positive_parsed_cells"
    severity: info               # light weight in the score (section 5)
    applies_to: roles
    roles: {any_of: [sanctioned_amount, disbursed_amount, outstanding_principal, total_outstanding, emi_amount, income]}
    params:
      k: 3.5                     # starting value
      mad_scale: 1.4826
      min_positive_values: 30    # below this the check is not evaluable
    slice: 2a
    origin: spec-5

  # --------------------------------------------------------------- timeliness
  - id: TIM-001
    name: Latest date against the as-of date
    dimension: timeliness
    family: freshness
    unit: column
    measures: The latest parsed date across the freshness roles is more than max_lag_days before the as-of date. Count is 0 or 1.
    pass_share: "1 if 0 <= as_of - latest_date <= max_lag_days else 0"
    severity: warning
    applies_to: roles
    roles: {any_of: [reporting_date, last_payment_date, disbursal_date, sanction_date]}
    params:
      max_lag_days: 45           # starting value, needs the maintainer's yes
    slice: 2a
    origin: spec-5

  - id: TIM-002
    name: Dates after the as-of date
    dimension: timeliness
    family: freshness
    unit: cell
    measures: Parsed date cells later than the as-of date, in roles that cannot be in the future.
    pass_share: "1 - count / parsed_date_cells"
    severity: warning
    applies_to: roles
    roles: {any_of: [reporting_date, last_payment_date, disbursal_date, sanction_date, date_of_birth, write_off_date, closure_date]}
    params: {}
    slice: 2a
    origin: design

  - id: TIM-003
    name: Gaps in monthly coverage
    dimension: timeliness
    family: coverage
    unit: column
    measures: Calendar months with no row, between the first and the last month of the coverage date. Count is the number of empty months. Denominator is the number of months in the span.
    pass_share: "1 - count / months_in_span"
    severity: warning
    applies_to: roles
    roles: {any_of: [disbursal_date]}
    params: {}
    slice: 2a
    origin: spec-5
```

### 4.6 Notes on the harder checks

- **EXD-001, scenario 3.** Two forms count. Text that looks like `4.12346E+11` in an ID or code column (digits are lost). And, in XLSX, an ID cell stored as a number with 12 or more digits (digits intact, shown by Excel in scientific notation). The finding's `detail` splits the count: `text_scientific` and `numeric_stored`. Nothing is repaired in either case. Which form the scenario 3 fixture uses is question T1.
- **EXD-002.** Lost zeros cannot be proven from one cell. The check needs a column where nearly all cells share one length. It then counts the short all-digit cells. In XLSX it also counts ID cells stored as numbers that are shorter than that length.
- **EXD-003.** A 16-digit number ends in 0 by chance one time in ten. So 16-digit cells count only when their share in the column is above `length_16_min_share`. Cells of 17 or more digits with a zero tail always count.
- **EXD-004.** In CSV every cell is text, so this counts amount cells written with grouping commas. In XLSX it counts text cells that look like grouped numbers. It is information: the number parser reads them and standardise fixes them.
- **VAL-001** overlaps VAL-002 and VAL-003 on date and number columns. That is intended: VAL-001 is the general view for every column. Slice 4a must not weight both for the same column. Flagged for the 4a design.
- **UNQ-001** compares whole rows as text after trimming. Measured: 0.07 s for 500,000 rows of 42 columns.
- **Role-based checks in Inspect** use confirmed roles, else suggestions in the high band (section 6.4). Each finding says which: `role_basis: "confirmed"` or `"suggested"`.

## 5. `findings.json`

### 5.1 Schema

Two findings are shown: one that ran and one that could not. Summary numbers are made up to show the shape.

```json
{
  "schema_version": "1.0",
  "run_id": "r_0001",
  "stage": "inspect",
  "config": {
    "checks": {"version": "0.1.0", "sha256": "<64 hex>"},
    "parsing": {"version": "0.1.0", "sha256": "<64 hex>"},
    "dictionary": {"version": "0.1.0", "sha256": "<64 hex>"}
  },
  "rows": {
    "data_rows": 100000,
    "data_start_row": 2,
    "row_number": "source_row"
  },
  "summary": {
    "checks_in_config": 34,
    "ran": 31,
    "not_run": 3,
    "not_evaluable": 0,
    "findings": 142,
    "findings_with_failures": 27
  },
  "findings": [
    {
      "check_id": "VAL-012",
      "name": "DPD not negative",
      "dimension": "validity",
      "family": "domain",
      "severity": "gate_candidate",
      "unit": "cell",
      "status": "ran",
      "reason": null,
      "column": "dpd",
      "columns": ["dpd"],
      "role": "dpd",
      "role_basis": "suggested",
      "count": 10104,
      "denominator": 100000,
      "pass_share": 0.89896,
      "sample_rows": [7, 39, 41, 72, 74],
      "sample_rows_truncated": true,
      "detail": {}
    },
    {
      "check_id": "CON-001",
      "name": "Sanction date not after disbursal date",
      "dimension": "consistency",
      "family": "date_order",
      "severity": "warning",
      "unit": "row",
      "status": "not_run",
      "reason": "role_not_mapped",
      "column": null,
      "columns": [],
      "role": null,
      "role_basis": null,
      "count": null,
      "denominator": null,
      "pass_share": null,
      "sample_rows": null,
      "sample_rows_truncated": false,
      "detail": {"missing_roles": ["sanction_date"]}
    }
  ]
}
```

Rules:
- One finding per check and target. A target is a column, a column pair (`columns` has both, `column` is the first), or the file (`column: null`).
- Every check in config appears at least once, even when it did not run.
- Order: by the check's order in config, then by column position. Fixed, so two runs give the same bytes.
- `detail` holds only numbers and fixed strings. Examples: `{"text_scientific": 0, "numeric_stored": 1800}` for EXD-001, `{"distinct_classes": 2}` for VAL-030, `{"preamble_rows": 2, "merged_ranges_header": 2, "merged_ranges_data": 0}` for STR-005. It never holds a cell value. The schema forbids string values in `detail` that are not in a fixed list.
- `quality_flags` in `columns.json` is the list of check ids with `count > 0` for that column.

### 5.2 Are row numbers safe to expose?

My answer: yes, with limits. The reasoning:

- A row number is a position. It is not a cell value, and it is not derived from one.
- Without the file it means nothing. With the file, the holder already has every value. The number only saves them a search, which is the point of a finding.
- What a row number does say is a **property** of that row: "row 4,211 has an amount outlier", "row 17 has a PAN that fails the format". That is one bit about a record, not its value. For a person who also holds the masked export (which keeps row order, acceptance criterion 10), it is one bit about a masked record.
- The realistic risk is a careless reader treating "row N" as an instruction. Three numbers could claim that name: file line, record number, and frame index. So there is exactly one, `source_row`, defined at the top of this document, named in `findings.json`, and equal to what Excel shows.

Limits I propose:
- At most `sample_rows` (20) per finding, the lowest row numbers, with `sample_rows_truncated` saying if there are more.
- Row numbers go to `findings.json` and the screen only. Never to a log line, an error message or lineage.
- No row pairs. A duplicate finding lists rows, not which row matches which.
- One config switch (`sample_rows: 0`) turns them off everywhere, for a user who objects.
- CI needs the full failing row set to compare with the manifest. It gets it in memory from `run_checks` in the test process, never from a file.

## 6. Column roles

### 6.1 What the dictionary holds

- 42 roles, 473 synonyms. The spec says about 30. The extra ones are the four protected attributes, the four leakage suspects, reporting date, last payment date and total outstanding, which the checks and gates need.
- Per role: `expected_type`, `core_credit_model`, `protected`, `leakage_suspect`, `multiple` (may more than one column hold this role), optional `pii_class`.
- `pii_class` is the seam with slice 3a. Its draft proposes that a role may carry a `pii_class`, that both its own header hints and this dictionary count, and that a test fails if they disagree. The ids here are 3a's class ids (`pan`, `aadhaar`, `mobile`, `email`, `ifsc`, `bank_account`, `name`, `address`, `free_text`, `quasi_dob`, `quasi_pin_code`, `quasi_gender`).
- **The spec does not list the core fields for the credit model gate.** I marked six as a starting value: loan id, product, disbursal date, sanctioned amount, interest rate, tenure. This is question B2.
- Protected attributes follow the spec exactly: gender, religion, caste, marital status.
- Leakage suspects by nature follow the brief exactly: write-off date, collection status, closure date, settlement flag. Whether DPD and asset classification should also count when the outcome is "defaulted" is question B4.
- YAML trap found while testing: a bare `no` or `on` is a boolean in YAML. Both are quoted in the file, and the loader must reject any non-string key.

### 6.2 Matching algorithm

Input is the header text only, plus the column's inferred type. No cell is read.

1. **Normalise the header.** Unicode NFKC. Trim. Drop apostrophes (`Father's` to `Fathers`). Join single letters around a slash (`A/c` to `Ac`, `O/S` to `OS`). Split camel case (`DisbDate` to `Disb_Date`). Every run of other characters becomes `_`. Lower-case.
2. **Exact synonym.** The normalised header equals a synonym: score 0.90.
3. **Tokens.** Split on `_` and between letters and digits. Map each token through `token_aliases` (`amt` to `amount`, `dt` to `date`, `disb` to `disbursal`). Drop `stop_tokens`. Pull out `unit_tokens` (`rs`, `lakhs`, `pct`, `mths`) and report them as `unit_hint`.
   - Same token set as a synonym, any order: 0.80. (`Amt Disbursed`, `Date of Sanction`.)
   - A synonym's tokens are the last tokens of the header, in order: 0.70. (`branch_manager_name` ends in `manager_name`, a person name, and beats `branch_name`.)
   - A synonym's tokens are all in the header: 0.55 plus 0.15 × (synonym tokens / header tokens), if that ratio is at least 0.5.
4. **Type agreement.** Inferred type agrees with the role's expected type (table in `parsing.yaml`): plus 0.08. Disagrees: minus 0.25. Column empty or mixed: no change.
5. **Assign.** Each column takes its best role. For a role with `multiple: false`, the best-scoring column keeps it and the others fall to their next candidate, with the lost role listed under `alternatives`. Ties go to the earlier column.
6. **No role for an unmatched column**, but if a header token is in `leakage_keywords` the column still gets `leakage_suspect` with `basis: "header_keyword"`.

### 6.3 How confidence is reported

- `score`: the number above, capped to the range 0 to 1.
- `band`: `high` (0.85 and up), `medium` (0.65 to 0.85), `low` (0.50 to 0.65). Below 0.50 there is no suggestion.
- `evidence`: which rules fired, for example `["token_set_equal", "type_agrees"]`.
- `alternatives`: up to three other roles with scores.
- All scores and band edges are config. The scores are ranks, not probabilities, and the screen should show the band word, not the number.
- Known weak spot: one-word synonyms such as `name`, `rate` and `score` make any header that ends in that word a medium suggestion (`bank_name` would be offered "person name"). Medium suggestions are shown for a person to confirm or reject. They are never used by checks.

Prototype result: with the YAML below, the matcher gave the expected role for 110 of 110 header variants (for example `Loan A/c No.`, `Sanction Amt (Rs)`, `Prin OS`, `ROI %`, `No of EMIs`, `Adhaar Number`, `Father's Name`, and four headers that should match nothing). I wrote those variants myself, so this shows the mechanism works, not a field accuracy. Slice 1's manifest gives a fair test (section 10).

### 6.4 Suggest, then confirm

- Inspect writes the suggestion into `profile.json` and into the draft `columns.json` as `role_suggestion`. `role` stays null until a person confirms.
- Confirmation arrives as run input: the reviewed `columns.json`, from the review screen (slice 3b) or `--columns reviewed_columns.json` on the CLI. One file carries roles for 2a and masking choices for 3a, which is what 3a's draft asks of the CLI.
- **Inspect runs before anyone has confirmed.** Role-based checks then use suggestions in the `high` band only, and say so in each finding (`role_basis: "suggested"`). A role in a lower band counts as not mapped. Apply runs the checks again with confirmed roles.
- `outcome`, `protected` and `leakage_suspect` are copied from the role to the column's metadata. Each is a suggestion a person can change.

### 6.5 `config/dictionary/loan_tape.yaml`

```yaml
# config/dictionary/loan_tape.yaml
# Column role dictionary for Indian lender loan tapes and MIS extracts.
# The engine suggests a role. A person confirms it.
# Synonyms are written in normalised form: lower case, words joined by "_".
version: 0.1.0

matching:
  scores:
    exact_synonym: 0.90        # normalised header equals a synonym
    token_set_equal: 0.80      # same tokens after alias expansion, any order
    token_suffix: 0.70         # a synonym's tokens are the last tokens of the header, in order
    token_subset_base: 0.55    # every token of a synonym is in the header
    token_subset_coverage_weight: 0.15   # plus weight x (synonym tokens / header tokens)
    type_agrees: 0.08
    type_disagrees: -0.25
  min_subset_coverage: 0.5
  bands:                       # lower bounds
    high: 0.85
    medium: 0.65
    low: 0.50                  # below this: no suggestion
  min_band_for_checks: high    # role-based checks in Inspect use only these suggestions
  max_alternatives: 3

# Token aliases. Left side is what appears in headers. Right side is the canonical token.
token_aliases:
  amt: amount
  amnt: amount
  dt: date
  dte: date
  "no": number       # quoted: bare no is a YAML boolean
  num: number
  nbr: number
  nmbr: number
  cust: customer
  custmr: customer
  disb: disbursal
  disbursement: disbursal
  disbursed: disbursal
  disbursal: disbursal
  sanc: sanction
  sanctioned: sanction
  os: outstanding
  outstanding: outstanding
  prin: principal
  pri: principal
  princ: principal
  int: interest
  acc: account
  acct: account
  ac: account
  br: branch
  mob: mobile
  addr: address
  cd: code
  mat: maturity
  wo: writeoff
  coll: collection
  collections: collection
  mthly: monthly
  sts: status
  stat: status
  nm: name
  instalment: installment
  inst: installment
  tenor: tenure
  bal: balance
  appl: applicant
  aadhar: aadhaar
  adhaar: aadhaar
  adhar: aadhaar
  emis: emi
  installments: installment

# Dropped before matching. They carry no role meaning.
stop_tokens: [of, the, in, as, "on", a, an, for, per, is, current, curr, cur, latest, primary, main]

# Unit words. Dropped before matching and reported as unit_hint with the suggestion.
unit_tokens:
  rs: rupees
  inr: rupees
  rupees: rupees
  lakh: lakhs
  lakhs: lakhs
  lac: lakhs
  lacs: lakhs
  cr: crores
  crore: crores
  crores: crores
  pct: percent
  percent: percent
  perc: percent
  mths: months
  months: months
  mnths: months
  yrs: years
  years: years
  days: days

# Header words that mark a column as a leakage suspect when no role matched.
# A keyword matches when it equals one token, or a run of whole tokens, of the normalised header.
leakage_keywords: [writeoff, write_off, written_off, settlement, settled, ots, closure, closed, foreclosure, recovery, repossession]

# expected_type values: id, code, category, date, amount, number, integer, boolean, text, free_text
# core_credit_model: the spec does not list the core fields. The six marked true are a
# starting value and need the maintainer's yes (design question B2).
# protected: exactly the four in spec section 8. leakage_suspect: exactly the four in the brief.
# pii_class: optional header hint for PII detection. Ids are the class ids of slice 3a's recognisers.yaml.
# Types that agree with each expected_type are listed in config/parsing/parsing.yaml (type_compatibility).
roles:
  - id: loan_id
    label: Loan id
    expected_type: id
    core_credit_model: true
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [lan, lan_no, loan_id, loan_no, loan_number, loan_account_no, loan_account_number, loan_acc_no, loan_ac_no, loan_ref, loan_ref_no, agreement_no, agreement_id, agreement_number, agmt_no, contract_no, contract_id, prospect_no, loan_key]

  - id: customer_id
    label: Customer id
    expected_type: id
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [cust_id, customer_id, cust_no, customer_no, customer_number, cif, cif_no, cif_id, ucic, ucic_id, ucic_no, client_id, borrower_id, customer_code, cust_code, party_id]

  - id: product
    label: Product
    expected_type: category
    core_credit_model: true
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [product, product_code, product_name, product_type, prod, prod_code, prod_name, scheme, scheme_code, scheme_name, loan_type, loan_product, facility_type, product_category]

  - id: sanction_date
    label: Sanction date
    expected_type: date
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [sanc_dt, sanc_date, sanction_dt, sanction_date, sanctioned_date, date_of_sanction, approval_date, approval_dt, appr_dt, approved_date]

  - id: disbursal_date
    label: Disbursal date
    expected_type: date
    core_credit_model: true
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [disb_dt, disb_date, disbursal_dt, disbursal_date, disbursement_date, disbursement_dt, disbursed_date, date_of_disbursement, first_disb_dt, first_disb_date, first_disbursement_date, loan_start_date, loan_date, booking_date, booking_dt]

  - id: maturity_date
    label: Maturity date
    expected_type: date
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [maturity_dt, maturity_date, mat_dt, mat_date, loan_maturity_date, loan_end_date, end_date, last_emi_date, last_installment_date, expiry_date]

  - id: sanctioned_amount
    label: Sanctioned amount
    expected_type: amount
    core_credit_model: true
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [sanc_amt, sanc_amount, sanction_amt, sanction_amount, sanctioned_amt, sanctioned_amount, sanction_limit, sanctioned_limit, loan_amt, loan_amount, approved_amt, approved_amount, limit_amt, limit_amount]

  - id: disbursed_amount
    label: Disbursed amount
    expected_type: amount
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [disb_amt, disb_amount, disbursed_amt, disbursed_amount, disbursal_amt, disbursal_amount, disbursement_amt, disbursement_amount, amt_disbursed, amount_disbursed, net_disb_amt, net_disbursed_amount, total_disbursed]

  - id: outstanding_principal
    label: Outstanding principal
    expected_type: amount
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [pos, pos_amt, pos_amount, principal_outstanding, principal_os, prin_os, pri_os, os_principal, os_prin, outstanding_principal, principal_balance, principal_bal, balance_principal, future_principal]

  - id: total_outstanding
    label: Total outstanding
    expected_type: amount
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [tos, total_os, total_outstanding, os_amt, os_amount, outstanding_amt, outstanding_amount, outstanding, balance_outstanding, total_dues, total_due, amount_outstanding, closing_balance]

  - id: interest_rate
    label: Interest rate
    expected_type: number
    core_credit_model: true
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [roi, rate, int_rate, interest_rate, rate_of_interest, annual_rate, apr, irr, eff_roi, effective_rate, lending_rate, roi_pa]

  - id: tenure
    label: Tenure in months
    expected_type: integer
    core_credit_model: true
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [tenure, tenor, tenure_months, tenure_mths, tenure_in_months, loan_tenure, loan_tenor, term, loan_term, no_of_installments, number_of_installments, total_installments, no_of_emis, number_of_emis, total_emis]

  - id: emi_amount
    label: EMI amount
    expected_type: amount
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [emi, emi_amt, emi_amount, emi_value, installment_amt, installment_amount, monthly_installment, monthly_emi]

  - id: dpd
    label: Days past due
    expected_type: integer
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [dpd, dpd_days, days_past_due, current_dpd, dpd_as_on, days_overdue, overdue_days, od_days, no_of_days_past_due]

  - id: asset_classification
    label: Asset classification
    expected_type: category
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [asset_class, asset_classification, asset_cls, asset_category, asset_status, npa_status, npa_flag, npa_stage, sma_status, irac, irac_status, irac_classification, classification]

  - id: branch
    label: Branch
    expected_type: category
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    synonyms: [branch, branch_code, branch_cd, branch_id, branch_name, br_code, br_name, sol, sol_id, home_branch, sourcing_branch]

  - id: state
    label: State
    expected_type: category
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [state, state_name, state_code, state_cd, customer_state, branch_state, st]

  - id: pin_code
    label: PIN code
    expected_type: code
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    pii_class: quasi_pin_code
    synonyms: [pin, pincode, pin_code, pin_cd, pin_no, postal_code, post_code, postcode, zip, zipcode, zip_code]

  - id: bureau_score
    label: Bureau score
    expected_type: integer
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [bureau_score, bureau_scr, cibil, cibil_score, cibil_scr, credit_score, cic_score, crif_score, experian_score, equifax_score, score]

  - id: income
    label: Income
    expected_type: amount
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    synonyms: [income, monthly_income, mthly_income, annual_income, net_income, gross_income, net_monthly_income, nmi, gmi, salary, net_salary, gross_salary, declared_income, assessed_income]

  - id: occupation
    label: Occupation
    expected_type: category
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [occupation, occ, occupation_type, occupation_code, employment_type, emp_type, profession, nature_of_employment, customer_profile]

  - id: gender
    label: Gender
    expected_type: category
    core_credit_model: false
    protected: true
    leakage_suspect: false
    multiple: false
    pii_class: quasi_gender
    synonyms: [gender, gender_code, gender_cd, sex]

  - id: marital_status
    label: Marital status
    expected_type: category
    core_credit_model: false
    protected: true
    leakage_suspect: false
    multiple: false
    synonyms: [marital_status, marital_sts, marital, maritalstatus, married]

  - id: religion
    label: Religion
    expected_type: category
    core_credit_model: false
    protected: true
    leakage_suspect: false
    multiple: false
    synonyms: [religion, religion_code, religion_cd]

  - id: caste
    label: Caste or social category
    expected_type: category
    core_credit_model: false
    protected: true
    leakage_suspect: false
    multiple: false
    synonyms: [caste, caste_category, caste_code, social_category, community, sc_st, sc_st_flag, sub_caste]

  - id: date_of_birth
    label: Date of birth
    expected_type: date
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    pii_class: quasi_dob
    synonyms: [dob, d_o_b, date_of_birth, dateofbirth, birth_date, birth_dt, cust_dob, customer_dob, applicant_dob]

  - id: mobile
    label: Mobile number
    expected_type: id
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    pii_class: mobile
    synonyms: [mobile, mobile_no, mobile_number, mob, mob_no, phone, phone_no, phone_number, contact_no, contact_number, cell, cell_no, alt_mobile, alternate_mobile, mobile1, mobile2, mobile_1, mobile_2, whatsapp_no, tel_no, telephone]

  - id: email
    label: Email
    expected_type: text
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    pii_class: email
    synonyms: [email, email_id, emailid, e_mail, mail_id, email_address, email_addr]

  - id: pan
    label: PAN
    expected_type: id
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    pii_class: pan
    synonyms: [pan, pan_no, pan_number, pan_card, pan_card_no, permanent_account_number]

  - id: aadhaar
    label: Aadhaar
    expected_type: id
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    pii_class: aadhaar
    synonyms: [aadhaar, aadhaar_no, aadhaar_number, aadhaar_card_no, uid, uid_no, uidai, uidai_no]

  - id: bank_account_number
    label: Bank account number
    expected_type: id
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    pii_class: bank_account
    synonyms: [account_no, account_number, acc_no, acct_no, ac_no, a_c_no, bank_account, bank_account_no, bank_account_number, bank_acc_no, sb_account_no, repayment_account_no, nach_account_no, beneficiary_account_no]

  - id: ifsc
    label: IFSC
    expected_type: code
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    pii_class: ifsc
    synonyms: [ifsc, ifsc_code, ifsc_cd, ifs_code, bank_ifsc, branch_ifsc]

  - id: name
    label: Person name
    expected_type: text
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    pii_class: name
    synonyms: [name, full_name, customer_name, cust_name, borrower_name, applicant_name, co_applicant_name, co_borrower_name, guarantor_name, father_name, fathers_name, mother_name, spouse_name, nominee_name, first_name, middle_name, last_name, surname, manager_name, rm_name, employee_name, officer_name, agent_name, collector_name]

  - id: address
    label: Address
    expected_type: free_text
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    pii_class: address
    synonyms: [address, addr, address1, address2, address_1, address_2, address_line_1, address_line_2, residence_address, residential_address, permanent_address, current_address, office_address, communication_address, cust_address, customer_address]

  - id: remarks
    label: Remarks or notes
    expected_type: free_text
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: true
    pii_class: free_text
    synonyms: [remarks, remark, comments, comment, notes, note, narration, description, feedback, collector_remarks, collection_remarks, call_notes, call_remarks, visit_remarks, field_remarks, agent_remarks]

  - id: outcome
    label: Outcome
    expected_type: category
    core_credit_model: false          # the outcome has its own gate
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [outcome, target, label, converted_flag, conversion_flag, default_flag, bad_flag, good_bad, gb_flag, churn_flag, churned_flag, topup_flag, top_up_flag, response_flag]

  - id: reporting_date
    label: Reporting or as-on date
    expected_type: date
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [report_dt, report_date, reporting_date, as_on_date, as_of_date, mis_date, snapshot_date, cutoff_date, cut_off_date, data_date, position_date, month_end_date, extract_date]

  - id: last_payment_date
    label: Last payment date
    expected_type: date
    core_credit_model: false
    protected: false
    leakage_suspect: false
    multiple: false
    synonyms: [last_payment_dt, last_payment_date, last_paid_date, last_paid_dt, last_receipt_date, last_collection_date, last_emi_paid_date, lpd]

  - id: write_off_date
    label: Write-off date
    expected_type: date
    core_credit_model: false
    protected: false
    leakage_suspect: true
    multiple: false
    synonyms: [writeoff_dt, writeoff_date, write_off_dt, write_off_date, wo_dt, wo_date, written_off_date, date_of_write_off]

  - id: collection_status
    label: Collection status
    expected_type: category
    core_credit_model: false
    protected: false
    leakage_suspect: true
    multiple: false
    synonyms: [collection_status, coll_status, collections_status, collection_stage, recovery_status, legal_status, delinquency_status]

  - id: closure_date
    label: Closure date
    expected_type: date
    core_credit_model: false
    protected: false
    leakage_suspect: true
    multiple: false
    synonyms: [closure_dt, closure_date, closed_date, closed_dt, close_dt, close_date, loan_closure_date, foreclosure_date, fc_date, date_of_closure]

  - id: settlement_flag
    label: Settlement flag
    expected_type: boolean
    core_credit_model: false
    protected: false
    leakage_suspect: true
    multiple: false
    synonyms: [settlement_flag, settled_flag, settlement, settlement_status, settled, ots, ots_flag, ots_status]
```

## 7. Where Pandera fits

Decision D8 says "our own checks on Polars with Pandera". I installed `pandera[polars]` 0.36.0 (current on PyPI) and tested it on 500,000 synthetic rows.

**What I found:**

| Question | Finding |
|---|---|
| Does it fit the Inspect data? | Poorly. In Inspect every column is text. Pandera validates typed frames. We would have to parse first with our own code, which is most of the work |
| Does it give count, denominator and pass share? | No. It gives a table of failure cases. Denominators and shares would be our code on top |
| Is it value-free? | **No.** With `lazy=True` the `SchemaErrors` message contained my planted sentinel value, and `failure_cases` held 49,905 failing cell values. This collides head-on with "raw values never reach an error message" |
| Speed | Fine. 0.06 s for six column checks. Plain Polars did the same counts in 0.025 s |
| Footprint | 10 more packages: Pandera itself plus `pydantic`, `pydantic-core`, `typeguard`, `typing-inspect`, `typing-inspection`, `typing-extensions`, `annotated-types`, `mypy-extensions`, `packaging`. About 10 MB. All MIT, Apache-2.0, BSD or PSF |
| Import time | 0.39 s |

**Where it could fit, narrowly:** a schema check on the typed output of Apply, that `dataset.parquet` matches `columns.json` (column names, order, dtypes). That is about ten lines of plain Polars (`df.schema == expected`), and it is 3a's and 5a's ground, not 2a's.

**Recommendation: drop it. Do not add Pandera in 2a, and I see no later slice that needs it.**
- Every check in section 4 is a Polars expression that yields two counts. Pandera adds a second way to say the same thing, plus an error object that must be kept away from every log.
- Saying this plainly because D8 was agreed: the "our own checks on Polars" half of D8 stands. The "with Pandera" half buys nothing here and costs a leak surface and 10 packages. The owner decides.

## 8. Dependency proposal

**New runtime package for 2a: one.**

| Package | Pin | Licence | Why | Pulls in |
|---|---|---|---|---|
| `python-calamine` | `==0.9.1` | MIT (OSI approved). Checked on PyPI: `license_expression: MIT` | Reads XLSX with each cell's stored type, merged ranges, sheet names, and a clear password error. Section 1.4 | Nothing. One wheel, 2.0 MB installed. Needs Python 3.11 or later. Wheels exist for Linux x86-64 and arm64 on CPython 3.12. It wraps the Rust `calamine` crate (MIT), compiled into the wheel |

**Not proposed:**

| Package | Why not |
|---|---|
| `pandera[polars]` 0.36.0 (MIT) | Section 7 |
| `fastexcel` 0.21.0 (MIT) | Faster (2.0 s against 3.9 s) but loses the stored type per cell, which the Excel damage checks need |
| `openpyxl` 3.1.5 (MIT) | 25 s for the test workbook |
| `charset-normalizer`, `chardet` | Three known encodings need no detector |

**For other slices to decide, noted so nobody is surprised:**
- Slice 1's generator must write XLSX fixtures with numeric cells, merged cells and several sheets. I used `xlsxwriter` 3.3.4 (BSD-2-Clause) for my experiments. If slice 1 proposes it, slice 5a can use the same package to write `masked.xlsx`.
- The encrypted fixture can be a real one made once, off-repo, from a three-row synthetic sheet. I made mine with `msoffcrypto-tool` (MIT). It does **not** become a dependency. A second test builds the OLE2 header and directory bytes by hand, so the signature test has no binary it cannot explain.

**Version note:** 0a's lock file resolves Polars 2.2.0, the version measured here. Its `pyproject.toml` says `polars>=1.0`. Every API remark in this document is against 2.2.0 (for example `read_csv(infer_schema=False)`). A lock update to another Polars version means re-running the tests for section 1.3 first.

## 9. Performance plan, with measurements

### 9.1 What I built and ran

- Machine: Apple M4, 10 cores, 24 GB. Python 3.12.15, Polars 2.2.0, python-calamine 0.9.1.
- Synthetic files made by a throwaway seeded script in `exp-2a/` (random IDs, made-up syllable names, mixed date styles, lakh commas, null markers, 1.8% of Aadhaar cells in scientific notation). Not the slice 1 generator.
- Times are wall-clock for one run. Peak memory is the process's maximum resident size from `/usr/bin/time -l`.
- "2 threads" means `POLARS_MAX_THREADS=2`, to stand in for a 2 vCPU container.

Files:

| File | Rows × columns | Size |
|---|---|---|
| `t100k.csv` | 100,000 × 42 | 37.9 MB |
| `t131k_cap.csv` | 131,000 × 42 | 49.7 MB (just under the cap) |
| `t500k.csv` | 500,000 × 42 | 189.7 MB (**3.8 times the size cap**, measured for scale only) |
| `t500k_narrow.csv` | 500,000 × 10 | 40.8 MB (inside both caps) |
| `t100k.xlsx` | 100,000 × 42 plus a second sheet | 30.8 MB, unpacks to 216 MB. 1,800 Aadhaar cells stored as numbers |

### 9.2 CSV: ingest, profile and a representative set of checks

The check set: missing and null-marker counts on all 42 columns, nine type patterns on all 42 columns, guarded shapes on all columns, multi-format date parsing on 8 columns, number parsing on 9 columns, four domain checks, three consistency checks, one timeliness check, the log-scale outlier rule, four Excel damage patterns, duplicate loan keys, exact duplicate rows, and row samples.

| Step | 100k, 10 threads | 100k, 2 threads | 131k (cap), 2 threads | 500k, 10 threads | 500k, 2 threads |
|---|---|---|---|---|---|
| Encoding sniff | 0.01 s | 0.01 s | 0.01 s | 0.02 s | 0.03 s |
| `csv` pre-scan | 0.40 s | 0.43 s | 0.46 s | 1.72 s | 1.75 s |
| Polars read as text | 0.02 s | 0.05 s | 0.04 s | 0.12 s | 0.16 s |
| Profile: counts, distinct, lengths | 0.18 s | 0.40 s | 0.54 s | 0.64 s | 1.84 s |
| Profile: type shares | 0.19 s | 0.61 s | 0.60 s | 0.89 s | 2.43 s |
| Profile: shapes | 0.53 s | 1.10 s | 1.34 s | 2.01 s | 4.68 s |
| Parsed shadow (dates, numbers) | 0.05 s | 0.14 s | 0.19 s | 0.28 s | 0.66 s |
| All checks, with row samples | 0.03 s | 0.04 s | 0.05 s | 0.10 s | 0.20 s |
| **Total** | **1.4 s** | **2.8 s** | **3.2 s** | **5.8 s** | **11.8 s** |
| **Peak memory** | 0.46 GB | 0.41 GB | 0.53 GB | 1.70 GB | 1.68 GB |

Other CSV numbers:
- Windows-1252 input, 100k, 2 threads: 2.2 s in total, 0.57 GB. The transcode itself was 0.05 s.
- 500,000 × 10 narrow file: pre-scan 0.38 s, Polars read 0.01 s.
- The shapes row above is the unguarded version. The guarded version from section 3.3 (which skips free text) took 0.62 s for 100k on 2 threads.

### 9.3 XLSX read (100,000 × 42, 30.8 MB)

| Reader | Time | Peak memory | Note |
|---|---|---|---|
| `python-calamine`, chunked, text plus kind per cell (the proposal) | 3.9 s | 0.63 GB | 2.6 s of it is calamine parsing the sheet |
| `python-calamine`, all rows to Python at once | 4.4 s | 0.84 GB | Why the design reads in chunks |
| `fastexcel`, all strings | 2.0 s | 0.55 GB | No stored type per cell |
| `openpyxl`, read-only | 25.3 s | 0.05 GB | Too slow |
| Sheet names only | 0.01 s | | |
| Dimension hint from the sheet XML | 0.001 s | | |

- The XLSX read is single-threaded Python plus Rust. More cores do not help it.
- After the read, profile and checks cost the same as for CSV.
- Estimate, not measured: an XLSX at the 50 MB cap holds about 165,000 such rows and would take about 6.5 s and 1.0 GB.

### 9.4 What this means for the 3-minute target

Target (acceptance criterion 27): the 100,000-row, 42-column tape completes Inspect plus Apply in under 180 s on the demo engine, likely 2 vCPU and 4 GiB.

- I could not measure a Cloud Run vCPU. I assume it is about 3 times slower than an M4 core at two threads. That factor is a guess to be replaced by a real number in slice 2b.
- 2a's work appears in both phases: Inspect runs ingest, profile and checks. Apply runs ingest again and checks twice (before and after).

| 2a's share, 100k CSV | Measured, M4, 2 threads | Estimate on the demo container (× 3) |
|---|---|---|
| Inspect: ingest + profile + checks | 2.8 s | about 9 s |
| Apply: ingest again + checks twice | about 0.8 s | about 3 s |
| **Total** | **3.6 s** | **about 11 s of the 180 s** |

For the 100k XLSX: Inspect about 6.2 s measured (3.9 s read plus 2.3 s of profile and checks), about 19 s estimated. Apply's share about 4.3 s measured, about 13 s estimated.

**Budget 2a should hold itself to:**

| Measure | Budget | Now |
|---|---|---|
| Inspect, 100k × 42 CSV, dev Mac, 2 threads | 5 s | 2.8 s |
| Inspect, 100k × 42 XLSX, dev Mac, 2 threads | 10 s | about 6.2 s |
| Peak memory, any input inside the caps | 1.5 GB | 0.41 to 0.63 GB measured, about 1.0 GB estimated at the XLSX cap |
| Inspect on the demo container, CSV / XLSX | 15 s / 30 s | To be measured in 2b |
| All of 2a's work across both phases, demo container, CSV | 20 s of the 180 s | about 11 s estimated |

- That leaves about 160 s for PII detection, masking, scoring and the PDF. The real risk to the target sits in 3a (pattern scans over 4.2 million cells) and 5a, not here.
- A CI test runs Inspect on the slice 1 tape with two threads and fails above a loose limit (15 s CSV, 30 s XLSX on a CI runner). It is a tripwire for a regression, not a benchmark.

### 9.5 What would break the budget

1. **Python code per cell.** The XLSX loop already spends 1.3 s on 4.2 million cells. A `map_elements` check or a row loop would add seconds per column. Banned by a test.
2. **`openpyxl`.** 25 s for one read, and 2a's read happens once per phase.
3. **Reading the XLSX more than once per phase.** Each read costs about 4 s here, about 12 s on the container.
4. **Unguarded shapes on free text.** Shapes are the most expensive profile item. Skipping free-text columns halves it.
5. **Running checks one by one.** That would scan the frame forty times instead of once.
6. **Pandera's failure-case tables** on a column with many failures. It builds a row per failing cell.
7. **Memory at the XLSX cap.** A highly compressible 50 MB workbook can unpack to several hundred MB. The zip guard and the 4 GiB container cover it, but a second copy of the parsed sheet would not fit comfortably.
8. **A larger cap later.** At 500,000 × 42 the CSV path needs 1.7 GB and 12 s on two threads. Workable, but the XLSX path would need a streaming reader first.

## 10. What the generator's manifest must record (for slice 1)

### 10.1 Requirements

1. **One manifest per fixture file**, next to it, same base name. The engine never reads it. Only tests do.
2. **One row numbering: `source_row`**, as defined in this document. The manifest also states `header_row` and `data_start_row`.
3. **File facts:** format, encoding, BOM, delimiter, sheets, chosen sheet, row and column counts, bytes, SHA-256, seed, generator version, as-of date to use, outcome column and meaning.
4. **Column truth:** for each column its position, header text, true role, true type, protected flag, leakage flag. This scores the role suggestions and the type inference.
5. **Every planted defect, per check id:** the column (or columns), the variant, the count, the denominator the check should use, and the rows.
   - Rows are an explicit sorted list of `source_row` numbers up to 50,000 rows.
   - Above that, a rule: `start`, `step`, `count`.
   - Column and file checks carry no rows.
6. **Variants matter.** Examples: EXD-001 `text_scientific` or `numeric_stored`. CMP-002 by marker. VAL-002 `no_such_day` or `unknown_format`. STR-004 `keyword` or `sum_row`.
7. **No accidental failures.** Outside the planted cells, the tape must be clean for every 2a check. My throwaway generator shows why this must be a rule: random 10-digit loan ids gave 20 accidental duplicates in 500,000 rows. So: draw IDs without replacement, keep 16-digit account numbers from ending in 0 unless planted, keep clean dates inside the as-of date, and so on.
8. **One planted defect per cell**, unless the pair is listed under `overlaps`. (CMP-002 inside CMP-001 is by definition and needs no listing.)
9. **`expected_findings`:** the full list of (check id, column, count, denominator) the engine should report for 2a checks, computed by the generator from what it planted. This is what CI compares first.
10. **Every 2a check planted at least once with a count above 20**, so sample truncation is exercised, in a small "defect tape" of about 2,000 rows for fast CI.
11. **Size rule for the scenario 1 tape:** `nbfc_retail_100k.csv` must stay under 45 MB. My 42-column tape is 37.9 MB at 379 bytes a row. Longer addresses and remarks could push a 100,000-row tape past the 50 MB cap, and the demo's own file would be refused.

### 10.2 How CI compares

- **Exact checks** (structure, completeness, uniqueness, parsing, domain, consistency, EXD-001, EXD-004, timeliness): count and denominator must equal the manifest, and the failing row set must equal the manifest rows.
- **Heuristic checks** (EXD-002, EXD-003, STR-004, OUT-001): recall and precision against the manifest rows, with thresholds in config. Starting values I propose: recall at least 0.95, precision at least 0.95, and no precision test for OUT-001 because a natural tail may be flagged. These numbers need the maintainer's yes (question B8).
- **Roles:** share of columns whose suggested role in the high band equals the manifest's true role. Starting threshold 0.90, same caveat.

### 10.3 Proposed JSON shape

```json
{
  "manifest_version": "1.0",
  "generator": {"version": "0.1.0", "seed": 20261127},
  "file": {
    "name": "psb_mis_extract.xlsx",
    "format": "xlsx",
    "bytes": 2500000,
    "sha256": "<64 hex>",
    "encoding": null,
    "bom": false,
    "delimiter": null,
    "sheets": ["loan_tape"],
    "sheet": "loan_tape",
    "header_row": 1,
    "data_start_row": 2,
    "data_rows": 20000,
    "columns": 42,
    "as_of_date": "2026-10-31",
    "outcome": {"column": "converted_flag", "meaning": "converted"}
  },
  "columns": [
    {"position": 1, "header": "LAN", "role": "loan_id", "type": "id",
     "protected": false, "leakage_suspect": false}
  ],
  "structure": {
    "blank_headers": [],
    "duplicate_headers": [],
    "empty_columns": [],
    "preamble_rows": 0,
    "merged_ranges_header": 0,
    "merged_ranges_data": 0,
    "total_rows": [],
    "ragged_rows": [],
    "other_sheets": 0
  },
  "defects": [
    {
      "check_id": "EXD-001",
      "column": "aadhaar",
      "columns": ["aadhaar"],
      "variant": "numeric_stored",
      "count": 1800,
      "denominator": 20000,
      "rows": {"kind": "list", "values": [12, 31, 47]},
      "match": "exact"
    },
    {
      "check_id": "CON-001",
      "column": "sanc_dt",
      "columns": ["sanc_dt", "disb_dt"],
      "variant": "sanction_after_disbursal",
      "count": 250,
      "denominator": 19900,
      "rows": {"kind": "rule", "start": 102, "step": 79, "count": 250},
      "match": "exact"
    }
  ],
  "overlaps": [],
  "expected_findings": [
    {"check_id": "CMP-001", "column": "roi", "count": 212, "denominator": 20000},
    {"check_id": "EXD-001", "column": "aadhaar", "count": 1800, "denominator": 20000}
  ]
}
```

(The `rows.values` list is cut short here. In a real manifest it holds all 1,800 numbers.)

Fixture set 2a needs from slice 1:

| Fixture | Used for |
|---|---|
| `nbfc_retail_100k.csv` and manifest | Scenario 1, speed tripwire |
| `psb_mis_extract.xlsx` and manifest, one sheet, 1,800 numeric Aadhaar cells | Scenario 3 |
| `defects_2k.csv` and manifest, every 2a defect planted | Acceptance criterion 5, the manifest comparison |
| The same small tape as UTF-8 with BOM, as Windows-1252 (with characters such as `é` and a curly quote), and with a semicolon delimiter | Acceptance criterion 1 |
| `messy_layout.xlsx`: title row, merged band, total row, a second sheet | Structure checks, acceptance criterion 2 |
| A tiny encrypted workbook (made once, see section 8) | Acceptance criterion 2, scenario 9 |

Over-cap files are made inside the tests, not stored in the repo.

## 11. Test plan

Rules:
- Red first: each test is written and seen to fail before its code exists.
- Test names never contain a cell value.
- Caps are config, so most cap tests use a 1 MB and 1,000-row config with small files.
- Engine side only. The web halves of these criteria belong to 2b.

### 11.1 Order of writing (each line: test, then the code that turns it green)

**PR 1: ingest, profile, roles, CLI**

| # | Test | Maps to |
|---|---|---|
| 1 | `test_sniff_zip_is_xlsx_and_plain_text_is_csv` | AC1 |
| 2 | `test_sniff_ole2_with_encrypted_package_is_refused_as_encrypted` (hand-built bytes) | AC2, scenario 9 |
| 3 | `test_real_encrypted_workbook_is_refused_and_bundle_folder_stays_empty` | AC2, scenario 9 |
| 4 | `test_legacy_xls_is_refused_as_unsupported` | AC1 |
| 5 | `test_file_over_size_cap_is_refused_before_any_read` (adapter spy: zero bytes read) | AC1, scenario 9 |
| 6 | `test_refusal_message_is_fixed_template_and_says_nothing_was_stored` | Scenario 9 |
| 7 | `test_csv_utf8_reads_all_columns_as_text` | AC1 |
| 8 | `test_csv_utf8_bom_is_stripped_from_first_header` | AC1 |
| 9 | `test_csv_windows_1252_round_trips_non_ascii_cells` (compares cell hashes, not text) | AC1 |
| 10 | `test_csv_utf16_is_refused_as_unsupported_encoding` | AC1 |
| 11 | `test_csv_row_cap_is_refused_in_prescan_before_polars_parses` (parser spy) | AC1 |
| 12 | `test_csv_semicolon_tab_and_pipe_delimiters_are_detected` | AC1 |
| 13 | `test_csv_ragged_rows_are_kept_and_counted_not_truncated` | AC1, constitution (no dropped row) |
| 14 | `test_csv_blank_lines_and_quoted_newlines_keep_row_count_equal_to_prescan` | AC1 |
| 15 | `test_leading_zeros_and_scientific_text_survive_ingest_unchanged` | Scenario 3 |
| 16 | `test_polars_exception_is_mapped_to_engine_error_without_its_message` | AC4, AC14 |
| 17 | `test_xlsx_single_sheet_reads_as_text_with_cell_kinds` | AC1 |
| 18 | `test_xlsx_numeric_id_cells_render_as_stored_digits_not_scientific` | Scenario 3 |
| 19 | `test_xlsx_multi_sheet_without_choice_asks_for_sheet` | AC2 |
| 20 | `test_sheets_command_lists_worksheets_with_safe_names` | AC2 |
| 21 | `test_xlsx_chosen_sheet_by_index_and_by_name` | AC2 |
| 22 | `test_xlsx_row_cap_and_unpacked_size_guard` | AC1 |
| 23 | `test_header_row_found_under_title_and_merged_band` | Spec 5 structure |
| 24 | `test_unsafe_or_missing_header_gets_position_name_and_text_is_not_kept` | AC4 |
| 25 | `test_ingest_emits_lineage_naming_every_column_and_runner_fingerprint_passes` | AC11 |
| 26 | `test_type_inference_per_type_on_the_defect_tape` (against manifest column truth) | Spec 5 |
| 27 | `test_date_gate_stops_two_digit_year_being_read_as_year_26` | Spec 5 validity |
| 28 | `test_grouped_amounts_parse_and_loose_commas_do_not` | Spec 5 |
| 29 | `test_profile_value_free_tier_has_no_value_keys` (schema, unknown keys forbidden) | AC4 |
| 30 | `test_profile_no_cell_value_string_appears_in_any_output` (see 11.2) | AC4 |
| 31 | `test_shapes_withheld_for_low_cardinality_free_text_and_small_groups` | AC4 |
| 32 | `test_cleared_flag_adds_values_block_and_uncleared_never_has_it` | AC4 |
| 33 | `test_role_suggestions_match_manifest_roles_above_threshold` | Spec 5 roles |
| 34 | `test_role_dictionary_loads_with_string_keys_only_and_unique_synonyms` | Constitution 3 (config) |
| 35 | `test_outcome_column_and_meaning_are_recorded_and_unknown_column_is_refused` | AC3 engine side, spec 12 |
| 36 | `test_leakage_suspect_flag_from_role_and_from_header_keyword` | Spec 12 |
| 37 | `test_inspect_cli_runs_with_network_off_and_writes_profile_and_columns` | AC23 partial |
| 38 | `test_profile_json_is_byte_identical_on_two_runs` | Constitution 1 |
| 39 | `test_canary_sentinels_absent_from_stdout_stderr_logs_and_bundle_after_inspect` | AC4, AC14 |
| 40 | `test_scenario_1_100k_tape_profiles_42_columns_value_free` | Scenario 1 |

**PR 2: checks, findings, manifest comparison**

| # | Test | Maps to |
|---|---|---|
| 41 | `test_catalogue_and_registered_checks_match_exactly_or_engine_refuses_to_start` | AC5 |
| 42 | `test_every_check_in_config_reports_id_column_count_denominator_pass_share` | AC5 |
| 43 | `test_unmapped_role_gives_not_run_with_reason_not_a_missing_finding` | AC5 |
| 44 | one test per check id, `test_<id>_counts_match_manifest`, in catalogue order | AC5, spec 5 |
| 45 | `test_findings_match_manifest_expected_findings_exactly_for_exact_checks` | AC5, constitution 3 (measured claims) |
| 46 | `test_heuristic_checks_meet_recall_and_precision_thresholds` | Constitution 3 |
| 47 | `test_scenario_3_xlsx_reports_1800_cells_under_exd_001_and_changes_nothing` | Scenario 3 |
| 48 | `test_sample_rows_are_source_rows_capped_sorted_and_flagged_truncated` | AC5 |
| 49 | `test_findings_detail_holds_no_string_outside_the_fixed_list` | AC4 |
| 50 | `test_uncleared_column_findings_hide_lag_days_and_outlier_fences` | AC4 |
| 51 | `test_changing_a_param_in_checks_yaml_changes_counts_with_no_code_change` | AC16 spirit |
| 52 | `test_checks_do_not_change_the_frame` (fingerprint before and after) | AC11 |
| 53 | `test_no_python_per_cell_calls_in_checks_or_profile` (source scan) | AC27 |
| 54 | `test_findings_json_is_byte_identical_on_two_runs` | Constitution 1 |
| 55 | `test_canary_sentinels_absent_after_checks_including_forced_failures` | AC4, AC14 |
| 56 | `test_inspect_speed_tripwire_100k_csv_and_xlsx` (marked slow) | AC27 |

### 11.2 The leak test, in detail (test 30 and 55)

- Build, in the test's memory, the set of all trimmed cell values of the fixture that contain a letter and are 4 or more characters long.
- Remove the header names and the fixed words from config (null markers, role names, check names).
- Assert that no member of the set appears as a JSON string, or inside one, anywhere in `profile.json`, `findings.json`, `columns.json`, `lineage.jsonl`, standard output, standard error or the log.
- This catches any future field that starts carrying values, not only the fields we thought of.

### 11.3 Mapping back

| Spec item | Tests |
|---|---|
| AC1 (formats, encodings, caps) | 1, 4, 5, 7 to 14, 17, 22 |
| AC2 (sheet choice, password) | 2, 3, 19, 20, 21 |
| AC4 (no cell value for uncleared columns) | 16, 24, 29 to 32, 39, 49, 50, 55 |
| AC5 (every check runs and reports) | 41 to 46, 48 |
| Scenario 1 | 40 (the "9 columns tagged as PII" half is 3a) |
| Scenario 3 | 15, 18, 47 (the "still tagged Aadhaar" and "readiness loses points" halves are 3a and 4a) |
| Scenario 9 | 2, 3, 5, 6 (the upload screen half is 2b) |

## 12. Files to add or change

Paths follow 0a as it stands on its branch today (`engine/src/prepgate_engine/`, tests in `engine/tests/`).

**PR 1, "2a-i: ingest, value-free profile, role suggestions, Inspect CLI"** (about 1,700 lines of code, 1,300 of tests, 600 of config)

| File | Holds | Rough size |
|---|---|---|
| `engine/src/prepgate_engine/ingest/sniff.py` | Magic bytes, OLE2 directory test, encoding choice | 130 |
| `engine/src/prepgate_engine/ingest/csv_reader.py` | Delimiter choice, pre-scan, Polars text read | 170 |
| `engine/src/prepgate_engine/ingest/xlsx_reader.py` | Zip guard, sheet list, chunked cell conversion, kinds | 190 |
| `engine/src/prepgate_engine/ingest/structure.py` | Header row, preamble, total rows, header safety | 220 |
| `engine/src/prepgate_engine/ingest/step.py` | The step, ingest report, lineage | 120 |
| `engine/src/prepgate_engine/parsing/{nulls,numbers,dates,booleans}.py` | Expression builders shared with 3a | 260 |
| `engine/src/prepgate_engine/profile/{infer,shapes,tiers,step}.py` | Type inference, guarded shapes, the two tiers, `profile.json` | 420 |
| `engine/src/prepgate_engine/roles/{normalise,match,flags}.py` | Header matching, outcome, protected, leakage flags | 220 |
| `engine/src/prepgate_engine/cli.py` (change) | New flags on `run`, and a `sheets` command (section 1.8) | 90 |
| `engine/src/prepgate_engine/errors.py` (change) | The new codes in `ErrorCode` and their fixed texts in `MESSAGES` (1.10) | 40 |
| `engine/src/prepgate_engine/steps.py` (change) | `IngestPlaceholder` is replaced by the real step. `profile` joins `default_pipeline()` | 20 |
| `engine/src/prepgate_engine/context.py` (change) | The fields listed under "What 2a needs" below | 20 |
| `config/ingest/ingest.yaml`, `config/parsing/parsing.yaml`, `config/profile/profile.yaml` | Sections 1.11, 2.4, 3.4 | 90 |
| `config/dictionary/loan_tape.yaml` | Section 6.5 | 500 |
| `engine/pyproject.toml`, `engine/uv.lock` (change) | `python-calamine==0.9.1` | |
| `engine/tests/ingest/`, `tests/profile/`, `tests/roles/`, `tests/cli/` | Tests 1 to 40 | 1,300 |

**PR 2, "2a-ii: check engine, catalogue, findings, manifest comparison"** (about 1,200 lines of code, 900 of tests, 600 of config)

| File | Holds | Rough size |
|---|---|---|
| `engine/src/prepgate_engine/checks/engine.py` | Registry, view, one-pass runner, start-up validation | 240 |
| `engine/src/prepgate_engine/checks/{structure,completeness,uniqueness,validity,consistency,excel_damage,outliers,timeliness}.py` | The 34 checks | 780 |
| `engine/src/prepgate_engine/checks/findings.py` | `findings.json` writer and schema | 110 |
| `engine/src/prepgate_engine/checks/step.py` | The step, `quality_flags` | 70 |
| `config/checks/checks.yaml` | Section 4.5 without the 3a entries | 520 |
| The thresholds config that slices 1 and 3a use for recall (add keys) | Recall and precision for heuristic checks and roles | 15 |
| `engine/tests/checks/` and `tests/manifest/` | Tests 41 to 56 | 900 |

**The seam between the two PRs:** PR 1 ends with a working `prepgate-engine run --phase inspect` that writes `profile.json` and the draft `columns.json`. PR 2 adds one step and one output file and touches no PR 1 module except to read the ingest report and the parsing builders. Each PR is green and useful alone.

**Why split:** one PR would be near 3,000 lines of code plus 2,200 of tests. Too much to review well, and the slice is scored 4. The constitution says one branch and one PR per slice, so the split needs the maintainer's yes and two rows in the build plan (question T8).

**What 2a needs from other slices:**

| From | Need |
|---|---|
| 0a | `ColumnMeta` today has `type`, `role`, `pii_class`, `masking_action`, `quality_flags`, `outcome`, `leakage_suspect`. Add `pii_cleared: bool = False`. Only 3a writes it |
| 0a | `RunContext.scratch`: an in-memory dict, `repr=False`, never written out, emptied when the phase ends. Holds the XLSX cell kinds and the ingest report |
| 0a | A place for run inputs on the context (as-of date, sheet, outcome, reviewed columns file) |
| 0a | `position`, `role_suggestion`, `protected`, `unit_hint` as optional `ColumnMeta` fields, so they reach `columns.json` |
| 0a | Nothing more from storage. `size`, `open_read` and `sha256` are already on the adapter, which is what the cap and the bounded read need |
| 1 | The manifest and fixtures in section 10. PR 2 cannot go green without them. PR 1 needs only small fixtures |
| 3a | One null-marker list, one date-format list and one grouping pattern, each in one config file read by both slices (question T11). `pii_class` on roles as in 6.1 |
| 3a | What type a column has after standardise when some cells do not parse (question T5) |
| 4a | Gates read CMP-001 by role, and must not weight VAL-001 together with VAL-002 or VAL-003 for one column |

## 13. Questions

### 13.1 Business questions (for the maintainer)

**B1. The 50 MB cap stops a 42-column tape at about 130,000 rows. Is that the intended demo limit?**
- Measured: 379 bytes a row for 42 columns. 500,000 such rows are 190 MB.
- Options: (a) keep both caps and say on the upload screen that wide files hit the size cap first. (b) raise the size cap later with paid storage. (c) lower the stated row cap to match.
- Recommendation: (a). The demo file is 100,000 rows and fits. The engine handled 190 MB in 12 s, so the cap is a storage choice, not an engine limit.

**B2. Which roles are "core fields" for the credit model gate?** The spec says "core fields mapped and 95% filled" but does not list them.
- Options: (a) six: loan id, product, disbursal date, sanctioned amount, interest rate, tenure. (b) those six plus bureau score and income. (c) you give the list.
- Recommendation: (a) as the starting value. It is in the dictionary draft, marked for your review. Bureau score and income are often missing for good reasons and would fail the gate on honest tapes.

**B3. What happens to rows that are not loan records: title rows above the header, and total rows at the foot?** The constitution says never drop a row. Criterion 10 says the export has the same rows as the upload.
- Options: (a) title rows are layout, not data: left out of the dataset and the export, with a lineage event that counts them. Total rows stay in the data, flagged by STR-004, and you decide per run. (b) keep everything, including title rows, as data rows. (c) refuse a file with either and ask for a clean one.
- Recommendation: (a). A title row can hold a person's name and no masking rule would cover it, so carrying it into the export is a leak risk. Total rows hold sums, not people, and flagging them is honest. This reading of "never drop a row" needs your yes.

**B4. Should DPD, asset classification and last payment date be leakage suspects when the outcome is "defaulted"?**
- The brief lists four by nature: write-off date, collection status, closure date, settlement flag. Those are in the draft.
- Options: (a) only the four. (b) add a rule in the dictionary: these three become suspects when the outcome meaning is "defaulted". (c) flag them always.
- Recommendation: (b). They are fair features for a conversion model and near-copies of the answer for a default model. It is one optional key per role.

**B5. Do quasi-identifier columns (date of birth, PIN code, gender) count as "cleared"?** Spec section 6 says "flag only" for them. Cleared columns show minimum, maximum and top values.
- Options: (a) not cleared: they stay value-free. (b) cleared: the screen shows the oldest date of birth and the top PIN codes.
- Recommendation: (a). An exact extreme date of birth is one person's value. This is 3a's switch to set, but it changes what the 2a profile shows.

**B6. Interest rate units.** The range check is 0 to 60. A rate stored as a fraction (0.12 for 12%) passes it wrongly. An Excel percent cell is stored as 0.12.
- Options: (a) check only 0 to 60 as written. (b) also flag a rate column where every value is 1 or below as "may be a fraction", as information.
- Recommendation: (b). No value is changed, the reader is warned.

**B7. Date order: must sanction be strictly before disbursal?** The spec says "sanction date before disbursal before maturity".
- Options: (a) same-day sanction and disbursal passes, disbursal must be strictly before maturity. (b) strict everywhere. (c) equal allowed everywhere.
- Recommendation: (a). Same-day disbursal is normal for small-ticket retail loans. It is the `allow_equal` parameter in the catalogue.

**B8. Starting values I had to pick. Each needs your yes or a new number.**

| Value | Proposed | Where |
|---|---|---|
| Latest date may trail the as-of date by | 45 days | TIM-001 |
| Outlier rule strength | 3.5 robust deviations on log scale | OUT-001 |
| Minimum rows and distinct values behind a shape or top value | 10 | profile privacy |
| Row numbers shown per finding | 20 | checks defaults |
| Lost-zero rule: share of cells at the usual length | 90% | EXD-002 |
| 16-digit truncation: share needed before counting | 30% | EXD-003 |
| Heuristic checks against the manifest | recall 95%, precision 95% | CI thresholds |
| Role suggestions against the manifest | 90% right in the high band | CI thresholds |

**B9. A workbook with one data sheet and one or more other sheets: always ask?**
- Options: (a) always ask when there is more than one worksheet, with the largest pre-selected. (b) pick the only non-empty sheet silently.
- Recommendation: (a). It is what criterion 2 says, and a silent pick is a guess.

**B10. Extra domain ranges?** The spec gives three (rate, tenure, DPD). Section 8 adds "outstanding not negative". Ranges such as bureau score 300 to 900 or tenure at most 360 months are common but not in the spec, so they are **not** in the catalogue.
- Options: (a) leave as is. (b) you name the ranges you want and they become config entries.
- Recommendation: (a) for v0.1.

**B11. Null markers beyond the spec's list.** The spec names `NA`, `-`, `NULL` and blank. Real MIS files also use `N/A`, `#N/A`, `nil`, `none` and a lone dot. 3a's draft asks the same thing (its B14).
- Options: (a) only the spec's four. (b) the longer list.
- Recommendation: (a), the same answer as 3a's draft. A longer list is a one-line config change. With (a), a cell holding `N/A` counts as a value, and shows up in VAL-001 instead of CMP-002.

### 13.2 Technical questions (for the orchestrator and the other designers)

**T1. Which form does scenario 3's fixture use for the 1,800 Aadhaar cells?**
- An XLSX cell cannot "hold `4.12346E+11`" except as a number shown that way, or as text typed that way.
- Options: (a) numeric cells in General format (what a real bank workbook has; digits intact in the file). (b) text cells holding the damaged string (digits lost). (c) both, in two fixtures.
- Recommendation: (a) for `psb_mis_extract.xlsx`, and the text form planted in the CSV tape. EXD-001 counts both and splits them in `detail`.

**T2. Number formats are not read.** Accept the limit described in 1.4, or pay 25 s for `openpyxl`?
- Recommendation: accept the limit. The stored type carries the finding.

**T3. Century for two-digit years.**
- Options: (a) a window around the as-of date: 60 years back, 39 forward, and a date of birth is never in the future. (b) the library default (00 to 69 are 2000s), which reads a 1965 birth as 2065. (c) refuse to parse two-digit years.
- Recommendation: (a), with every two-digit-year cell counted by VAL-005.

**T4. `.xlsm` workbooks (with macros).** They are zip files and calamine reads the cells without running anything.
- Options: (a) refuse as unsupported, since the spec says XLSX. (b) accept and ignore the macros.
- Recommendation: (a) for v0.1.

**T5. Column types after standardise.** 3a's draft answers this: standardise leaves canonical text and records the type in `columns.json`. Then the check view parses text in all three stages, and the "already typed" branch in 4.1 is not needed. Confirm and I drop it.

**T6. Field names.** This document says `pii_cleared`. 3a's draft names the same field `clear`. One name must win before either slice is built. I suggest `pii_cleared`, because `clear` alone reads like a command. Same for unnamed columns: `column_007` here, `col_1` in 3a's draft. And `ctx.scratch` is my name for a need, 0a may choose another.

**T7. The 3a catalogue entries.** I drafted UNQ-003 and VAL-020 to VAL-026 so the ids and shapes line up. 3a owns their parameters and may change them.

**T8. Two PRs for one slice.** The constitution says one PR per slice. Options: (a) rename to slices 2a-i and 2a-ii in the build plan. (b) one large PR.
- Recommendation: (a).

**T9. Unpacked-size guard for XLSX (1,024 MB) and the column cap (1,000).** Both are safety limits I added. Say if either should differ.

**T10. The Cloud Run slowdown factor (3×) is a guess.** Slice 2b should time Inspect on the real host once and replace the estimate in section 9.4.

**T11. One home for shared lists.** 3a's draft puts null markers and date formats in `config/standardise/safe_fixes.yaml`. This draft puts them in `config/parsing/parsing.yaml`. Two lists would drift.
- Options: (a) `parsing.yaml` owns null markers, date formats and grouping patterns, and `safe_fixes.yaml` refers to them. (b) the other way round.
- Recommendation: (a), because Inspect needs them before standardise exists. A test fails if a second list appears.

**T12. XLSX reader.** 3a's draft assumed `fastexcel` to read XLSX. This design proposes `python-calamine` (section 1.4). 3a's round-trip test works the same through it, because every exported cell is text.

## Appendix: where the experiment files are

The experiment files were throwaway scripts, kept outside the repo.

| File | What it is |
|---|---|
| `gen.py`, `gen_xlsx.py` | Throwaway synthetic generators |
| `bench.py` | CSV ingest, profile and checks timing |
| `rd_xlsx.py`, `rd_xlsx2.py` | XLSX reader comparison and the chunked design |
| `match.py` | Role matcher prototype with the 110 header variants |
| `checks.yaml`, `loan_tape.yaml` | The two drafts, as loaded and cross-checked |
| `data/` | Synthetic files only. The largest ones were removed after measuring. `gen.py` and `gen_xlsx.py` rebuild them in seconds |

Nothing in the PrepGate repo was touched.
