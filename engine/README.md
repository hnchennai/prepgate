# PrepGate engine

Python data plane for PrepGate. One Docker image. Runs from a CLI on a local folder with the network off.

**To try PrepGate**, type `./prepgate` in the repo's folder. That one command installs, builds and starts the engine and the web app. See [the quick start](../README.md). The rest of this file is for work on the engine.

Commands, from `engine/`:

- `uv sync --frozen`
- `uv run pytest`
- `uv run ruff check . && uv run ruff format --check .`
- `uv run prepgate-engine run --input <file> --out <folder> --config ../config --phase inspect --workspace <id> --as-of 2026-10-31`
- `uv run prepgate-engine run --input <file> --out <folder> --config ../config --phase apply --workspace <id> [--columns <reviewed columns.json>] [--raw-retention keep|delete]`
- `uv run prepgate-engine score --bundle <Apply out folder> --config ../config --out <file outside the bundle>` (see "Readiness")
- `uv run prepgate-engine pack --bundle <Apply out folder> --config ../config --out <file outside the bundle>` (see "Evidence pack")
- `uv run prepgate-engine sheets --input <workbook> --config ../config`
- `uv run prepgate-engine verify-lineage <folder>/lineage.jsonl`
- `uv run prepgate-engine gate --bundle <out folder> --manifest <file>.manifest.json --config ../config` (synthetic files only, see "The gate")
- `uv run prepgate-engine serve [--home /absolute/path] [--config ../config] [--port 8787] [--web-origin http://127.0.0.1:3000]` (see "Run the local server")

Dependencies at run time: `polars`, `pyyaml`, `python-calamine` 0.9.1 (MIT), which reads XLSX with the stored type of each cell, `xlsxwriter` 3.3.4 (BSD-2-Clause), which writes `masked.xlsx` (added in slice 3a-2), and `weasyprint` 70.0 (BSD-3-Clause), which draws `evidence_pack.pdf` (added in slice 5a, see "Evidence pack" for what it pulls in). WeasyPrint needs Pango and HarfBuzz from the system: `brew install pango` on a Mac, three Debian packages in the image. Tokens and masking use the standard library only. Tests also use the repo's own `synth/` project. The image installs with `--no-dev` and does not get it.

Rules for anyone adding a step:

- A step takes the run context and returns it. It emits a lineage event for every column it changes, adds or drops. The runner fails the run otherwise.
- The same holds for column metadata that decides what is shown or masked: `pii_class`, `pii_basis`, `pii_cleared`, `needs_review`, `pii_stats`, `suggested_action`, `pii_flags`, `masking_action`. A step that changes one of them for a column without a lineage event naming that column fails the run.
- Lineage parameters come from config or code constants. Never from cell values.
- Never log or print an exception message. Log the exception type and an engine error code.
- Log only through `log_event` with a `LogEvent`. Fields are numbers, or a code-written name under an allow-listed key. Refer to a column by `column_index`, never by name.
- Raise `EngineError(ErrorCode.X)` for an expected failure. Its text comes from the catalogue in `errors.py`. There is no way to pass message text.
- A step that changes column order emits a frame-level event (no column).
- Synthetic data only in tests and fixtures.
- Read limits, lists and patterns from `config/` through `settings.py`. Null markers, date formats and number grouping patterns live in `config/parsing/parsing.yaml` only.
- Parse with the builders in `prepgate_engine/parsing/`. Never cast strictly. A strict cast raises with the failing cell in its message, and a test scans the source for one.
- Working notes that hold raw-derived data go in `ctx.scratch`. It is never written out and is emptied when the phase ends.

## Inspect

Inspect reads a CSV or XLSX file into one all-text frame, detects PII, infers a type per column, suggests a role per column from its header, writes the profile, and runs the data quality checks. Nothing is cast, repaired or dropped. The steps run in the order `ingest`, `detect_pii`, `profile`, `check`.

Run inputs, as flags or as one JSON file with `--inputs` (never both):

| Flag | JSON key | Notes |
|---|---|---|
| `--as-of 2026-10-31` | `as_of_date` | Needed for Inspect. Two-digit years are read in a window of 60 years back and 39 forward from it |
| `--sheet NAME` or `--sheet-index N` | `sheet_name`, `sheet_index` | Needed when the workbook has more than one worksheet. `sheets` lists them, numbered from 1 |
| `--outcome COLUMN --outcome-meaning converted` | `outcome_column`, `outcome_meaning` | Meaning is converted, churned, topped_up, defaulted or other. The engine never picks an outcome itself |
| `--use-case credit_model` (repeatable) | `use_cases` | credit_model, rag_llm, collections_bot |
| `--dataset-name`, `--source-system`, `--owner` | same names with `_` | Free text, at most 120 characters each. Written to `run_inputs.json` only. Never logged |
| `--purpose`, `--retention` | `purpose`, `retention` | Optional (slice 5a): what the data is for and how long the owner keeps it, for the pack's dataset metadata (RBI draft para 48). Same rules as the free text above. The pack prints "not given" when absent |
| `--synthetic` | `synthetic` (true or false) | The data is synthetic. The pack then says so in section 2. False when not given |
| `--delimiter semicolon`, `--header-row N` | `delimiter`, `header_row` | Overrides for odd files. A named header row must still look like labels |
| `--columns reviewed.json` | none, a flag only | A reviewed `columns.json` with confirmed roles. See "Roles for the checks" |

What Inspect writes into the output folder:

| File | Holds |
|---|---|
| `profile.json` | The ingest report (`file`, `structure`) and one entry per column. No run id and no clock time, so the same file and config give the same bytes |
| `findings.json` | What the checks found: per check and column a count, a denominator, a pass share and up to 20 row numbers. Once, at the top: how many rows were left out as totals, and their row numbers. No run id and no clock time |
| `columns.json` | The draft column sidecar: position, inferred type, `role_suggestion`, protected and leakage flags, outcome flag, `quality_flags`. `role` is empty unless `--columns` confirmed one. From PII detection: `pii_class`, `pii_basis`, `pii_cleared`, `needs_review`, `pii_stats` (counts and shares, never a value), `suggested_action` and `pii_flags`. `masking_action` stays empty: a person chooses it before Apply. `residual_preview`: what Apply's residual scan would redact, null for a column masked whole whatever the review says (slice 3b-1, see the residual scan). `description`: null until Apply |
| `run_inputs.json` | What the caller said about the run. Apply reads it back and checks it against the manifest |
| `lineage.jsonl` | One `file_loaded` event, one `preamble_rows_left_out` event with a count, one `column_loaded` event per column, one detection event per column and one `pii_summary` (see "PII detection"), and one `roles_confirmed` event with two counts when `--columns` was given. One `residual_previewed` event per column and a `residual_preview_summary`, counts only (slice 3b-1). Checks change no cell, so they add no transform event |
| `manifest.json` | SHA-256 and size of every file above |

Standard output holds one JSON line with the file names, the run id and the lineage anchors. A run gets a new id. `--run-id <32 characters 0-9 a-f>` gives it one, on Inspect only: the local server passes the id of the run folder, so one id is on the screen, in the log, in the lineage and on the pack. Apply carries on with the id in the lineage. So a run Inspected by an older engine keeps the id its bundle has. Logs go to standard error and never name a column.

A file that is refused (too large, not a workbook, no header row and so on) stores nothing. The output folder is left as it was before the run, and the same folder can take the next run. Standard output holds `{"code": "HEADER_NOT_FOUND", "phase": "inspect", "status": "refused"}`, the log has a `file_refused` line with the same code, and the exit code is 1.

### What the profile shows

Every column starts in the value-free tier: row count, missing count and rate, null-marker count, distinct count, inferred type with its share, length range, value shapes, date formats seen, and for XLSX how the cells were stored. No sample, no top value, no statistic.

A column that PII detection cleared (`pii_cleared`, see "The clearing rule") is in the cleared tier. It adds one key, `values`.

A cleared column is chosen by its header role, not proved safe by its content. If the header names an allowed role and the column holds something else, rounded percentiles, or top values that 10 or more rows share, can show it. A personal name used as a header is not detected.

The cleared tier writes no minimum, maximum, single value or mean.

What a cleared column shows, exactly:

- A number column: `p05`, `p25`, `p50`, `p75`, `p95`, each rounded to 2 significant figures. 304,279.3 is written 300000.0. No mean: beside percentiles that are all alike, a mean that differs gives the one large value away (99 rows at 50,000 and one at 4,237,000 have a mean of 92,000).
- A date column: the same five percentiles, each as year and month (`2025-03`). No day.
- A flag, a category or a code: the top values with their counts. A value is listed only when at least 10 rows hold it (`min_group_size`). A category whose values are several words gets no top values: the profile reads a column with a space in more than half its cells as free text like.
- `status`: `listed`, or `withheld_too_few_cells`.

What it never shows:

- A minimum, a maximum, a single value or a mean, for any column.
- Anything at all when the column has fewer than 100 cells that hold a value (`clearing.statistics_min_cells` in `config/pii/recognisers.yaml`). In a three-row file the minimum, the median and the maximum are the three rows.
- A percentile under 0.05 or over 0.95. The engine refuses such a config.

The floor of 100, the two significant figures and the percentile bounds are fixed in code. A percentile of a few hundred rows is still close to some row's value, and two figures do not pin a row down.

Guards on shapes, from `config/profile/profile.yaml`:

- A shape is listed only if it covers at least 10 rows and at least 10 distinct values. Otherwise it is counted as withheld. A gender column has one shape for two values, so its shape is a value in disguise.
- A free-text column (mean length above 30, or a space in more than half its cells) gets no shapes.
- A file with fewer than 100 data rows gets no shapes and no distinct counts.
- A value longer than 32 characters has no shape. Characters outside a fixed alphabet become `?`.
- A column with fewer than 10 distinct values gets no length range. A range over a handful of values all but names them: a flag column is 1 to 1.
- `min_group_size` has a floor of 5 in code. A config value under 5 is refused, so an edit cannot switch these guards off.

What stays exact, on purpose: `distinct_count`, `withheld_shapes` and `withheld_rows` are true counts, not rounded and not noised. Same file plus same config gives the same result. A reader of the profile can learn that a column has exactly 3 distinct values, or that 5 rows have a shape of their own. It cannot learn the values.

Only the `detect_pii` step sets `pii_cleared`. A test scans the source for any other place that does.

### How a file is read

- The container is decided from the first bytes, never from the file name. Refused before any parser runs: legacy `.xls`, a workbook with a password, a workbook with macros (`.xlsm`), a zip that is not a workbook, UTF-16 text.
- CSV encodings: UTF-8 with a byte order mark, UTF-8, then Windows-1252. Windows-1252 is reported as `fallback`, because nearly any bytes decode as it. Delimiters: comma, semicolon, tab, pipe.
- Every CSV field is read as text. Leading zeros and text such as `4.12346E+11` stay exactly as written.
- The standard `csv` module counts records and fields first. Polars then parses. If the two disagree on the number of records, the file is refused.
- A record with more fields than the header keeps them, in extra columns named by position. A record with fewer is padded with empty cells. Both are counted as ragged rows.

How an XLSX cell becomes text (number formats are not read):

| Stored as | Text in the frame |
|---|---|
| Text | The string, untouched |
| Number | The stored value written out in full, never in scientific notation. A whole number has no decimal point. `412345678901` stays `412345678901`. This is not a repair: digits Excel dropped stay dropped |
| Boolean | `TRUE` or `FALSE` |
| Date, date and time | ISO text, `2026-10-31` or `2026-10-31T09:30:00` |
| Formula | Its cached value, by the rules above |
| Error (`#N/A`) or empty | No value. The reader returns error cells as empty |

A cell with no value far from the data (a styled empty cell) does not widen the grid. A cell with a value does, and every empty cell before it counts towards the cell cap.

The stored kind of every cell (text, number, boolean, date, blank) is kept in memory for the phase, and the profile reports the counts per column as `xlsx_stored`. An Aadhaar number stored as a number is visible there.

### Rows that are not loan records

- Title and band rows above the header are layout. They are not loaded, and a lineage event records how many were left out. `structure.preamble_policy: refuse` in `config/ingest/ingest.yaml` refuses such a file instead.
- Total rows at the foot stay in the dataset. The ingest report flags them with their row number. STR-004 reports them, and no other row or cell count holds them (see "Total rows are left out of the counts").
- Row numbers are source rows: counted from 1, title rows and the header included, as a spreadsheet shows them.

### Header safety

A header is file content. Three rules keep a record from being shown as column names. The limits are in `config/ingest/ingest.yaml`.

- Row rule. The header row is the first full row. It is accepted only if at least 80% of its filled cells look like labels and at least 35% are made of words of the role dictionary and nothing else (`header_word_share_min`, starting value, owner to confirm). A file with fewer than 10 data rows under its header needs 60%, because the recurrence rule below has nothing to compare with in so small a file. A cell is read the way the role matcher reads a header, so `cust_nm`, `Loan ID` and `address_1` count. A branch name that ends in `Branch` does not: one known word beside unknown ones is what a data cell looks like. Placeholder headers (`col_12`, `Field28`, `column_7`, `Unnamed: 3`, `UDF 5`) are on neither side of the share. A row of names, cities and occupations is refused with `HEADER_NOT_FOUND`. A header row named with `--header-row` must pass the same rule.
- Recurrence rule. A real header cell does not come back as a value in its own column. Each header cell, trimmed and case folded, is compared with the first 1,000 data rows of its column. If two or more cells recur, or 20% or more of the filled cells, the row is data and the file is refused. Nothing of the comparison is written anywhere. A tape that repeats its header row inside the data, among the first 1,000 records, is refused by this rule too.
- Cell rule. A header cell is shown only if it passes every test, on the cell with everything but letters and digits removed and case folded: at most 4 digits in the whole cell, no PAN anywhere in it, not an IFSC as a whole, no `@`, at most 64 characters, not a number, not a date, no control character. A mobile number typed with a space, an Aadhaar number typed 4-4-4 and a PAN in lower case all fail. A cell that fails is named `column_007` style, `header_shown` is false, and its text is kept nowhere. A blank header is named the same way. A repeated header gets `__2`.
- Unicode format characters (zero width, bidi overrides, soft hyphen) are stripped from header text before any use.

The `sheets` command applies the cell rule to sheet names. A name that fails, or holds a control, bidi, line or paragraph separator character, is printed as `sheet_N` with `name_shown` false. Choose such a sheet with `--sheet-index`.

Measured on the synthetic tapes: every real header row passes, and none of 4,000 or more data rows passes. The lowest word share is 0.375 (12 of 32 cells, a core-banking extract with headers such as `FORACID` and `OPER_IFSC`), then 0.387 and 0.47. All others are 0.55 or more. That is why the share is 0.35 and not 0.40: at 0.40 two real-looking tapes would be refused.

There is no override. A tape refused by the row rule is refused, also when the row is named with `--header-row`. The fix is to add a header row to the file, or to extend the role dictionary (`config/dictionary/loan_tape.yaml`) with the words the tape uses.

Known limits. What a shown header cell can still carry:

- A single plain word or a name, inside a header row that is accepted. A header cell that holds a surname or a city cannot be told from a label by shape.
- Up to four digits.
- An email spelled without `@` (`asha dot rao at example`).
- A PAN-like shape with a fourth letter that is no holder type and its digits typed apart (`ABCDE 12 34 F`). The PAN shape with its digits together, and a PAN as issued however it is spaced, are hidden.
- An IFSC after a word in the same cell, unless it brings the cell over four digits. The IFSC pattern must be the whole cell, so that day-bucket headers such as `overdue_0_30_days`, `bucket_31_60_days` and `dpd_0_30` are shown.

Since slice 3a-1 the PII text scanner also reads every header cell that passed the cell rule, before the cell is used as a name anywhere, lineage included. It reads the cell as typed and again with `_`, dots and brackets turned into spaces. A cell in which it finds a pattern-class ID (a PAN, a checksum-valid Aadhaar, a mobile, an email, an IFSC, an account number after a cue such as `a/c`) is named `column_007` style, counted with the unsafe headers, and listed in the detail of STR-008 as `pii_pattern_positions`. Its lineage event says `renamed_because: pii_pattern`. That closes the third limit above as far as patterns go: an IFSC after a word in the same cell is hidden now.

Fix round 1 added three more readings of a header cell. With every space, separator and zero-width character taken out, so a PAN typed one character apart is a PAN again. With the words `at` and `dot` read as `@` and `.`, so `ravi at example dot com` is an email. And by its words: a cell with three or more one-character words (`K R S`, `R K S Iyer`), or with five or more number words (`nine eight seven six five`), is hidden whatever it spells.

What remains after the scan, stated plainly: a personal name used as a header, with or without a year after it (`ravi_kumar_1985`, a two-word or a three-word name). It reads like any other words, and nothing here can tell `ravi_kumar` from `branch_manager`. A header of two or more capitalised words with no word of the role dictionary among them is this known residual. The engine does not try to detect it. Also a surname or a city, up to four digits, and a PAN-like shape whose fourth letter is no holder type with its digits typed apart. None of these is a pattern, so no scanner finds them. The row rule above is what stands against a whole row of names.

Known limits of the row rule:

- A file with no header row and no value that repeats down a column is judged by the word share alone: 60% under 10 data rows, 35% from 10 rows on. A first record in which that share of the cells are whole dictionary phrases passes it. Its cells still go through the cell rule one by one.
- The cell rule costs some real headers. `dpd_30_60_90` has six digits and is shown as `column_NNN`. The column is still profiled. It gets no role suggestion.
- Stated plainly: a file with no header row can still be taken as having one when its first record has at least 35% of its cells made only of role-dictionary words (for example `Home Loan`, `Closed`, `No`) and none of those values recurs in its own column within the next 1,000 rows, or when the file has exactly 10 to 12 data rows. In that case that record is shown as column names in `profile.json`, `columns.json` and `lineage.jsonl`. Ordinary customer data repeats its statuses, products and yes or no values, so it is refused. Since slice 3a-1 every cell of such a record that holds a pattern-class ID is hidden by the header scan. A cell that is a plain name is still shown.
- The recurrence test compares exact values after trimming and case folding. A value written slightly differently further down (`Closed.` against `Closed`) is not seen as a repeat. Placeholder headers are neutral, so a record made mostly of placeholder-like strings needs only a few dictionary words.

### Dates, numbers and roles

- Dates are read day first, in the formats listed in `config/parsing/parsing.yaml`. `dates.day_first` in that file is not a switch: the engine refuses the config unless it is `true`. A numeric date whose day and month are both 12 or less is read only when another cell of the column proves day first. Otherwise it is counted as ambiguous and left alone.
- A grouping comma counts only when the whole cell matches the Indian or Western grouping pattern. A cell with a leading zero is not a number.
- Role suggestions come from `config/dictionary/loan_tape.yaml`, with a score and a band: high, medium or low. Only the high band is meant for checks. Nothing is confirmed by the engine.

## Checks

The check step runs after the profile. It changes no cell. It writes `findings.json` and puts `quality_flags` into `columns.json`: for each column, the ids of the checks that found a failure in it.

`run_checks(frame, columns, config, run_inputs, stage, report=...)` in `prepgate_engine/checks/` is the same code as a plain function. `stage` is `inspect`, `before` or `after`. Inspect calls it once. Apply calls it before and after standardise. A column that standardise has typed is read as it is.

### The catalogue

`config/checks/checks.yaml` holds 42 entries, and all 42 have code. The 8 that use the PII patterns (UNQ-003 and VAL-020 to VAL-026) were built in slice 3a-1. They are marked `slice: 3a` in the catalogue and in code.

The engine holds the catalogue against its code before any file is read. It stops with `CHECK_CATALOGUE_MISMATCH` when an entry has no code, a check in code has no entry, or an entry's `slice` is not the slice its code names. It stops with `CONFIG_VALUE_INVALID` when a check's `params` are not exactly the settings its code declares. This is how "every check in config runs" is enforced.

| Family | Ids | What is counted |
|---|---|---|
| Structure | STR-001 to STR-008 | Blank, duplicate and unsafe headers, empty columns, total rows, title rows and merged cells, other sheets, ragged CSV records |
| Completeness | CMP-001 to CMP-003 | Missing cells, null markers, missing cells of the outcome |
| Uniqueness | UNQ-001 to UNQ-003 | Whole rows equal to an earlier row, loan ids that repeat an earlier one, a mobile number under more than one customer id |
| Validity | VAL-001 to VAL-005, VAL-010 to VAL-013, VAL-020 to VAL-026, VAL-030 | Type conformance, date and number parsing, mixed and ambiguous date formats, rate, tenure, DPD and outstanding in range, the formats of PAN, Aadhaar, mobile, email, IFSC, bank account and PIN code, the outcome's classes |
| Consistency | CON-001 to CON-003 | Sanction after disbursal, disbursal not before maturity, disbursed above sanctioned |
| Excel damage | EXD-001 to EXD-004 | IDs in scientific notation, lost leading zeros, 15-digit truncation, grouping commas stored as text |
| Outliers | OUT-001 | Amounts far from the median on the log scale |
| Timeliness | TIM-001 to TIM-003 | Latest date against the as-of date, dates after it, empty months |

Starting values the owner accepted (spec row A13), each one line in the YAML: same-day sanction and disbursal passes, disbursal must be strictly before maturity, a rate column with every value at 1 or below is flagged as a possible fraction, the latest date may trail the as-of date by 45 days, outlier strength 3.5, 20 row numbers per finding, lost-zero share 90%. Null markers are the spec's four, in `config/parsing/parsing.yaml`.

### Denominators

- Every row and cell count leaves out the rows flagged as totals (see "Total rows are left out of the counts"). "Data rows" below means the data rows that are left.
- Completeness checks count over all data rows.
- Validity checks count over non-missing cells, so a missing cell is not counted twice.
- Domain checks (rate, tenure, DPD, outstanding) count over cells that parsed. A cell that does not parse belongs to VAL-002 or VAL-003.
- Consistency checks count over rows where both sides parsed.
- File-level checks (STR-005, STR-006, STR-008, VAL-030, TIM-001) have a denominator of 1 and a pass share of 1 or 0.
- STR-001 to STR-003 count columns, out of the columns the header names.
- `pass_share = 1 - count / denominator`, rounded to 6 places. Count and denominator are always stored.

### Total rows are left out of the counts

Spec decision D29. A total row is not a loan record. Counted like one, its blank cells were missing values, its label failed the type check of the id column and its sum was an amount outlier.

- A row that ingest flags as a total row is left out of every row-level and cell-level check: out of the count, out of the denominator and out of `sample_rows`. A statistic a check works out inside its pass (a median, a usual length, a latest date, the outcome's classes) leaves it out too.
- STR-004 still reports the total rows, with their row numbers, out of all data rows.
- Checks about the file or its columns read every row, as before: headers (STR-001, STR-002, STR-008), empty columns (STR-003), title rows and other sheets (STR-005, STR-006). A column that only a total row fills is not an empty column.
- STR-007 counts records, so a total record with the wrong number of fields is left out of it.
- `findings.json` says it once, at the top level: `"total_rows_left_out": {"count": 1, "source_rows": [2002]}`. With no total row the count is 0 and the list is empty. `rows.data_rows` stays the number of rows in the dataset, total rows included. The writer refuses a file in which any check but STR-004 names a row that was left out.
- The rows stay in the dataset. Nothing is dropped, so there is no transform and no lineage event.
- `schema_version` of `findings.json` is `1.1`. What changed from `1.0`: the top-level key `total_rows_left_out` was added, and the counts, denominators and `sample_rows` of every check but STR-004 no longer hold a total row. Nothing was removed or renamed. The check catalogue `config/checks/checks.yaml` is version 0.1.1 for the same reason.
- The profile is not changed: the counts in `profile.json` still cover all data rows, total rows included. A column's missing count there can be higher than its CMP-001 count by the number of total rows.
- Detection is a heuristic (a total keyword in a cell, or a sparse row at the foot whose amount is the sum of the column above it). Only a flagged row is left out. A total row the rule misses is counted as a loan record, and a loan record is left out only if the rule takes it for a total row. STR-004 lists every row that was left out, so a person can check.

### What a finding holds

`check_id`, `name`, `dimension`, `family`, `severity`, `unit`, `status`, `reason`, `column`, `columns`, `positions`, `role`, `roles`, `role_basis`, `count`, `denominator`, `pass_share`, `sample_rows`, `sample_rows_truncated`, `detail`.

- `status` is `ok`, `not_run` or `not_evaluable`. The last two come with a reason code from a fixed list: `not_built`, `role_not_mapped`, `outcome_not_named`, `as_of_missing`, `nothing_to_examine`, `type_not_settled`, `no_usual_length`, `spread_not_measurable`. Two reasons go with `ok`: `withheld_not_cleared`, when the check counted and a statistic of a column that is not cleared was left out, and `withheld_too_few_cells`, the same for a cleared column with fewer than 100 dates.
- Every check of the catalogue appears at least once, also when it did not run.
- Order: the catalogue's order, then column position. The file has no run id and no clock time. The same file and config give the same bytes, on any number of threads.
- `sample_rows` are source rows: counted from 1, title rows and the header included, as a spreadsheet shows them. The lowest 20 are kept. `sample_rows: 0` in the YAML turns them off.
- A column is named by its safe name from the ingest report. The writer holds every name in a finding against the names of the frame, which ingest made.
- `detail` holds whole numbers, yes or no, lists of positions and role ids. The writer refuses a finding that holds any other text, a decimal number, an unknown key or a column name the frame does not have. A check that tried to write a cell value would stop the run with `FINDINGS_SHAPE_INVALID`.

Three checks work out a statistic of a column: OUT-001 (median and spread), TIM-001 (latest date and lag) and TIM-003 (which months are empty, and how many months lie between the first and the last date). For a column that is not cleared their findings hold counts only, and TIM-003 writes the count of empty months, no denominator and no pass share, with the reason `withheld_not_cleared`. For a column PII detection cleared, with 100 values or more, they add whole numbers to `detail`: OUT-001 `median_amount_rounded` and `log_spread_thousandths`, each of 2 significant figures. TIM-001 `latest_yyyymm` and `lag_months`, the latest month and the lag in whole months, never the day (only when every column it reads is cleared and holds 100 dates). TIM-003 the denominator, the pass share, the window (`window_from_yyyymm`, `window_to_yyyymm`) and `empty_months_yyyymm` (the first 120). A cleared column with fewer values gets none of these.

TIM-003 counts and lists empty months only inside the month window from the 5th to the 95th percentile of the column's dates, the same two months the profile shows for a cleared column. Counted over the whole span, a few birth dates in a loan-date column stretched the span back by decades, and the months missing from the list were those borrowers' birth months. The count, the denominator and the list use the same window, for a cleared column and for one that is not. What this costs: a gap in the first or the last 5% of the dates is not counted. The generator's manifest counts over the whole span, so the two agree only where no month before the p05 month or after the p95 month is empty.

`findings.json` also holds a `coverage` block. A check that goes by role says `not_run` only when no column at all holds its roles. A column with no role, or with a role no check lists, would leave no trace. The block gives, for every column, its safe name, its position and the number of role-bound checks that examined it, and it lists the columns examined by none.

What a finding does reveal, by decision: VAL-010 says yes or no to "every rate is at 1 or below" (spec row A13). VAL-030 says whether the outcome has fewer, exactly or more than two classes. A row number says one thing about one row: that it fails this check.

### Roles for the checks

A role-based check needs to know which column is the loan id, the sanction date and so on.

- `--columns reviewed.json` gives confirmed roles. The file is the `columns.json` that Inspect wrote, with `role` filled in for the columns a person confirmed. This slice reads `role` only. The other fields are for the masking slice.
- `"role": "none"` says the column has no role. The engine's suggestion for it is not used, and its findings show `role_basis: confirmed` with no role. `null`, or no `role` key, confirms nothing: a high-band suggestion is still used.
- A check uses the confirmed role when there is one. Otherwise it uses the engine's suggestion, when its band is `high` (`matching.min_band_for_checks` in the dictionary). Otherwise it reports `not_run`, `role_not_mapped`, with the missing roles in `detail`.
- `role_basis` says which: `confirmed`, `suggested`, `detected`, or `run_input` for the two outcome checks. A finding on two columns takes the weakest basis. `detected` is for the ID format checks only: the column has no role, and PII detection tagged it with the class of the check's role.
- A confirmed role takes the role away from a column that was only suggested for it, when one column may hold it.
- The outcome column is the one named in the run inputs. The engine never picks one. In Inspect a role of `outcome` in the file changes nothing. Apply gives the named outcome column the `outcome` role, confirmed (spec D61 as amended), and refuses a file that gives that role to another column.
- Applying the reviewed roles (`apply_reviewed_roles`) does more than set `role`. It also sets `protected`, `leakage_suspect` and `leakage_basis` in `columns.json` from the confirmed role, and clears them for a role of `none`. A leakage flag that came from a header keyword stays. DPD, asset classification and last payment date are leakage suspects when the outcome's meaning is `defaulted`.
- A file that is not valid is refused before the run begins, with `REVIEWED_COLUMNS_INVALID`: not JSON, a key that `columns.json` does not have, a role that is not in the dictionary, one single-column role given to two columns. A column that is not in the input file is refused with `REVIEWED_COLUMN_NOT_FOUND`, and nothing is stored. The file's content is never logged.
- Apply takes `--columns` too. There the file carries the masking choices as well. See "Apply".

### Which columns a check covers

- `all_columns`: every column the header names. A long CSV record keeps its extra fields in extra unnamed columns (spec decision D23). Those columns get no per-column finding. STR-007 counts the records, and whole-row duplicates (UNQ-001) compare them.
- `types`: columns whose inferred type, or whose role's expected type, is listed. One rule on top: a column whose role expects something other than a number is never picked as a number, whatever was inferred. A PIN code is inferred as a whole number, and no number check runs on it.
- `roles`: the columns that hold the roles. TIM-001 gives one finding for its roles together.
- VAL-001 holds a column against its role's expected type, else its inferred type. A number column takes any number the engine reads. A category or text column has no cell test and passes. A mixed column is `not_evaluable`.
- VAL-001 also runs on id columns, where it counts cells that are not written like an id. The same cells can fail an id format check (VAL-020 to VAL-026), and on date and number columns VAL-001 counts what VAL-002 and VAL-003 count. The readiness slice must not weight VAL-001 together with VAL-002, VAL-003 or an id format check for the same column.

### Notes on single checks

- Dates are read day first, the Indian default. A numeric date such as 05/06/2026 is read as 5 June here even where standardise would leave the cell alone. VAL-005 counts every numeric date of a column whose order is in doubt: it holds cells readable only as month first, or no cell with a day above 12.
- A two-digit birth year that lands after the as-of date is read a century earlier. A four-digit year is what the file says, and TIM-002 counts it when it is in the future.
- EXD-001 counts text such as `4.12346E+11`, and in XLSX an all-digit id cell of 12 or more digits that is stored as a number. `detail` splits the two. The cell is never rewritten.
- EXD-002 needs a column where 90% of the cells share one length. Without one it is `not_evaluable`.
- EXD-003 always counts a zero tail in a cell of 17 or more digits. A 16-digit cell counts only when 30% or more of the column's 16-digit cells end in zero, because one real 16-digit number in ten does.
- OUT-001 needs 30 positive amounts and a spread above zero. Otherwise it is `not_evaluable`.
- Title rows are left out at ingest and total rows stay (spec decision D16). STR-005 and STR-004 report them from the ingest report. Their rules are in `config/ingest/ingest.yaml`, not in the check catalogue. The other row and cell checks leave the total rows out (spec decision D29).

### ID formats and the shared mobile

- VAL-020 to VAL-026 use the whole-cell patterns of `config/pii/recognisers.yaml`, the same ones detection uses. A cell detection calls valid is a cell these checks pass.
- VAL-021 asks for 12 digits, solid or grouped 4-4-4, a first digit of 2 to 9 and a correct Verhoeff check digit. A cell in scientific notation fails it and also counts for EXD-001.
- VAL-025 passes 9 to 18 digits with at most one space or hyphen between two digits. A spaced account is the same account. This is the generator's definition too.
- UNQ-003 counts rows whose mobile, reduced to its ten digits, sits under more than one customer id. Its denominator is rows with a valid mobile and a customer id: only those rows can be asked the question. This is the generator's definition too.
- All eight follow detection. Each runs on the column that holds its role, and also on a column with no role that detection tagged with the role's class. On the demo workbook the PAN header gives only a medium-band role, so VAL-020 used not to run there. The finding says `role_basis: detected` and `role: null`.
- On the generator's defect tape and demo tape all eight equal the manifest in count, denominator and failing rows. On the demo workbook they do so with the engine's own roles and detection, no reviewed file.

### Limits of the checks

- Excel error cells such as `#N/A` cannot be counted. The reader returns them as empty, so they count as missing cells. There is no separate count.
- Lost leading zeros and truncation cannot be proven from one cell. EXD-002, EXD-003, STR-004 and OUT-001 are heuristics. CI holds them to recall and precision floors against the generator's manifest (`manifest_comparison` in the YAML). Every other check must equal the manifest in count, denominator and failing rows.
- EXD-003 finds 16-digit truncation only where a column shows it: 30% or more of its 16-digit cells end in zero. A few truncated cells among many clean ones cannot be told from chance and are not counted. From generator 0.1.1 on, the synthetic tapes plant the damage the way Excel does it, a whole column at a time, and the check meets its floors: recall 1.0 and precision 1.0 on the defect tape (248 cells) and on the demo tape (13,184 cells), as measured on generator 0.1.2.
- A column with a hidden header gets no role from a suggestion, so no role-based check runs on it unless a reviewed file gives it a role.
- Whole-row duplicates are found by hashing each row first and comparing only rows that share a hash. A file where most rows are copies of each other is compared whole, and uses about as much extra memory as the file's text.
- Whole-row duplicates (UNQ-001) are never found on a tape that carries a running serial number column. Every row then differs in that column. The loan key check (UNQ-002) still finds the repeated loan.
- The checks do not read number formats, formulas or cell colours. They see what ingest put in the frame.

Measured on an Apple M4 with the synthetic demo files, slice 3a-1, PII detection and all 42 checks running: Inspect of the 100,000-row, 42-column CSV takes 4.0 s on ten threads and peaks at 0.68 GB. On two threads (`POLARS_MAX_THREADS=2`) it takes 7.2 s and peaks at 0.58 GB. It was 4.8 s and 0.54 GB on two threads before detection, so detection adds 2.4 s. Before detection, on all threads: 2.8 s and 0.63 GB (2.4 s and 0.61 GB before the checks). Inspect of the 20,000-row workbook takes 2.0 s and peaks at 0.37 GB. The checks are read back eight columns at a time, so their working columns for the whole file are never in memory together. Slice 3a-2, fix round 1: the scan copy of each cell (see Apply, the residual scan) brings Inspect on two threads to about 8.3 s, detection to about 4.7 s.

### Limits

| Limit | Value | Where |
|---|---|---|
| File size | 50 MB | Checked from the storage adapter before any byte is read, and again by a bounded read |
| Data rows | 500,000 | CSV: in the pre-scan, before Polars parses. XLSX: from the size the sheet declares, then from a scan of the sheet's cells, then from the reader's grid |
| Columns | 1,000 | Same places |
| Cells | 25,000,000 for CSV, 10,000,000 for XLSX | The grid the engine builds: rows times columns, blank cells included. Same places |
| Unpacked XLSX size | 512 MB | From the zip directory, before any part is read |
| Shared strings | 5,000,000 items and 128 MB unpacked | A streamed count, before the reader opens the workbook |
| Text of one sheet | 128 MB written out | Text taken from shared strings: in the scan. All text, numbers included: while the grid is built |
| Merged ranges | 100,000 | In the scan |
| `workbook.xml`, its relationships, `styles.xml` | 8 MB each | From the zip directory |
| Members of the XLSX zip file | 10,000 | Counted in the bytes, before any zip reader lists the directory |

The cell caps and the XLSX caps are starting values, owner to confirm. They are in `config/ingest/ingest.yaml`.

A 42-column tape reaches 50 MB at about 130,000 rows, so the row cap only binds for narrow files. The cell cap binds first for a wide one: 10,000,000 cells is 238,000 rows of 42 columns.

### XLSX guards

The reader builds a dense grid from the first used cell to the last, keeps every shared string in memory, and copies a shared string into every cell that uses it. So a small file can ask for a great deal of memory. Three such files, each measured before and after the guards:

| File | Size | Peak before | Now |
|---|---|---|---|
| One cell at column XFD, row 8,000 | 1.6 KB | 4.0 GB | Refused, `TOO_MANY_COLUMNS`, 66 MB |
| 1,000 MB of empty shared-string items | 5.6 MB | 4.5 GB | Refused, `WORKBOOK_UNPACKED_TOO_LARGE`, 75 MB |
| One 100,000 character shared string in 10,000 cells | 32 KB | 4.4 GB | Refused, `WORKBOOK_TEXT_TOO_LARGE`, 66 MB |

How the guards work (`ingest/xlsx_guard.py`):

- They run before the reader opens the workbook. The zip directory is checked. The parts the reader loads are then streamed in chunks of 1 MB and counted with regular expressions on bytes. No XML parser is used, and no part is held in memory.
- The sheet scan finds the highest row and column of any cell with a value, the cell count, the merged ranges and the text taken from shared strings. It does not trust `<dimension>`. A cell with no reference is placed the way the reader places it. A reference, a tag or a value cut by a chunk boundary is read whole.
- They fail closed. A sheet written the usual way takes a fast path. Any other form (no references, single quotes, a namespace prefix) is walked tag by tag. A cell tag neither path can read is refused with `WORKBOOK_UNREADABLE`.
- A zip file with more than 10,000 members is refused. Listing 450,000 empty members cost 0.95 GB before this cap.
- A zip file that two readers could read differently is refused: two parts with one name in any letter case, a part that unpacks to more bytes than the directory states, an encrypted part, a part that is not UTF-8.

Measured worst case under the caps, on an Apple M4: a 30 MB workbook of 9.8 million cells of 13-character text in 1,000 columns, with 5,000,000 shared-string items, peaks at 1.85 GB in Inspect and takes 19 s. Ten million cells of numbers peak at 1.54 GB. A 50 MB CSV of 25 million cells peaks at 0.92 GB. No measured file was at every cap at once. Adding the parts that file left small (8 MB of styles, 8 MB of sheet list, 100,000 merged ranges, a full 50 MB file) gives about 2.3 GB by arithmetic, under the 3 GB target.

The guards bound memory for files that follow the rules above. They are not a sandbox. **The demo host must run the engine with a container memory limit** (4 GB fits the numbers here), so that a file nobody thought of ends one run and not the host.

Measured on an Apple M4 with the synthetic demo files, median of five runs: Inspect of the 100,000-row, 42-column CSV takes 2.4 s and peaks at 0.61 GB, the same as before the guards (it was 3.4 s on two threads when the slice was built). Inspect of the 20,000-row workbook takes 1.6 s and peaks at 0.35 GB. It took 1.1 s before the guards: they add 0.07 s for the workbook parts and 0.37 s for the scan of 800,000 cells.

A refused file stores nothing: no lineage file, no profile, no columns file and no manifest. The refusal code is on standard output and in the log. Any other failure leaves `lineage.jsonl` with a `step_failed` event and no manifest.

## PII detection

The `detect_pii` step runs after ingest and before the profile. It changes no cell. It decides, for every column, one PII class or none, a suggested masking action, and whether the column is safe to show. Masking itself is the `mask` step of the Apply phase.

Detection uses our own patterns and validators only (spec decision D8). No language model, no network, no new run-time package. Patterns, thresholds and hint words are in `config/pii/recognisers.yaml`.

### Two levels

- Level A, every cell, in Polars. Each column is counted against every pattern: whole-cell matches, validated matches, damaged shapes, and matches anywhere inside the cell. Shape counts for names, addresses, PIN codes and gender words are made in the same pass. No cell passes through Python.
- Level B, candidate cells only, in Python. For a free-text column, and for a text column with pattern hits that got no class, Polars marks the cells in which any pattern occurs. Only those cells go through the text scanner, which returns spans (start, end, class). The spans are kept in memory for the masking step and are never written. `columns.json` holds their counts.

Every pattern must compile in Rust regex and in Python `re` and match the same text in both. `{B}` in a pattern is an ASCII word boundary in both engines. With a plain `\b` the two disagree beside Tamil or Devanagari text: Rust misses a mobile number glued to it. A test holds the two engines together on such text.

### What is detected, and how

| Class | How | Suggested action |
|---|---|---|
| PAN | Ten characters with a holder-type fourth letter. A header hint and 20% of cells of the shape, or 90% of cells with no hint | token |
| Aadhaar | 12 digits, first digit 2 to 9, solid or 4-4-4, Verhoeff. With a header hint the checksum is not needed for the tag. With no hint: 95% of 12-digit cells passing is Aadhaar, 25% or fewer is a look-alike (one random number in ten passes) | token |
| Mobile | Ten digits from 6 to 9, with or without `+91`, `(+91)`, `91` or `0`, solid or grouped. With no hint, three of the leading digits 6 to 9 must each lead 5% of cells: a serial run of ids does not | token |
| Email | One `@`, a dotted domain | token |
| IFSC | Four letters, a zero, six letters or digits. Shape only, no bank code list | partial |
| Bank account | 9 to 18 digits under an account header, or under a meaningless header within two columns of an IFSC column. Inside free text only after a cue such as `a/c` | token |
| Name | A header hint (`name`, `borrower`, `nominee`, `manager` and so on) and name-shaped cells. Under a meaningless header: long, varied, two to four words, and marked for review | token |
| Address | A header hint, or cells that read like addresses (four or more words, digits, an address word or a PIN) | redact |
| Free text | A header hint, or long multi-word cells. Never cleared. Flagged `may_hold_names` | replace found IDs in place (D15) |
| Mixed | A text column with no class in which the scanner finds IDs | replace found IDs in place |
| Quasi-identifiers | Date of birth, PIN code, gender: by header, or by values alone (dates mostly 15 or more years old, six-digit cells, gender words). The value rules hold whatever the header or the role says: birth dates under `disbursement_date` are birth dates. Flag only, never cleared (D21) | keep |

- One class per column. A header hint wins. `BorrowerEmail` is an email, not a name.
- A block word stops a hint: `pan_verified_flag`, `Loan A/c No`, `branch_name`, `Employer`. It also stops a tag that rests on values alone: ten-digit numbers under `Customer ID` are not tagged as mobiles.
- A cell in a PII column that does not validate still belongs to that column (D17). The whole column has the class. Damaged cells are counted in `pii_stats` (`cells_damaged`: scientific notation, a `.0` suffix, and in XLSX every cell stored as a number). Nothing is repaired.
- Protected attributes (gender, religion, caste, marital status) keep their `protected` flag from the role dictionary. Gender found by its values alone is flagged too. So is a column whose header holds a protected word (`is_female`, `minority_flag`, `disability`, `hindu`, `caste_cat`). It gets the flag `protected_header` and is never cleared. The core list of these words is fixed in code. `clearing.protected_header_words` can add words and cannot take one away.
- A PAN typed with spaces or hyphens inside it counts as a damaged PAN cell in a structured column, so a column of them is tagged. VAL-020 still fails those cells.
- A cell longer than 2,000 characters, or with more than 20 `@`, is not scanned span by span (`text_scan.max_cell_chars`, `max_at_signs_per_cell`). It is counted in `cells_too_long_to_scan`, and the column's suggested action becomes redact. One cell's cost is bounded that way: 100 cells of 1 MB of `a@` took 46 seconds before.
- An email span runs back to the white space before its token, however long the local part is and whatever characters it holds.
- `needs_review` marks a decision a person should look at: a tag from values alone, a header hint the values do not bear out, a typed column with a stray cell that looks like an ID, a text column with no class whose cells read like names (`name_like_shape`), a column of 9 to 18 digit numbers with no class (`account_like_digits`), a hinted ID column with damaged cells.

### The clearing rule

Fail closed, and show less. A header can lie and no pattern can prove that content is safe. So only a column with a known quantity role is cleared, and what a cleared column shows is coarse (see "What the profile shows"). A column is cleared only when every one of these holds:

- It has no PII class, is no quasi-identifier, no free text, no look-alike, and its header names no PII class.
- It has a role, confirmed by a person in the reviewed file or suggested in the high band, and the role is on the allow-list `clearing.clearable_roles`: amounts, rate, tenure and DPD of the loan, dates of the loan, the settlement flag, product, asset classification and collection status. No role, no clearing, for every type (`role_unknown`). A role that expects an id, a PII role and a protected attribute can never be on the list: the engine refuses such a config. Borrower facts (income, bureau score, occupation) and places (branch, state) are not clearable in v0.1 (spec decision D27).
- Its inferred type is date, amount, integer, decimal, boolean, category or code.
- No cell of it matches a PII pattern. The tolerance is 0 and fixed in code.
- No cell of it has 10 or more digits once everything that is not a digit is taken out (`long_digit_run`). A mobile written `9,87,65,01,234` or `INR9876501234` reads as an amount and matches no pattern as typed. The PII patterns are run on that digits-only form too.
- Fewer than 2% of its cells are dates older than 15 years before the as-of date (`old_dates`). An 8-digit cell that reads as such a day, `YYYYMMDD` or `DDMMYYYY`, counts as one. So 2% of birth dates inside a loan-date column keep it hidden.
- It is not a number column whose values are nearly all different (distinct share 0.5 or more) and nearly all of one length (0.9 or more): those are ids, whatever the role says (`id_like_numbers`).
- Its header holds no protected word, and its role is not a protected attribute (`protected_attribute`).
- For a category or a code: at most 50 distinct values and 5% of the rows.

The digits-only look is made only for the columns nothing else objects to. A column that did not get that look is never cleared.

What this costs, stated plainly. An amount column with values of a crore or more written with paise has 10 digits and stays hidden. So does a column of time stamps, and a small file's amount column where nearly every amount is different and has the same number of digits. A legacy book with 2% of loans older than 15 years keeps its sanction date hidden. A flag column written `T` and `F` reads as gender words and is sent for review as a possible gender column (spec decision D28). Each of these is hidden, not shown.

Limits in code, which config cannot move: the pattern tolerance is 0. The clearable types cannot include text, free text, mixed or id. The role list cannot be empty and the band is high. The age for an old date cannot go above 15 years, its share not above 2%, the digit run not above 10, the two id ratios not above 0.5 and 0.9, the cell floor for statistics not under 100, the cell cap for scanning not above 10,000 characters. A file past a limit is refused with `CONFIG_VALUE_INVALID`. Each text pattern is also run, when the config is loaded, over strings built to make a backtracking pattern slow, up to the longest cell that is scanned. A pattern that takes more than a quarter of a second on one of them is refused. This is a test against known bad shapes, not a proof.

`pii_cleared` decides only what the profile and three checks may show. It is not proof that a column is safe, and the masking step must not read it that way. `pii_basis` records why, for every column, cleared or not.

### Lineage

One event per column, with the column's safe name: `pii_tag`, `pii_quasi`, `pii_lookalike`, `pii_cleared` or `pii_not_cleared`. Parameters are the class, the basis, the flags, the suggested action and the counts of `pii_stats`. Then one `pii_summary` with the column counts, the scanner name and the recognisers version. No parameter is taken from a cell.

### Limits

- Names and addresses inside free text are not detected. With the in-place default a name inside a remark stays.
- GSTIN, UPI ids and landlines are not detected in v0.1. A GSTIN embeds a PAN, and that PAN is not masked.
- A bare account number inside text, with no cue before it, is not detected.
- A PAN typed with spaces inside it is missed inside text (it is found in a structured column). Digits in other scripts or in words are missed.
- A 12-digit number that passes Verhoeff by chance, and a 10-digit reference starting 6 to 9, are taken for an Aadhaar and a mobile inside text. Recall comes first.
- A name column under a header that says nothing is found only when its names are varied. A column of person names under a header with words the hint list does not know is not tagged. It is not cleared either, unless it is a low-cardinality category under a known role.
- An organisation name cannot be told from a person name by shape.
- The hint and block lists were extended while reading the synthetic corpus headers. Name recall on the generator's corpus is by construction: names are found by header hint, 43 of 44 on the `ci` set, because the hint list was written beside those headers. The honest picture is the security reviewer's own set of headers, measured before fix round 1 and not again since: 64% of 94 PII columns tagged, name recall 15 of 26, and 0 cleared. Fix round 1 added `customer`, `client`, `beneficiary` and `payee` as name hints and reads `a c` as account. An untagged column is hidden, not shown: what a missed tag costs is masking in Apply, not a value on screen.
- A cell over the scan cap is not scanned for IDs. The column is suggested for redaction, and a person can choose otherwise.

### The gate

`prepgate-engine gate --bundle <out folder> --manifest <file>.manifest.json --config ../config` compares a finished Inspect bundle with the generator's manifest and writes `pii_gate_report.json` into the bundle (or to `--report`). Give `--bundle` and `--manifest` several times, with `--report`, to pool a set. `--require-evidence` also fails the gate when too little was planted. Exit 0 when every gated number meets its threshold, 1 otherwise. `run` never reads a manifest.

- Thresholds are in `config/pii/gate.yaml`: recall 0.99 for pattern classes (cells of structured columns, the columns themselves, and spans inside text), 0.95 for name and address columns, precision 0.95 per class for columns and for cells and spans pooled.
- "Found" means the column or the span would be masked under any PII class. A column or span found under another class counts as found, and is listed in `label_errors` with both classes.
- A span is found only when one detected span covers all of it. A partial cover is a miss.
- Free-text precision is reported on its own (`text_only` in the report and on standard output) and gated only in the pooled row. Pooling makes the precision threshold weak for free text: thousands of cells of structured columns drown a few hundred spans. Aadhaar text-only precision is 0.82 on the `ci` set and 0.28 on the demo tape (40 of 140 marks, 0.2857, rounded down as `./prepgate proof` does; measured 27 Dec 2026), where the pooled figure is 0.998 and 0.999.
- Columns the generator marks `undecidable` and items it marks `gated: false` are reported, not gated.
- The gate also fails when a column the manifest marks as PII, a quasi-identifier or free text is cleared.
- The gate reads the synthetic data file beside the manifest once more, to place the spans. Inspect writes span counts, never positions. The gate first holds its own counts against the bundle's.
- The report holds counts, class names and reason codes. No run id and no clock time. No text of a manifest reaches it: a class that is not a class of `recognisers.yaml`, and a look-alike kind or item name that `gate.yaml` does not list under `vocabulary`, is written `unknown`. A file is named by its SHA-256.
- `--report` must point inside a bundle folder or beside one.

## Apply

`run --phase apply` reads the raw file again and writes the cleaned, masked dataset. Steps, in order: `ingest`, `detect_pii`, `review`, `check_before`, `standardise`, `check_after`, `mask`, `export`, `score` (see "Readiness"), `raw_file` (see "Raw file retention") and `pack` (see "Evidence pack"). The manifest is written after the pack and covers it.

What Apply adds to the bundle:

| File | Holds |
|---|---|
| `dataset.parquet` | The cleaned, masked data. Every column is text. No column statistics are written into the file |
| `columns.json` | Final. It replaces the draft of Inspect: masking action and its source, keep reason, the fixes applied, what each column was masked as (`masked_as`), counts of what the mask step did, the date format a column was rewritten to and the cells left unparsed |
| `masked.csv` or `masked.xlsx` | The masked export in the upload's format. CSV: the upload's delimiter and line ending, UTF-8, no BOM. XLSX: one sheet, every cell written as text |
| `findings_before.json`, `findings_after.json` | The check catalogue run before and after the safe fixes, both before masking. The score before and after reads them |
| `scores.json` | Readiness per use case: verdict, gates, score before and after, warnings, cannot-tell list. See "Readiness" |
| `evidence_pack.pdf` | The evidence pack. See "Evidence pack" |

What `columns.json` holds per column after Apply, beyond the fields of Inspect:

- `type` stays the type Inspect inferred, before any fix or mask. A token column still says `id` or `text`. Every column of `dataset.parquet` is text.
- `masked_as`: `token`, `partial`, `redacted`, `dropped`, `text_replaced`, `none`, or `cells_redacted` when the residual scan redacted some cells (the count is `mask_stats.cells_redacted`).
- `mask_stats`: counts only. `cells_stored_as_number` is the cells a workbook stored as numbers (0 for a CSV file). A 12-digit Aadhaar stored as a number is read whole, so it validates and gets a plain token, not an INVALID one.
- `date_format` (`YYYY-MM-DD`) and `cells_unparsed` when the date fix examined the column: the cells not in that format afterwards, because they are no date or reading them would need a guess.
- `inspect_fingerprint`: see below.

### The reviewed file

`--columns` takes the `columns.json` Inspect wrote, edited by a person. Apply reads six fields per column. With no `--columns`, every column gets its default. In the local demo the engine server writes this file from the review screen (`PUT /runs/<run_id>/review`, see "Run the local server").

Every column of the file carries `inspect_fingerprint`: SHA-256 over the upload's SHA-256 and the hash of every config file. A reviewed file without it, or with another one, is refused with `REVIEWED_FROM_OTHER_INSPECT` before anything is written. It is not the run id: two Inspects of one upload with one config write the same `columns.json` byte for byte, so a review of one fits the other.

- `role`: as in Inspect.
- `masking_action`: `token`, `partial`, `redact`, `drop`, `keep`, or `replace_found` for free text. Null means the default for the column's class.
- `keep_reason`: needed when a person sets `keep` on a column that has a class (PII, a quasi-identifier, free text), or on a column the engine could not classify (below). At most 200 characters, no control character. It is scanned with the PII text scanner, also in its scan copy (see the residual scan), and refused if it holds an ID, or ten digits in a row or the shape of a PAN once every run of characters other than ASCII letters and digits is taken out (slice 3b-1 fix round 1: also the invisible Hangul fillers, and Cyrillic or Greek letters that look Latin are read as Latin). It goes to lineage and to `columns.json`. The scanner finds pattern IDs. It does not find a name typed into a reason.
- `pii_class`: a person may set one of the eight masking classes (`pan`, `aadhaar`, `mobile`, `email`, `bank_account`, `ifsc`, `name`, `address`). The column is then masked as that class, with basis `confirmed`, also when detection cleared it. Anything else in this field is ignored and detection stands. Nobody can take a class away in the file.
- `pii_cleared`: `false` un-clears a column. `true` is ignored. Only detection clears.
- `description` (slice 3b-1, spec D39 and D60): optional text about the column. It is held to exactly the keep reason's rules, by the same function: trimmed, at most 200 characters, no control or format character, no ID, no banned word. A break is refused before anything is written, by the column's position: `DESCRIPTION_INVALID`, `DESCRIPTION_HAS_PII`, `DESCRIPTION_WORDING`. Empty or blank means none. Apply writes it to `columns.json` and to the column's `action_set` lineage event. It counts for the RAG gate `roles_or_descriptions`, and pack section 3 prints it under the column's name.

Fail closed:

- A PII column with no action, an action the engine does not know, or an action not offered for its class is masked with its class default. `action_source` says `fallback_default`.
- For a quasi-identifier or a column with no class, an action the engine cannot read means redact.
- When the engine is unsure, the export hides (spec decisions D34 and D35, owner to confirm). A `mixed` column, a text column the engine could not classify (`unclassified_text`, `name_like_shape`), any text column detection flagged for review with no class (header hint or not), and a column of digits shaped like bank accounts, flagged for review, whose role is not a known id and that detection did not rule a look-alike, are redacted by default, `action_source: default_unsure`. Another typed column flagged for review (an amount with a stray mobile, a loan number or a customer id) is left to the residual scan, which hides its hit cells one by one: redacting it whole would empty a core field. A `remarks` or `notes` header makes a column free text only when its values have the free-text shape too. A low-cardinality category with a known role keeps. A person can choose another action; `keep` then needs a reason. The two defaults are `unsure.mixed_action` and `unsure.unclassified_text_action` in `config/pii/masking.yaml`.
- `pii_cleared` is never read by the mask step. It decides what the profile may show. It is not proof that a column is safe.
- A quasi-identifier (date of birth, PIN code, gender) is flagged and kept by default (spec decision D21). That default needs no reason. A person who writes `keep` on it must give one.
- Only IFSC has a partial mask (`HDFC0******`). Partial on another class falls back to that class's default.

Detection in Apply runs with the roles Inspect worked with, and must give every column the class Inspect recorded. If it does not, the run stops with `APPLY_DETECTION_CHANGED`.

### Safe fixes

`config/standardise/safe_fixes.yaml` holds one switch per fix. The lists (null markers, date formats, currency marks, grouping patterns) come from `config/parsing/parsing.yaml` only. Columns stay text.

| Lineage operation | What it does | What it never does |
|---|---|---|
| `std_trim` | Removes white space, a zero-width space and a byte order mark at both ends of a cell, in every column. `cells_with_invisible_ends` counts the cells that had one of the last two | Touch inner spaces |
| `std_null` | A null marker or a blank cell becomes an empty cell | Fill a missing value. `0` and `N` are not markers |
| `std_date` | Rewrites a date as `YYYY-MM-DD`. Day and month as numbers are rewritten only when the column proves day first: a cell with a first number above 12, and no cell that reads month first only | Guess. `03/04/2026` with no proof stays. A two-digit year stays. A date with a time stays |
| `std_number` | Takes grouping commas (lakh or thousands), a currency mark and a plus sign out of a number. The digits stay text | Round. Remove a leading zero. Touch a bad grouping such as `12,5000`. Touch an ID (below) |
| `std_code` | One space between words and upper case, for a confirmed role that expects a code | Recode a value |

- Date, number and code fixes skip every column with a PII class (a date of birth excepted for dates), every column inferred as an id, and every column whose role expects something else. The number fix also skips a column whose header hints at a role that is not a number, in any band: an account number a spreadsheet wrote with commas is not repaired.
- The number fix also skips a column, even one typed amount, whose numbers are nearly all long runs of digits and nearly all different: by default 90% of them ten digits or more, and 90% distinct. That is an ID a spreadsheet grouped with commas. `std_number_skipped` records it with the counts. The thresholds are `number_skip_id_like` in `safe_fixes.yaml`.
- A currency mark sets the column's `unit` only when at least `unit_min_share` (0.5) of the column's numbers carry one. Under that the unit stays empty and `std_number` counts the marked cells.
- A date fix needs the type date, by inference or by a confirmed or high-band role. `std_date_skipped` records a date column where nothing could be rewritten without a guess.
- No role of today's dictionary expects a code and is not a PII class. So `std_code` changes no column until the dictionary gains one.
- `rows_affected` of every event is the number of cells that differ, counted from the column before and after the fix.
- A fix can make a pattern appear: `9,87,65,01,234` becomes ten digits that read as a mobile number. The residual scan of the mask step sees it.

### Tokens

`config/pii/masking.yaml` holds the scheme, the length, the class prefixes, the redact marker and the IFSC partial mask.

```
message = "prepgate/token/v1" 0x00 workspace id 0x00 class 0x00 normalised value (UTF-8)
token   = PREFIX "_" lower(base32(HMAC-SHA256(workspace key, message)))[0:12]
```

- Prefixes: `PAN`, `AAD`, `MOB`, `EML`, `ACC`, `IFS`, `NAM`, `ADR`. Twelve characters, never fewer: config cannot lower it.
- A token whose twelve characters would read as an ID on their own takes the next twelve of the same hash. Before this, such a token stopped Apply (`RESIDUAL_PII_FOUND`) on every run of that file with that key.
  - The odds. Six of the 32 characters are digits the scan can join (2 to 7), so a character is a digit with p = 6/32 and is not with q = 26/32. A mobile is exactly ten digits in a row that start 6 or 7 (2 of 6). In twelve characters such a run can start at three places, so the odds are p^10 x 2/6 x (q + q^2 + q) = 4.09 in 100 million. Aadhaar numbers and accounts after a cue add under 1%. Together: about one token in 24 million. The demo tape makes about 467,000 tokens, so about one key in 53 stopped it.
  - Tokens already given out. An export never held such a token, because the scan stopped the run, with one exception: in free text, where the token stood glued to a digit of another script (Devanagari, for one), the run of digits was longer than a mobile and passed. That token changes. No other token does.
- The value is normalised before hashing, so one value in two spellings gets one token. PAN and IFSC: trim, upper case. Aadhaar and bank account: spaces and hyphens out, leading zeros kept. Mobile: spaces, dots, hyphens and brackets out, then `+91`, or `91` or `0` before a whole mobile number. Email: lower case. Name and address: one space between words, lower case.
- The class is in the message. The same ten digits as a mobile and as an account give different tokens. The column is not: a mobile in two columns and inside a remark gives one token.
- A cell that does not validate as its class gets `PREFIX_INVALID_` and twelve characters, hashed in its own domain (spec decision D17). Nothing is repaired. An empty cell and a null marker stay as they are.
- Two different values with one token fail the run (`TOKEN_COLLISION`).
- Masking is one way. No function, file or flag turns a token back. The key is read from the secret store inside the mask step and is gone when the step returns. The pairs of value and token live in memory inside that step only.
- A workbook cell stored as a number is read digit for digit. An Aadhaar that a spreadsheet shows as `4.12346E+11` but stores whole validates and gets a plain token. A cell whose text is `4.12346E+11` gets an INVALID token.

Limits of consistent tokens: equal values give equal tokens, so equality and frequency are visible by design. PAN, Aadhaar and mobile have small value spaces, so anyone who holds the key can rebuild the mapping by trying every value. The key is the whole protection.

### Free text

Default (spec decision D15): each found ID is replaced in place by its token, an IFSC by its partial mask, and the rest of the text stays byte for byte. The column keeps `may_hold_names`. A cell too long to scan is redacted whole. `redact` is one choice away.

What stays in a remark under the default, stated plainly: a name, an address, a PAN typed with spaces inside it, a 12-digit number that fails the Aadhaar checksum, an ID in scientific notation, a bare account number with no cue. A test pins what stays on the canary tape.

### The residual scan

After masking and before anything is written, every column of the masked frame is scanned with the same scanner. No column is exempt (spec decision D33, owner to confirm).

- A masked column that still holds a pattern fails the run (`RESIDUAL_PII_FOUND`). Nothing is written.
- A token the mask step wrote inside a text is scanned on its own, and the text around it with a mark in its place that no ID runs through (slice 6, fix round 1). The scan joins digits over separators. So the last digits of a token and a date or a PIN code after it could read as one number, and Apply stopped for good on that file with that key. Only a place the mask step wrote is read so, and only when it holds the shape of a token. Text a person typed that looks like a token is read as raw text. An ID beside a token, on either side or touching it, is found as before.
- Two kinds of remark are hidden whole where they used to stop the run: one where an ID shows only once the ID beside it is masked, and one where a mobile took the front of an email address and left its domain.
- In a column that is not masked as a whole, each cell the scan hits is redacted, cell by cell (`masked_as: cells_redacted`, lineage `mask_cells_redacted`). The count is `mask_stats.cells_redacted` and `residual_pattern_cells`.
- At or above `unsure.redact_column_share` (20%) of the filled cells, the whole column is redacted and flagged `needs_review` (`action_source: residual_scan`). So many hits mean a PII column detection missed.
- `keep` with a reason is the only way a hit cell stays. The hits are still counted.
- Known before Apply (slice 3b-1). Inspect's last step, `residual_preview`, runs the safe fixes and this scan on a copy and records per column `residual_preview: {"cells", "whole_column"}` in `columns.json`, with the same rule. The review screen shows it. A role confirmed on the review screen can switch on the code or number fix for a column, which the preview did not run. The scanner reads through case and separators, so the counts are not expected to move. A column of a masking or text class, or one the engine is unsure about and masks by default, is masked whole whatever the review says, so it is not scanned and its preview is null. For the rest Inspect takes a second scan.
- A cell too long to scan counts as a hit.
- On the demo tape: `sanctioned_amount` loses 1 cell and `emi_amount` 4 (ten digits that read as mobile numbers). `loan_account_no` loses 10,550 of 100,000 cells: 12-digit loan numbers that pass the Aadhaar checksum by chance, about one in ten. Detection rules the column a look-alike, and before D33 it was exported whole. On the demo workbook `FORACID` loses 2,114 cells the same way. To keep such a column whole, set `keep` with a reason.

The scanners read a second spelling of each cell as well (fix rounds 1 and 2): Unicode NFKC; format characters, combining marks, variation selectors and the keycap combiner taken out; every decimal digit of any script as ASCII; a dot, comma, dash, minus sign, slash, colon, tab, newline or line separator between two digits as a space; and a run of ten or more digits set apart from letters glued to it. They also read a compact form of that copy: separators between two digits taken out, and a lone letter between separators, after dates, times and amounts with paise are set aside. In the compact form ten digits starting 6 to 9 (after leading zeros or 91), twelve digits that pass Verhoeff, nine to eighteen digits after an account cue, and an upper-case PAN with letters glued before it are hits. A cell whose copy or compact form holds an ID, by class and value, that the spans of the cell as written do not, is hidden whole: no span can be placed in it. The cost cap (2,000 characters, 20 `@`) is asked of the cell and of its copy; either over it counts as too long to scan. Detection, the residual scan and the keep reason check use the copy. It is never written anywhere. Cost on the 100k tape on two threads: see Measured.

### The export

- Same data rows, same columns, same order as the upload. Title rows that ingest left out stay out. Unnamed columns of over-long CSV records stay under their `column_NNN` names. A header hidden as unsafe is exported as its safe name.
- `drop` keeps the header and empties every cell (spec decision D18).
- A header is exported as written when ingest found it safe. A header that is a personal name, such as `Ravi Kumar`, passes that rule and is exported unchanged. No pattern can tell a name from a label. Known residual.
- XLSX: the sheet keeps the upload's sheet name when it passed the header cell rule, else `Sheet1`. Every cell is written as text, so a number, a date or a true or false the upload stored as such changes stored type. One lineage event per run, `export_cells_written_as_text`, counts them. On the demo workbook: 180,092 numbers (the 1,800 Aadhaar cells among them, now tokens) and 39,980 dates.
- XLSX: the writer runs in constant memory mode. It writes rows in order and keeps one row in memory. Its temporary files hold masked cells only, sit in a private folder, and are removed when the workbook is done. Fixed document properties (a created date of 2000-01-01, no author, no application name) make `masked.xlsx` the same bytes on every run.
- A header or cell that starts with `=`, `+`, `-` or `@` gets a leading apostrophe in the masked export. A plain signed number does not. Lineage counts the cells per column (`export_formula_escaped`). `dataset.parquet` is not escaped.
- The export is a new file made from the masked frame, never an edited copy of the upload.
- With the default retention, `keep`, a command-line run never deletes the input file. Lineage records `raw_file_not_deleted` with reason `local_run` (spec decision D22). Since slice 5a the `raw_file` step records it, not the export step. See "Raw file retention".
- If writing fails part way, the files the export step wrote are removed again, and the draft `columns.json` of Inspect is still there. `export_written` goes to lineage only after every file is in place, so a failed write leaves no such event.
- Before it writes, the export step removes temporary files a cut-short write may have left (`.masked.csv.<hex>.tmp`, and the same for `masked.xlsx`, `dataset.parquet` and `columns.json`) and counts them (`export_stale_temp_removed`). Any other file is left alone.

### Limits of masking, stated plainly

<!-- pack:masking-limits:start -->
- Masking is only as good as detection and the scanner. A name, an address or an ID in an odd format outside a tagged class is not removed unless its column is redacted by default.
- UPI ids and landline numbers stay in free text. No pattern of today's config reads them.
- Names and addresses stay in free text under the default for free text, which replaces the IDs it finds and keeps the rest of the text.
- A personal name used as a column header is exported as written: no pattern can tell a name from a label.
- Tokens are a keyed hash of a small value space. PAN, Aadhaar and mobile can be tried value by value by anyone who holds the key, so the key is the only protection. Tokens link rows across files in one workspace.
- Equal values give equal tokens, so frequency is visible.
- A category column of names under a role the dictionary knows as harmless (for example `branch` or `product`) is kept and exported as written. A person must change its action in the review.
- Not read by the scanner's second spelling of each cell in v0.1: Cyrillic or other look-alike letters inside a PAN or an email domain, HTML entities such as `&#57;`, and digits spelled as words. An ID split by more than one letter between its groups, or by a word, is not joined either.
- A typed column (numbers, ids, dates) flagged for review keeps its default. Only the cells the scanner reads as IDs are hidden. Values in a spelling the scanner does not read stay.
- The compact form can raise a false alarm: twelve digits that pass Verhoeff by chance, or ten digits starting 6 to 9 made of groups that were never one number. The cell is hidden whole. Measured: on the demo tape 14 remarks that hold a landline with an STD code such as 080 (it reads as a mobile with its trunk zero) and one 12-digit `monthly_income` cell that passes Verhoeff; on the smaller synthetic test tapes, 1 to 4 remarks per tape.
- `residual_pattern_cells: 0` means the scanner found no pattern. It is not proof the export is clean.
<!-- pack:masking-limits:end -->

### Measured

On an Apple M4, two Polars threads, 100,000 rows by 42 columns (`nbfc_retail_100k.csv`): Apply takes about 16 seconds and peaks at about 0.63 GB (11.8 seconds before fix round 1, 13.5 after it; fix round 2 adds the compact form and the cost cap on the copy). The budget is 30 seconds and 2 GB, held by a slow test.

At the XLSX cell cap, a made-up workbook of 249,999 rows by 40 columns (10 million cells, 50 MB): Apply takes about 38 seconds and peaks at about 1.55 GB. The workbook writer alone takes about 20 seconds for 10 million cells. Before fix round 1 the writer built the sheet in memory and the same Apply peaked at about 3.0 GB. Under 2 GB at the cap, so no XLSX export is refused for its size.

## Readiness

Slice 4a. The `score` step runs in Apply, after the export is written. It writes `scores.json`: a verdict per use case, its gates, the score before and after PrepGate, the warnings, and what cannot be told from the file. It is a pre-flight check, not a certification.

It reads files, never the data frame: `findings_before.json`, `findings_after.json`, the final `columns.json`, `run_inputs.json`, and the mask step's events in `lineage.jsonl`. Inspect writes no score: there is no "after" yet.

`prepgate-engine score --bundle <folder> --config <config> --out <file>` runs the same code on a finished Apply bundle, without the raw file. It checks the lineage chain and the manifest first, and every file it reads against the manifest (`SCORE_BUNDLE_INVALID` otherwise). It never changes the bundle: `--out` must be outside it. The check catalogue must be the one the findings were made with (`SCORE_CONFIG_MISMATCH`). Only the files under `config/readiness/` may differ, which is how a changed weight is tried on a finished run. Same bundle and same config: the same bytes as the step wrote.

### Which use cases

The use cases chosen at upload (`use_cases` of the run inputs), in the order of `config/ingest/ingest.yaml`. When none was chosen, all three are scored, and `use_cases.basis` says `none_chosen_all_scored`.

### The verdict

Spec section 8 and decision D4: verdict first, score second. Gates decide the verdict.

- Any gate not met: Not ready, whatever the score. The failed gates are listed first, in the config's order, and `first_failed_gate` names the first.
- Every gate met, and the score after PrepGate below `verdict.ready_min_score` (85), or any warning: Ready with fixes. `verdict_reasons` says which, and `verdict_moved_by_warnings` is true when only warnings kept it from Ready.
- Every gate met, the score at or above it, no warning: Ready.
- The verdict is decided on the exact score. The score is shown rounded to two places, ties to even: 84.995 shows as 85.00 and is below 85.

### Warnings

A warning is a finding that does not stop the use case but should be fixed first. It moves Ready to Ready with fixes and nothing else. The kinds, as built, each turned on per use case in its config:

- `check_pass_share_below`: a check with a weight above 0 whose pass share after PrepGate is under `min_pass_share` (0.98, spec D39). One warning per check, with the check id.
- `protected_choice_default` (credit model): a protected attribute kept by the default action, not by a person. One warning naming the columns.
- `leakage_suspects` (credit model): a column flagged `leakage_suspect`, which may post-date the outcome (spec section 12). One warning naming the columns.

`scores.json` lists every warning raised with its id, its kind, the measured number against the threshold, and the check ids or columns it names.

### Gates

Each gate is in `config/readiness/<use_case>.yaml` with its threshold. Each one gives: met or not, the measured number against the threshold, a reason code, the role basis, the check ids it rests on, its `evidence` (the files, fields and lineage events it reads), the columns it read (safe names), and counts. A gate whose role no column holds fails with that check's reason (`role_not_mapped`, `outcome_not_named`). A gate whose role is mapped but whose check did not run on that column fails with `check_not_run` and the check's own reason. The gates on protected attributes, free-text actions and confirmed roles rest on no check: their `check_ids` is empty and `evidence` names the `columns.json` fields and the review's lineage events.

| Use case | Gate | Measured from |
|---|---|---|
| Credit model | No unmasked direct identifiers in the export | `columns.json` and the mask step's lineage |
| Credit model | A unique loan key with 0.5% or fewer duplicates | UNQ-002, plus key cells the mask step emptied |
| Credit model | An outcome named, 99% filled, both classes present | CMP-003 and VAL-030 |
| Credit model | Core fields (D20) mapped and 95% filled | CMP-001 of the six roles, plus cells the mask step emptied |
| Credit model | Protected attributes flagged and a choice recorded | `columns.json` |
| RAG and LLM context | No unmasked direct identifiers anywhere, free text included | `columns.json` and the mask step's lineage |
| RAG and LLM context | Every free-text column has a recorded action | `columns.json` |
| RAG and LLM context | 90% of columns have a confirmed role or a description (slice 3b-1: `description_counts: true`; a column with both counts once) | `columns.json` |
| Collections bot | Mobile mapped and 90% valid | VAL-022, over the data rows |
| Collections bot | DPD and outstanding amount mapped and 98% filled | CMP-001 |
| Collections bot | DPD and outstanding amount not negative | VAL-012, VAL-013 |
| Collections bot | Mobile shared across borrowers at 2% or less | UNQ-003 |

A role is mapped when a person confirmed it in the reviewed file, or else when the engine suggested it in the high band. `role_basis` says `confirmed` or `suggested` (`run_input` for the outcome). A finding on a column that detection alone tagged (`detected`) counts only where the gate's config says `accept_detected: true`; otherwise the gate fails with `role_not_mapped` and lists the basis it turned away. A gate whose role is not mapped does not pass in silence.

The gate on direct identifiers rests on detection. It is decided from `columns.json` and the mask step's lineage, not by scanning the export again. A column of the classes PAN, Aadhaar, mobile, email, bank account, name or address must be masked as a token, redacted or dropped, with the matching mask event in lineage. Keep fails it, with or without a reason: the column is named by its safe name, and `keep_reason_given` says whether a reason was typed, never what it says. A residual-scan hit that was kept fails it too, and the column is named with its hit count by class (`hits_by_class`, counted by the mask step for a column kept with a reason; `unplaced` is a cell hidden for its scan copy or too long to scan). Kept hits are exempt from the credit gate only when all of these hold: the column was kept with a reason, detection gave it no class at all (no PII class, quasi-identifier, free text or mixed), a person confirmed its role in the reviewed file and that role is no PII role of the dictionary, and every hit is of a class in `kept_hits_exempt_classes` (Aadhaar and mobile: a chance checksum or length match in a long id, spec D36). Such a column is listed under `columns_with_hits_kept_with_reason` and the gate holds. The RAG gate exempts none (`kept_hits_exempt_classes: []`): that text goes to a language model. The RAG gate also reads free-text and mixed columns: each must be redacted, dropped or kept with a reason. Found IDs replaced in place fail it while the column may hold names, also when a person chose that action (spec D38). For the free-text action gate the default does not count as recorded: a person must choose. A column detection did not class is not seen. The masking limits stated under "Limits of masking, stated plainly" apply, and `scores.json` says so (`rests_on: detection`, `masking_limits_apply: true`).

The collections use case is scored on contact fields before masking. Both findings files come before the mask step, and its gates count nothing the mask step did. Its result carries `export_mark: not_for_live_outreach`, and lineage records `export_marked` for the run: the masked export's contact fields are tokens.

What the credit model's gates count in the export (`count_export_losses`, spec D36): a key cell or a core-field cell that the mask step emptied, one by one by the residual scan or whole by redact or drop, counts as a lost key or an empty cell. A model is trained on the export. A row whose key is both a repeat and redacted is one lost row: the mask step counts, per column it redacts cell by cell, the redacted cells whose value repeats an earlier row's, as UNQ-002 compares loan ids (`mask_stats.cells_redacted_on_repeated_values`). The gate shows the rows lost to duplicates only, to redaction only, and to both. A missing cell and a redacted one are never the same cell, so the core-field fill counts each once. On the demo tape `loan_account_no` loses 10,550 cells this way, so the credit model is Not ready until a person keeps that column with a reason in the review. After that review every credit gate is met.

### The score

`100 x sum(weight x pass share) / sum(weight)`, over the use case's checks. A check's pass share pools its findings: the units that passed over the units examined. A file-level finding is one unit that passed or failed. Worked out in exact fractions and rounded to two places at the end.

- `before` reads `findings_before.json`, `after` reads `findings_after.json`. Both are before masking. Masking enters the verdict through the gates, not the score.
- A check that did not run (`not_run`, `not_evaluable`, or no pass share) is in no numerator and no denominator. It is listed under `not_scored` with its reason.
- `roles` on a weight keeps only the findings of columns that hold one of those roles.
- With `leave_out_masked_pii` (credit model, RAG), a finding on a PII column the mask step masked whole (token, partial, redact, drop) weighs in no score: a model never reads those cells. It is listed under `left_out_masked`. `count_masked_pii` on a weight keeps a check in: the credit model's EXD-001, by spec scenario 3. The collections use case keeps them all: it is scored on contact fields before masking.
- VAL-001 is never weighted together with VAL-002, VAL-003 or an id format check for the same column. Where one of those has a scored finding on the column and a weight above 0, VAL-001's finding there is left out and listed under `covered`. The engine refuses a readiness file that weights VAL-001 without the whole list.
- Every lost point names its check: `lost_points` gives the points and the share of the loss per check id, largest first.
- `dimensions` gives a subtotal per measured dimension of the RBI draft (para 15): completeness, consistency, timeliness, validity. The catalogue's own families map onto them in config: structure and outliers to validity, uniqueness to consistency. Accuracy, relevance and reliability are listed under `dimensions_cannot_tell`.

Weights are starting values (spec D39): a gate-candidate check weighs 3, a warning check 1, an information check 0, and OUT-001 0.5 (spec section 5: outliers get a light weight). VAL-004 and EXD-004 are information checks but weigh 1 like CMP-002: they count the defects the safe fixes repair without loss, so the score before and after shows the repair. The repairs touch few cells, so the difference is small.

### Cannot tell from this file

Each use case lists, from its config, what no check of a file can show: for the credit model whether the outcome matches credit policy, vintage maturity, how rejected applicants are handled, whether the sample reflects the book and accuracy against the source system. A verdict of Ready says nothing about these.

### Config

`config/readiness/credit_model.yaml`, `rag_llm.yaml`, `collections_bot.yaml`. Each holds its `version`, the ready score, the dimension map, the weights, the VAL-001 rule, the gates with their thresholds, the warning rules, the cannot-tell list and the export mark. Nothing of these is in code. A change to a weight or a threshold changes `scores.json` with no code change, and each result carries its file's version and SHA-256 (spec AC 16). Every check id the file names must be in the catalogue, every role in the dictionary, every share between 0 and 1. Otherwise the file is refused with `CONFIG_VALUE_INVALID`.

### What scores.json holds

Counts, shares, scores, gate results, check ids, column safe names, config versions and hashes, the SHA-256 of each file it read, and words written in config or in code. No cell value, no statistic of a column, no run id, no clock time, no reason text a person typed. The leak test searches it with the other Apply outputs, with a control that plants a cell value in it.

## Raw file retention

Slice 5a. Spec "raw file life", AC 13, scenarios 7, 8 and 10, decisions D22 and D30. The `raw_file` step runs after `score`, when nothing reads the raw file any more.

| Setting | What happens to the input file Apply was given |
|---|---|
| `keep` | Never deleted. Lineage records `raw_file_not_deleted` with `reason: local_run`, and the pack prints "Not deleted, local run" (D22). The command-line default |
| `delete` | Deleted at the end of Apply, and also when Apply fails or is cancelled. The local web app passes this for its own copy of the upload |

The setting comes from `--raw-retention` (Apply only; Inspect refuses it with `USAGE`) or, without the flag, from `config/retention/raw_file.yaml`, which ships `keep`. The flag wins.

How `delete` works, and what it refuses:

- It deletes through the storage adapter the run read the file with, and only the one key it was given: the file's own name in its folder. Nothing else in that folder is touched. It never follows a link: the name is checked with `lstat` and removed with `unlink`, and its absence is checked in the same folder, which must still be readable (slice 5b, fix round 5).
- The device, inode and link count of that name are recorded when Apply starts. At deletion the name must still be a regular file with the same device and inode. A link or another file put in its place is refused (`RAW_FILE_CHANGED`), and nothing behind it is touched.
- A file with a second name (a hard link) is refused, before Apply starts or at the deletion (`RAW_FILE_HAS_LINKS`, lineage `reason: other_links`): deleting one name would not remove its contents.
- An input given through a symbolic link is refused before Apply starts (`RAW_DELETE_REFUSED`): deleting through the link would delete a file the caller did not name.
- The file must still be the upload Apply read: same SHA-256. Otherwise it is not deleted, lineage records `raw_file_not_deleted` with `reason: changed_since_read`, and the run fails (`RAW_FILE_CHANGED`).
- After the delete the engine checks the file is gone. Lineage records `raw_file_deleted` with the SHA-256, the size (`size_bytes`), `verified_absent: true`, `when` (`end_of_apply` or `after_failure`) and `deleted_at` in UTC. The file it hashed stays open until then, and must have no name left (slice 5b, fix round 6). When another program moved it at that moment, lineage records `raw_file_not_deleted` with `reason: moved` and the run fails (`RAW_DELETE_FAILED`). ADR decision 68 has the limit on exFAT and FAT32 disks. A file still there fails the run too. So does a folder that cannot say right before the delete whether the file is there: the file is then not touched (`reason: delete_failed`). So does a folder that after the delete can no longer be read, or is another folder than the one Apply read from (an ejected disk): lineage then says nothing of the file, and the note below stays.
- The deletion is never without its record (D74, slice 5b fix round 4). Before the unlink, the SHA-256 and the size are saved in `raw_deletion_pending.json` in the output folder. When that cannot be written (a full disk), the file is not touched, the run fails with `RAW_DELETE_FAILED` and lineage says `reason: delete_failed` if it can. The note goes once lineage holds the deletion, so a finished bundle has none. If the event cannot be written, or the delete is refused, the note stays in the output folder with the hash and the size. So a note alone does not say the file is gone. A command-line run has no sweep, so nothing removes it later. Apply refuses to start in a folder that holds one (`APPLY_ALREADY_RUN`). ADR decisions 66 and 67.
- A failed or cancelled Apply deletes the file in the command line's failure path, after the `step_failed` event. Cancel means Ctrl-C or SIGTERM (`docker stop`, a web app's cancel): while a run is under way SIGTERM raises into it like Ctrl-C, and the run ends as `INTERRUPTED`, exit 130. That path never raises: the run's own failure is what is reported. It keeps no manifest of Apply, as before.
- An Apply refused before it starts (a keep with no reason, a reviewed file from another Inspect) writes nothing and deletes nothing. The same folder takes the corrected file, and it needs the input.
- The idle limit of spec scenario 8 (2 hours) belongs to the local server, not to a CLI run. `raw_file.yaml` holds it as `idle_limit_minutes`. See "Run the local server".

## Evidence pack

Slice 5a. Spec section 9 and AC 19 to 21. The `pack` step is the last step of Apply. It writes `evidence_pack.pdf` into the bundle, and the manifest written after it covers it. `prepgate-engine pack --bundle <folder> --config <config> --out <file>` draws the same pack from a finished bundle, without the raw file. It checks the lineage chain, the manifest and every file it reads against the manifest (`PACK_BUNDLE_INVALID` otherwise), and never writes into the bundle: `--out` must be outside it. With the same config it gives the same bytes as the step wrote.

What it reads: `run_inputs.json`, `columns.json`, `findings_before.json`, `findings_after.json`, `scores.json` and the lineage log, up to the pack's own event. Never the data frame, the raw file or the masked export, so it cannot print a cell. Config: the files under `config/regulatory/` and the optional `config/pack/branding.yaml`, and nothing else changes what it says.

The ten sections, in order:

1. Cover: dataset name, run id, Inspect and Apply times in IST, the upload's SHA-256 and size, engine version, every config file of the run with its version and SHA-256, the files under `config/regulatory/` the pack was drawn with, the lineage up to the pack (event count and hash: the external anchor). Its first line is the credit line: `PrepGate`, or `PrepGate by <credit>` (see "The cover credit"). The log continues after the pack is written, so its own head is later. `verify-lineage` reports both: `OK <n> events, head <hash>. Pack anchor: <m> events, hash <hash>, on the chain.` It fails a log whose recorded pack anchor is not an event of the chain.
2. What this is and is not: a pre-flight check, not a certification; the RBI guidance is a draft, with its dates from the mapping file; a synthetic data notice when the run inputs say so; the masking limits of this README word for word.
3. Data classification: per column the safe name, with its description under it when a person typed one (slice 3b-1), inferred type, role and its basis, PII class, sensitivity tier and its basis, and two blank columns, business and customer criticality, for the data owner (RBI draft para 53).
4. Dataset metadata: from the run inputs, "not given" when absent, and what the engine read of the file.
5. Checks run: every check id with name, dimension, failing units, units examined and pass share, before and after the safe fixes (a row pools the check's findings), then every finding with a failure, then the checks not run with their reason.
6. PII found and action taken per column: class and basis, action and who chose it, what it was masked as, cells changed, INVALID tokens, spans replaced, residual hits and how they were handled, then the keep reasons as typed. It refers to section 2 for the limits instead of repeating them.
7. Lineage: every Apply event of the steps `review`, `standardise`, `mask`, `export` and `raw_file`, grouped by step: seq, column, operation, parameters, rows affected. The head hash and how to check it with `verify-lineage`. The SHA-256 and size of every final bundle file.
8. Readiness per use case, from `scores.json`: verdict first, the gates (met or not, measured against threshold, reason, checks, evidence, columns), score before and after, lost points by check, dimension subtotals, warnings, the cannot-tell list, the "not for live outreach" mark, the config version and SHA-256.
9. Regulatory mapping: one table per instrument file (clause, topic, evidence in the pack, checks, coverage, verified), the topics not covered, then the cross-references.
10. Raw file deletion record: the upload's SHA-256 and size, and either the deletion time with its check or "Not deleted, local run".

### The cover credit

The cover's first line says `PrepGate`. To add a credit, create `config/pack/branding.yaml`:

```yaml
version: 1
credit: Asha Verma
```

The cover then says `PrepGate by Asha Verma`. The file is git-ignored, so each person sets their own, or none (spec D41). It holds `version` and `credit` and no other key. The credit is text, 1 to 80 characters once trimmed, with no control or format character, no line or paragraph separator and no banned word. A file off that shape refuses the run with `CONFIG_VALUE_INVALID`, and the log names the file, never the credit. Like every config file, it is hashed into lineage and the manifest, and the cover lists it with the config files of the run. Inspect and Apply need the same file, and `prepgate-engine pack` with the same config gives the same bytes.

### The mapping lives in config

- `config/regulatory/rbi-dg-draft-2026-07.yaml`: one row per clause. Clause numbers and topics are the ones recorded in the spec. No clause text is copied or paraphrased. Every row has `status: proposed` (or `agreed`): its evidence, checks and coverage are the builder's proposal until the owner agrees them. Every row is unverified (`verified_by` and `verified_on` empty). The pack prints "Proposed, unverified". A date with no name is refused. The not-covered topics print "not stated" for their clause numbers until the owner supplies them.
- Any other `*.yaml` under `config/regulatory/` with the same shape is a further instrument. `cross-references.yaml` (FREE-AI Recommendation 1, the draft Model Risk Management guidance of 24 Jun 2026, the DPDP Act and Rules) and `classification.yaml` (tiers by protected attribute first, then PII class, then role, then a default of Restricted that fails closed; starting values, owner to confirm) are the two fixed files. Cross-reference rows carry `status` too, and the instrument's own status is `instrument_status`.
- A file off its shape is refused with `CONFIG_VALUE_INVALID` before the pack is drawn: unknown keys, a section key the pack does not have, a check id not in the catalogue, a coverage other than `full`, `partial` or `not_covered`, a not-covered row that names evidence.
- Edit a row and the pack's table changes with no code change. `prepgate-engine pack` tries a changed mapping on a finished run; the cover then lists the file's new version and SHA-256 (spec AC 20).

### Layout

DESIGN.md: A4 portrait, 20 mm margins, the colour tokens, Inter for text and IBM Plex Mono for data values, tables whose header repeats on each page and whose rows do not split, status carried by an icon and a word (✓ Met, ✗ Not met, ▲ for a warning) so it prints in black and white. No charts, no JavaScript. Every page footer reads "Pre-flight check. Not a certification.", the run id and "Page x of y".

- The fonts are files in the package (`src/prepgate_engine/pack/fonts/`), from their official GitHub releases, with their licence (SIL Open Font License 1.1) and a source record (`SOURCES.txt`) beside them. WeasyPrint may open those three files and nothing else: any other address stops the rendering. The pack never fetches anything, with the network on or off.
- The masking limits are the block between the `pack:masking-limits` markers above, copied to `src/prepgate_engine/pack/masking_limits.md`. A test fails when the two differ, and another when the pack's text does not hold every bullet word for word.

### Same bundle, same bytes

The PDF's creation and change dates are the time of the last lineage event before the pack, never the clock. The producer is WeasyPrint's fixed name. So the step and the command give the same bytes, in one process or two (measured on the demo tape). While the pack is drawn, fontconfig is pointed at a config of the run's own that knows only the package's font folder, so no system font is ever used: a glyph the fonts lack stays a missing glyph. CI on Linux gave other bytes for the same bundle before this; a test renders glyphs the fonts lack and fails if any other font is embedded.

### Value-free, and what it does print

No cell value, no statistic of a column, no token and no link between a token and a value. A word of spec AC 21 typed into the dataset name, source system, owner, purpose, retention or a keep reason is refused at input (`RUN_INPUT_WORDING`, `KEEP_REASON_WORDING`), so the pack never prints one; `wording.py` holds the words' SHA-256 and a test holds it to the banned-words test's list. A format character (soft hyphen, zero-width space and the rest of Unicode category Cf) in those fields is refused too, and the word check reads the text in NFKC with every mark (Mn, Me), format character and other default-ignorable character taken out, so full-width letters count and no invisible mark splits a word. Accented names and Tamil or Devanagari text are accepted: only a text that then spells a banned word is refused. Look-alike letters of another script (Cyrillic and the like) are not read as Latin: out of scope in v0.1. It prints counts, shares, scores, check ids and names, config text, column safe names, the run inputs a person typed, keep reasons (scanned for IDs before Apply took them), SHA-256 digests, sizes, the run id and times from lineage. The leak test and the canary read the PDF's text, each with a control that draws a value into the pack and finds it. The banned words test reads it too.

### Measured

On an Apple M4, the 100,000-row demo tape after the review of the readiness slice's M1 test (keep `loan_account_no` with a reason, confirm the core roles): 30 pages, 134,704 bytes or near it (the run id and times differ by run). The pack step takes about 2.3 to 3.2 seconds inside an Apply of 16 to 18 seconds; `prepgate-engine pack` takes about 2.7 to 3.9 seconds with start-up. Layout is most of it. The `defects_2k` tape (46 columns) gives 33 pages. The tables scale with columns and lineage events, not rows. A slow test holds the demo pack under 30 seconds.

### Dependencies of the pack

Run time, all pinned by `uv.lock`: `weasyprint` 70.0 (BSD-3-Clause), `pydyf` (BSD-3-Clause), `tinyhtml5` (MIT), `tinycss2` (BSD-3-Clause), `cssselect2` (BSD-3-Clause), `webencodings` (BSD-3-Clause), `Pyphen` (GPL-2.0-or-later or LGPL-2.1-or-later or MPL-1.1, at the user's choice), `Pillow` (MIT-CMU), `fonttools` (MIT) with `brotli` (MIT), or `brotlicffi` (MIT) on a Python other than CPython, and `zopfli` (Apache-2.0), `cffi` (MIT-0) with `pycparser` (BSD-3-Clause). Tests only: `pypdf` 7.1.1 (BSD-3-Clause), which reads the pack's text. System: Pango and HarfBuzz.

## One output folder, one run

- Inspect needs an output folder that is empty or not there yet.
- Apply needs the folder of a finished, intact Inspect of the same input file (same SHA-256). It runs once.
- Apply reads the raw file itself, with the inputs Inspect saved in `run_inputs.json`. The engine keeps no working copy of raw values between the phases. Apply takes no run input flags. It takes `--columns`.
- Apply needs the config Inspect ran with, file for file. A changed config is refused with `APPLY_CONFIG_CHANGED` before anything is written.
- Inspect and Apply check every config file the run will read in full before any step runs: ingest, the catalogue, the dictionary, parsing, profile, recognisers, masking, safe fixes, retention, every readiness file, the regulatory files and the optional cover credit. A bad file refuses the run with its own code (`CONFIG_VALUE_INVALID` for a value off its shape), the log names the file, and nothing is written or deleted, the raw file included. This check comes before the one for a changed config.
- An Apply refused for its reviewed file (a keep with no reason, a file that is not valid) writes nothing, not even a lineage line. The same folder takes the corrected file.
- A second Inspect or a second Apply into the same folder is refused. A refused second Apply first removes temporary files of its outputs (`.masked.csv.<hex>.tmp` and the like) that a killed Apply may have left. It changes nothing else.
- A file refused in Inspect stores nothing, and the same folder can take the next run.
- Any other failed or crashed phase ends the run. A crashed run can leave a partial last line in `lineage.jsonl`. The engine does not repair it. Start a new run in a fresh folder.

## Run the local server

Slice 0b-1. Spec D30, D31 and AC 24 for the local demo. The contract with the web app is `docs/adr/0001-local-engine-http-contract.md`.

`./prepgate` in the repo's folder starts this server and the web app together. For work on the code, start them in two terminals. This one from `engine/`:

```
uv run prepgate-engine serve
```

And the web app from `web/`: `pnpm build`, then `pnpm start` (see [web/README.md](../web/README.md)).

With no flags it uses `$PREPGATE_HOME`, else `../.local/prepgate`, as the run store and `../config` as the config, both from the folder it runs in. A home given with `--home` or `PREPGATE_HOME` must be an absolute path. A relative one is refused with `SERVER_HOME_NOT_ABSOLUTE`. The default is made absolute when the server starts.

- It listens on `127.0.0.1` only, port 8787 by default. There is no flag for another address. `--port 0` lets the system pick one. When it listens it prints one JSON line on stdout with the port.
- It answers only requests whose Host header is `127.0.0.1:<port>` or `localhost:<port>`, whose Origin header, when there is one, is the web app's (`--web-origin`, default `http://127.0.0.1:3000`), and whose `Sec-Fetch-Site`, when there is one, is `same-origin` or `none`. Anything else gets 403. It sends no CORS headers.
- One server per home folder. It binds the port first, then takes the lock file `<home>/server.lock`. A second server on the same port stops with `SERVER_PORT_UNAVAILABLE`, one on the same home with `SERVER_HOME_IN_USE`. Neither changes anything.
- Runs live in `<home>/runs/<run_id>/`, made by the web app. `POST /runs/<run_id>/inspect` and `/apply` start the CLI as a child process (`python -I`) and answer 202 at once. `GET /runs/<run_id>/job` reads `job.json`. `POST /runs/<run_id>/cancel` stops the job through the CLI's SIGTERM path.
- A run takes one Inspect, on a run with no `job.json`, then one Apply, after a `done` Inspect. Anything else gets 409 and `job.json` stays as it is. At most two jobs run at once. A third gets 409.
- Raw file life. Apply always deletes the web app's copy of the upload (`--raw-retention delete`), also after a cancel or a failure during the run. After any job that ends `failed` or `cancelled`, Inspect too and an Apply refused before it started, the server deletes what is left in `raw/` through the storage adapter and checks it is gone. Lineage records it when the run has a bundle. Otherwise `<run>/raw_deletion.json` does: the time, the SHA-256, the size and `verified_absent`. Only a `done` Inspect keeps the file, for Apply. A retry means a new upload.
- The CLI never stops half-way through the raw file's deletion, the disposal after a failure or the manifest: a SIGTERM there waits until that work is done.
- The child's output never reaches a response or the server's log. The server logs JSON lines on stderr: events, HTTP status, engine codes and run ids. Never a path, a header, a column name or a cell.
- The workspace is `local`. Its key comes from `PREPGATE_WORKSPACE_KEY_LOCAL`, `PREPGATE_KEY_DIR` or `~/.prepgate/keys`, as for any CLI run.
- Ctrl-C, SIGTERM or SIGHUP (a closed terminal) stops it. Running jobs are cancelled first. A job whose CLI has taken the cancel is waited for to its end, so it can delete the raw file. A child that has not started a step 60 seconds after the stop is killed, and its job fails. A job whose child was ended by a signal it could not handle fails with `RAW_DELETE_UNCONFIRMED`, unless the server then deleted the raw file itself and saw it gone. It is never `cancelled`.
- `DELETE /runs/<run_id>` deletes a whole run (slice 5b, D71): the raw file through the same checked deletion as above, then the run folder, then its job lock. It answers 200 with the record it keeps, `<home>/deleted-runs/<run_id>.json` (D73): the run id, the times, and the raw file's SHA-256, size and deletion time. No name and no value. 409 while a job runs. The record is written first as `not_finished`, so a server that stopped half-way finishes the delete at its next start. What could not be deleted is tried again every minute. The raw file goes first, where it is. While its deletion cannot be written down (a full disk), nothing of the run is deleted and the delete waits (`HTTP_DELETE_UNFINISHED`). The run folder is then moved to `<home>/deleting/` in one step and removed there. No link is followed. A raw file with a second name on the disk is recorded as not confirmed deleted. The store's own folders are checked first: a linked, missing or unreadable `runs/`, `deleting/` or `deleted-runs/`, or another disk in the run folder, answers 500 `HTTP_DELETE_UNAVAILABLE` and deletes nothing. A run whose delete already waits gets 500 `HTTP_DELETE_UNFINISHED` then. ADR decisions 49 to 53 and 58 to 64.
- Before the server unlinks a raw file it saves the hash and size in the run's `raw_deletion_pending.json`, and removes that note once the deletion is recorded. A server killed between the two records the deletion at its next start (slice 5b, ADR decision 58). Apply leaves the same note in `bundle/` when it could not record its own deletion, and the server records it from there (decision 66).
- The idle limit (slice 2b-1, spec scenario 8, D47). `config/retention/raw_file.yaml` holds `idle_limit_minutes: 120`, a whole number from 1 to 10080. Anything else stops the server with `CONFIG_VALUE_INVALID`. The idle sweep runs inside this engine server, because only the engine writes lineage: at start and every 60 seconds. It deletes the raw file of a run whose last job is a `done` Inspect that finished longer ago than the limit, and of a run with no job (or a `job.json` it cannot read) uploaded that long ago. The upload time is the earlier of `run.json` `created_at` and the file's own write time, never later than now. It first writes `<run>/expired.json` `{"schema": 1, "expired_at", "idle_limit_minutes", "raw_deleted": null}` (in progress), then deletes every regular file in `raw/`, records it as above with `when: "idle_limit"`, then sets `raw_deleted` to true, or false when a file could not be deleted or `raw/` is not there to be read. A link or folder in `raw/` is never followed or deleted: it is recorded once as not deleted (`not_a_regular_file`). Each sweep retries a regular file that is still there: on an expired run, and on a run whose last job failed, was cancelled or was a done Apply (`when: "after_job"`). The first attempt is always recorded, later ones only when they work. A `done` Inspect with no regular file in `raw/` is marked expired, and an empty `raw/` is recorded as not deleted (`already_absent`). So is a missing `raw/`, or a link in its place, once (`raw_folder_missing`). A `raw/` the server cannot read is left alone, logged as `raw_folder_unreadable`, until a sweep can read it. Apply on an expired run gets 409. A run with a job running is never touched. A job whose last `job.json` could not be written (a full disk) keeps its result: each sweep tries that write again while the server runs. Any other `job.json` that says `running` when no job and no child runs is ended as the start ends it: `INTERRUPTED`, and the raw file goes. The sweep runs on its own thread. Shutdown lets a sweep in progress finish its deletion and record.
- `job.json` also holds `step` (the step running), `rows` (the row count, once ingest has finished; it stays) and `pid` (the child's process id while it runs). Each child holds a lock file, `<home>/job-locks/<run_id>.lock`, for its whole life. A server that starts and finds a job still `running` tries that lock. Free: the child is gone, so the job fails with `INTERRUPTED` and its raw file goes. Held: the child lives, so it gets SIGTERM and takes the CLI's cancel path, and the server waits for it, then fails the job and deletes what is left. Decisions 23 to 29 of the ADR give the details and the limit of the pid check.
- `POST /runs/<run_id>/sheets` lists a workbook's worksheets with the CLI's `sheets`, on a run with no `job.json`: 200 `{"sheets": [{"index", "name", "hidden"}]}`, also written to `<run>/sheets.json`. A CSV gives an empty list. A name that could hold a cell value, or holds a control, bidi, line or paragraph separator character, is listed as `sheet_N`. A file the engine refuses (a code in `errors.FILE_REFUSALS`) gets 422 with the engine's code and fixed sentence. Its raw file is then deleted and recorded in `raw_deletion.json` (`"job": "sheets"`), and `job.json` says `inspect` `failed`, so the run is over. Any other failure (a time-out, a crash, another code) is 500 and leaves the run as it was.
- While shutdown waits for a child it has signalled, it logs `shutdown_waiting` once a minute.
- The review (slice 3b-1, decisions 30 to 48 of the ADR). `GET /runs/<run_id>/review` answers, once an Inspect is `done`, what Apply would do with the saved review, column by column and by position, never by name: class, action and its source, the actions offered, whether a reason is needed, whether the column stays cleared, what the residual scan will redact, the role and the typed text. Saved text that breaks the rules is never sent back: the field is null and flagged withheld. It comes from the functions Apply uses. `blocking` lists what would make Apply refuse, each with its field. The outcome column named at upload holds the `outcome` role, confirmed with no click, and only a description may be added to it; no other column may take that role, and no column is offered it as a suggestion. A column flagged "needs review" loses the flag once a person makes any choice for it (spec D65); Apply's `columns.json` agrees. `PUT` takes the whole draft. Every refused field is listed by position, field and code (422 `REVIEW_INVALID`) and nothing is written. Otherwise the engine writes `<run>/reviewed_columns.json` under its lock, beside then renamed, after reading the new bytes back with the reader Apply uses. Replies are UTF-8. Each typed text is judged once per loaded config. A Keep with no reason is saved and listed in `blocking`. The body cap of this route is 4 MiB; every other route keeps 1024 bytes. A run that expired, has a job running, has started Apply, or that the sweep or the sheets route is on is read only (`editable: false`) and a save gets 409. Saving does not reset the idle clock. Apply on a run whose saved review has a blocking choice gets 409 `REVIEW_INCOMPLETE`, before `job.json` is written, and the raw file stays. Apply first copies Inspect's `columns.json` to `<run>/inspect_columns.json`, so the review stays readable after it. The log line `review_saved` (after the write) holds the run id and two counts; a refused save logs `review_refused` with its code.

## What the lineage check proves, and what it does not

`verify-lineage <file>` checks the hash chain, then checks the file against the `manifest.json` beside it: event count, head hash and file SHA-256.

- Exit 0: verified. Exit 1: broken, with the first bad line or the anchor that differs. Exit 2: bad command line.
- Exit 3: the chain holds but there is no manifest, so lines cut from the end would not show. A failed run has no manifest. Pass `--chain-only` to accept a chain-only check.
- Events after the manifest (slice 2b-1). A raw file can be deleted after the manifest was written: by Apply that fails after Inspect (`after_failure`), by the local server after a job (`after_job`), or by its idle sweep (`idle_limit`). Those events chain on. The check still needs the manifest's own part to match byte for byte, with its count and head hash. What follows must be one of the shapes the engine writes. A failed Apply: its `phase_started`, its own steps' events, no phase completing, no pack, its `step_failed`, then its disposal, deleted `after_failure`, or not deleted with no `when`. That disposal may be missing when Apply's own `raw_file` step had disposed of the file, when there is no `step_failed`, or when the server's `after_job` disposal is the next event. An `end_of_apply` deletion may also come right after the `raw_file` step's own `step_failed`: Apply had deleted the file and could not record it at once. Then, or alone, the server's disposals, all `after_job`, all `idle_limit` or all `run_deleted`, any number in any order (one per entry of `raw/`, then retries). `idle_limit` never follows an Apply. A `step_failed` with nothing after it is `BROKEN`. Each event must carry exactly the parameters the engine writes. Then it exits 3, because that part is not anchored: `CHAIN OK <total> events. MANIFEST OK <n> events, head <hash>. NOT ANCHORED: <m> events after the manifest, not anchored by it: the server's disposal, ending with raw_file_deleted (idle_limit). Log head <hash>.` A pack anchor counts only inside the manifest's part. Any other tail is `BROKEN`, and so is a log in a server run folder whose `expired.json` records a deletion the log does not hold.
- It catches a line that was edited, deleted, reordered or inserted, a line that is not byte for byte what the engine wrote, a bad byte, and a log that mixes two runs.
- It does not catch a full rewrite on its own. The chain has no key. A person who rewrites the whole log and the manifest together is caught only by a head hash kept outside the bundle. `run` prints `lineage_head_hash` and `lineage_event_count` on stdout for that purpose. Store them somewhere else.

## Network

The engine opens no socket, except `serve`, which opens one listening socket on `127.0.0.1`. Two things back this up, and each has a limit.

- `tests/test_no_network.py` runs the CLI with Python's socket module blocked. It runs `serve` and its jobs, through an Inspect and an Apply with its evidence pack, with a guard that allows a socket bound to `127.0.0.1` and blocks every connect, send (`sendto`, `sendmsg`) and name lookup. Jobs run Python with `-I`, which ignores PYTHONPATH, so the test gives the server a job command that loads the guard by its path. This sees Python sockets only. Native code inside a library could still open one.
- CI runs the image with `docker run --network none`. That covers native code too.

## Where the workspace key lives in CLI runs

In this order:

1. The environment variable `PREPGATE_WORKSPACE_KEY_<ID>`, as hex, 32 bytes or more. `<ID>` is the workspace id in upper case with `-` turned into `_`.
2. A key file `<workspace id>.key` in the folder named by `PREPGATE_KEY_DIR`.
3. A key file in `~/.prepgate/keys`.

A key file is made on first use with mode 0600, in a folder with mode 0700. A key file others can read, or a key folder others can write to, is refused. The key is never in the run folder, the logs or lineage. In Docker the home folder goes away with the container, so mount a folder and set `PREPGATE_KEY_DIR`, or pass the variable. Lose the key and old tokens can no longer be matched to new ones.
