# PrepGate slice 3a design: detect_pii, standardise, mask, recall gate

> Status: design pass, 27 Nov 2026. Written before the build. Business questions in section 13 are open until the maintainer answers them; where this document and `docs/specs/v0.1.md` disagree, the spec wins.

Status: design only. No production code. Written 27 Nov 2026 against `docs/specs/v0.1.md`, `CONSTITUTION.md` and the slice 0a skeleton. The skeleton was read (read-only) on its branch at commit `4428c7a` while it was in review, so names below (`ctx.frame`, `ctx.secrets`, `ErrorCode`, `ColumnMeta`) follow it. It may still move.
All numbers below were measured today on an Apple M4 (10 cores), Python 3.12.15, Polars 2.2.0, Presidio 2.2.366, on a synthetic tape I generated (500,000 rows by 42 columns, format-valid fake IDs). Scripts are in `exp-3a/` beside this file.

## Summary of the main decisions

1. Detection has two levels. Polars regex scans all 21 million cells for column-level counts in about 4 seconds. A Python scanner runs only on free-text and mixed cells that Polars has already marked as candidates.
2. Calling Presidio's `AnalyzerEngine` per cell costs 47 microseconds a cell: 16.6 minutes for 21 million cells, 3.3 minutes for a 100,000 by 42 tape. That alone breaks AC 27. It is never called per cell on structured columns.
3. Finding for the owner: in pattern-only mode Presidio adds little over our own patterns plus validators. It costs 54 extra packages, 112 MB, and a network attempt in its stock email recogniser. Recommendation: own scanner at run time, Presidio as a CI cross-check only. The design works either way behind one small interface.
4. One class per structured column. A header that names the class is enough to mask the column. With no header hint, Aadhaar is decided by the share of cells that pass Verhoeff (real columns near 100%, 12-digit loan numbers near 10%). Damaged cells count toward the tag but are never repaired.
5. Tokens: `HMAC-SHA256(workspace key, version | workspace | class | normalised value)`, base32, 12 characters, class prefix. Distinct values are hashed once and joined back. 2.3 million distinct values across 8 columns took 4.2 seconds.
6. Every non-null cell in a PII column is masked, valid or not. A cell that does not validate gets a token marked `INVALID`. Null stays null.
7. `standardise` runs before `mask`. Six safe fixes, each with an id and a lineage event. Dates are parsed only when the column itself proves the day and month order. `03/04/2026` with no proof stays as it is.
8. The masked frame always has the same rows, columns and order as the upload. A shape guard and a cell-diff test enforce it. Export files are fresh files written from the masked frame, never an edited copy of the upload.
9. The gate counts a planted item as found only when it is fully masked. It needs minimum planted counts, so an empty comparison cannot pass. A test disables a recogniser and checks the gate goes red.
10. Proposed split: PR 3a-1 (detect_pii, recogniser config, gate) and PR 3a-2 (standardise, mask, tokens, fidelity, canary). The seam is `columns.json`.

---

## 1. Detection architecture

### 1.1 What was measured

| Approach | Measured | 500,000 by 42 (21.0 M cells) | 100,000 by 42 (4.2 M cells) |
|---|---|---|---|
| Presidio `AnalyzerEngine.analyze` per cell, no-op NLP engine, 5 recognisers | 47 µs per cell (21,100 cells a second, 205,265 cells in 9.7 s) | 16.6 minutes | 3.3 minutes |
| Polars, whole-cell patterns, 42 columns by 8 patterns | 2.69 s | 2.69 s | about 0.6 s |
| Polars, in-text patterns, 42 columns by 5 patterns | 1.39 s | 1.39 s | about 0.3 s |
| Verhoeff as a Polars expression, one column | 0.26 to 0.46 s per 500,000 cells | under 0.5 s | under 0.1 s |
| Python scanner on free-text candidates only | 5.3 µs per cell | 0.16 s (24,844 candidate cells) | 0.03 s |
| Python scanner on every free-text cell (worst case) | 1.12 s per 500,000 cells | 1.12 s | 0.2 s |
| Presidio analyse plus anonymise per cell | 156 µs per cell | 3.9 s on candidates, 78 s on every cell of one column (computed) | |

- The spec budget is 3 minutes for Inspect plus Apply on 100,000 rows (AC 27). Per-cell Presidio uses all of it on detection alone.
- Polars does the full scan with no sampling. So the claim is simple: every cell of every column is tested against every pattern class.
- CI runners are slower than an M4. The performance test uses a budget of 5 times these numbers.

### 1.2 Level A: column-level classification (Polars only)

Input: the working frame (all text), the header, the role dictionary and `config/pii/recognisers.yaml`.

Detect reads each cell through a view. The view trims and treats null markers as null. It changes nothing in `ctx.frame`. The 0a fingerprint check proves this.

For each column, one Polars `select` computes:
- `non_null`, `distinct`, `max_len`, average length, average token count.
- Per pattern class: cells where the whole cell matches (`cell` pattern), cells where the validator also passes, cells that match a damaged shape.
- Per pattern class: cells where the pattern occurs anywhere (`text` pattern).
- Shape features for name, address and free text (section 2.3).

Decision order, first match wins:
1. **Pattern class column** (PAN, Aadhaar, mobile, email, IFSC): share rule in section 2.2.
2. **Header-led class** (bank account, name, address): header hint plus shape.
3. **Free text**: header hint or long multi-word shape.
4. **Quasi-identifier** (DOB, PIN code, gender): header plus shape. Flag only.
5. **Look-alike**: a uniform numeric column whose hits are explained by chance. No masking. Recorded for the reviewer.
6. **Mixed**: any other column with validated in-text hits. Found IDs are replaced in place.
7. **Clear**: no class and zero hits. Only these columns may show value statistics (spec section 5, AC 4).

Output per column in `ctx.columns` (so in `columns.json`): `pii_class`, `pii_basis` (list such as `header_hint`, `value_share`, `neighbour_ifsc`, `shape_only`), `masking_action` (the class default), `action_source: default`, `needs_review`, `quality_flags`, and `pii_stats` (counts only).

### 1.3 Level B: cell-level scan (free-text and mixed columns only)

1. Polars marks candidate cells: cells where any class `text` pattern occurs. On the test tape that is 24,844 of 500,000 remarks cells.
2. The text scanner runs on candidate cells only. It returns spans: start, end, class.
3. Validators run per span (Verhoeff for Aadhaar, digit rule for mobile).
4. Overlaps are resolved (section 4).
5. In Inspect only counts are kept. In Apply the `mask` step runs the same scan and replaces in the same pass. Nothing per cell is stored between the two phases.

### 1.4 Where Presidio is used, exactly (design as decided, D8)

| Part | Used | Detail |
|---|---|---|
| Pattern definitions | Ours | `recognisers.yaml` is the single source. Presidio's stock India patterns are not used as they are. Its PAN recogniser ships two weak patterns (scores 0.1 and 0.01) that hit 1,941 of 3,542 email cells and 358 of 5,000 address cells in the test. Its Aadhaar pattern takes any 12 digits. |
| Recogniser objects | Presidio | `PatternRecognizer` objects built from our YAML at start-up. |
| Verhoeff | Both | Presidio's `InAadhaarRecognizer` validator in the text scan. A Polars expression for column counts. A test proves the two agree (they agreed on 200,000 random numbers). |
| In-text scan | Presidio | `AnalyzerEngine(registry=ours, nlp_engine=NoOpNlpEngine, supported_languages=["en"], log_decision_process=False)`, on candidate cells only. |
| Anonymiser | Presidio | `AnonymizerEngine` with the `custom` operator (our keyed token function), `mask` (IFSC branch) and `replace` (redact marker). |
| Not used | | `presidio-structured` (version 0.0.10), any spaCy model, the context enhancer (it needs tokens, the no-op engine gives none), the stock `hash` operator (salted SHA-256, full hex digest, not a keyed HMAC), `encrypt` (reversible, so forbidden by D2), the stock `EmailRecognizer` and `PhoneRecognizer`. |
| Heavy lifting | Polars | All column-level counts, the candidate filter, Verhoeff for columns, normalisation before hashing, the token join. |

The scanner sits behind one interface, so the choice in 1.6 changes one file:
```
TextScanner.scan(text: str) -> list[Span]        # Span(start, end, pii_class)
TextScanner.replace(text: str, spans, render) -> str
```
Two implementations are specified: `PresidioScanner` (D8 as decided) and `NativeScanner` (Python `re`, same YAML patterns, same validators).

### 1.5 Checks on the Presidio setup (real install)

- **No spaCy model.** `spacy.util.get_installed_models()` returns an empty list. No `en_core_*` module is loaded. The engine is built with `NoOpNlpEngine`, which ships in 2.2.366. Note: the spaCy library (20 MB) is still imported, because the no-op engine uses `spacy.tokens.Doc`.
- **Never build `AnalyzerEngine()` with no arguments.** The default builds a spaCy engine and tries to fetch a model.
- **Network.** I replaced `socket.connect` and `getaddrinfo` with guards that record and refuse.
  - Our registry with an offline email validator: 0 attempts.
  - Stock `EmailRecognizer`: 2 attempts on first use (`publicsuffix.org`, `raw.githubusercontent.com`). It comes from `tldextract`, which tries to refresh the public suffix list, then falls back to its bundled copy and logs a traceback. With the network off this is a delay and a noisy log, not a failure. The design does not use the stock email recogniser.
- **Logging.** With all three Presidio loggers at DEBUG, 14,800 cells produced a 10.7 MB log holding none of the planted values. `log_decision_process=True` can log tokens when a real NLP engine is present. It stays off, and a test asserts it.
- **Footprint.**

| | Packages | Size of installed files | Import time | Memory after import |
|---|---|---|---|---|
| Polars 2.2.0 + PyYAML 6.0.4 | 3 | 155.8 MB | 0.25 s | 66 MB |
| Plus presidio-analyzer and presidio-anonymizer 2.2.366 | 57 | 268.2 MB | plus 1.16 s warm (11.7 s on first run, before bytecode is cached) | 145 MB |
| Difference | plus 54 | plus 112 MB | | plus 80 MB |

Largest additions: phonenumbers 21.9 MB, spaCy 20.4 MB, numpy 19.5 MB, cryptography 11.0 MB. Full list in section 9.

### 1.6 Does Presidio earn its place? Evidence for the owner

Test: 14,800 synthetic remarks cells, 10,400 planted IDs in 21 formats, plus look-alikes. One seeded run. Counts move by a few between seeds.

| | Own patterns + validators | Presidio, pattern-only, score threshold 0.3 |
|---|---|---|
| PAN recall / false alarms | 1,200 of 1,200 / 0 | 1,200 of 1,200 / 0 (2,602 false alarms with no threshold) |
| Aadhaar recall / false alarms | 1,595 of 1,600 (5 masked as mobile) / 39 | 1,600 of 1,600 / 110 |
| Mobile recall / false alarms | 5,600 of 5,600 / 403 | 5,600 of 5,600 / 1,015 |
| Email, IFSC | all found, 0 false alarms | all found, 0 false alarms (IFSC is our own pattern in both) |
| Speed | 5.3 µs per cell | 109 to 156 µs per cell |
| A `91` plus mobile number that passes Verhoeff by chance | Labelled mobile, same token as the mobile column | Labelled Aadhaar (score 1.0 beats 0.4), so a different token |

What Presidio adds in this mode:
- A Verhoeff function (about 30 lines).
- `phonenumbers`-based phone matching. It caught 5 unusual formats that my first strict pattern missed. A grouped pattern (section 2) then matched all of them. It also flags landline-shaped numbers, which the spec does not ask for (198 of 400 ten-digit references starting 1 to 5).
- Ready recognisers for classes the spec leaves for later (voter id, passport, GSTIN, vehicle registration).
- A known name.

What it costs:
- 54 packages and 112 MB in the image, including the spaCy library and numpy.
- A network attempt unless the email recogniser is replaced.
- Weak stock patterns that need a threshold, and a tie-break we must override.
- Our patterns, our tie-break and our token function are needed anyway. Presidio becomes a wrapper around a regex loop on about 5% of one kind of column.

Options:
- **A. As decided (D8).** Presidio at run time, used as in 1.4.
- **B. Recommended.** `NativeScanner` at run time, no new run-time package. Presidio in the dev dependency group only. A CI test checks that every span Presidio's shipped recognisers find in the synthetic set is also masked by ours. The Docker image is built without the dev group.
- **C.** No Presidio at all.

Trade-off of B against A: the pack can no longer say "detection by Presidio". It can say "cross-checked against Presidio 2.2.366 on the synthetic set". This is a business question (section 13, B6).

---

## 2. Per-class detection rules

### 2.1 Proposed `config/pii/recognisers.yaml`

One pattern dialect for `cell` and `text`: every pattern must compile in both Rust regex (Polars) and Python `re`, and match the same text in both.
- No lookaround, no back-references, no inline flags. Letter classes are written out (`[A-Za-z]`), because case-insensitive matching differs slightly between the two engines.
- `{B}` is a placeholder for an ASCII word boundary. The loader expands it to `(?-u:\b)` for Polars and `(?a:\b)` for Python.
- Why not plain `\b`: measured, the two engines disagree when an ID touches an Indic combining mark. Rust counts the mark as a word character, Python does not. With plain `\b` Rust missed a mobile number glued to Tamil text. With `{B}` both engines found it, and they agreed on all five classes over 14,807 cells.
- Patterns marked `engine: polars` are used only for column features and may use Unicode classes.

```yaml
version: 0.1.0

column_rules:
  tag_with_header_hint: 0.20      # (shape + damaged) / non_null, header names the class, validator not required
  tag_without_header_hint: 0.90   # (valid + damaged) / non_null, value evidence alone
  min_non_null_without_hint: 20   # too few cells: tag only with a header hint
  uniform_numeric_share: 0.95     # bare digit strings of one length: an identifier column
  lookalike_min_shape_cells: 30

classes:
  pan:
    label: PAN
    kind: pattern
    token_prefix: PAN
    header_hints: [pan, pan no, pan number, pan card, pancard, permanent account number]
    header_blocks: [flag, status, verified, received, available, date, type]
    cell: '^[A-Za-z]{3}[ABCFGHJLPTabcfghjlpt][A-Za-z][0-9]{4}[A-Za-z]$'
    text: '{B}[A-Za-z]{3}[ABCFGHJLPTabcfghjlpt][A-Za-z][0-9]{4}[A-Za-z]{B}'
    validators: []
    normaliser: pan/v1              # trim, upper
    damaged_shapes: []
    default_action: token
    text_action: token

  aadhaar:
    label: Aadhaar
    kind: pattern
    token_prefix: AADHAAR
    header_hints: [aadhaar, aadhar, adhaar, adhar, uid, uidai, aadhaar no, aadhaar number]
    header_blocks: [flag, status, verified, consent, date, type]
    cell: '^[2-9][0-9]{3}[ \-]?[0-9]{4}[ \-]?[0-9]{4}$'
    text: '{B}[2-9][0-9]{3}[ \-]?[0-9]{4}[ \-]?[0-9]{4}{B}'
    validators: [verhoeff]
    normaliser: aadhaar/v1          # trim, remove spaces and hyphens
    column:
      min_checksum_share: 0.95      # of cells with the 12-digit shape. Needed only when the header gives no hint
      lookalike_checksum_share: 0.25  # at or below this, and no header hint: not Aadhaar
    damaged_shapes:
      - id: sci_notation
        cell: '^[0-9](?:\.[0-9]{1,14})?E\+11$'
      - id: float_suffix
        cell: '^[2-9][0-9]{11}\.0+$'
    default_action: token
    text_action: token

  mobile:
    label: Mobile
    kind: pattern
    token_prefix: MOBILE
    header_hints: [mobile, mobile no, mobile number, phone, phone no, contact no, contact number, cell, cell no, alt mobile, alternate mobile, whatsapp]
    header_blocks: [id, loan, account, a c, cif, customer id, application, ref, reference, flag, status, verified, dnd]
    cell: '^(?:\(\+91\)[ \-]?|\+91[ \-]?|91[ \-]?|0[ \-]?)?[6-9](?:[0-9]{9}|[0-9]{4}[ .\-][0-9]{5}|[0-9]{2}[ .\-][0-9]{3}[ .\-][0-9]{4}|[0-9]{3}[ .\-][0-9]{3}[ .\-][0-9]{3})$'
    text: '(?:\(\+91\)[ \-]?|\+91[ \-]?|{B}91[ \-]?|{B}0[ \-]?|{B})[6-9](?:[0-9]{9}|[0-9]{4}[ .\-][0-9]{5}|[0-9]{2}[ .\-][0-9]{3}[ .\-][0-9]{4}|[0-9]{3}[ .\-][0-9]{3}[ .\-][0-9]{3}){B}'
    validators: [in_mobile_digits]  # after normalising: 10 digits, first digit 6 to 9
    normaliser: mobile/v1
    column:
      value_only_leading_digit_spread: {digits_needed: 3, min_share_each: 0.05}
    damaged_shapes:
      - id: float_suffix
        cell: '^[6-9][0-9]{9}\.0+$'
      - id: sci_notation
        cell: '^9(?:\.[0-9]{1,14})?E\+11$'   # 91 + mobile shown by Excel
    default_action: token
    text_action: token

  email:
    label: Email
    kind: pattern
    token_prefix: EMAIL
    header_hints: [email, e mail, email id, mail id, email address]
    header_blocks: [flag, status, verified, sent, date]
    cell: '^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$'
    text: '{B}[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}{B}'
    validators: []
    normaliser: email/v1            # trim, lower
    damaged_shapes: []
    default_action: token
    text_action: token

  ifsc:
    label: IFSC
    kind: pattern
    token_prefix: IFSC
    header_hints: [ifsc, ifsc code, ifs code, bank ifsc]
    header_blocks: [flag, status, verified]
    cell: '^[A-Za-z]{4}0[A-Za-z0-9]{6}$'
    text: '{B}[A-Za-z]{4}0[A-Za-z0-9]{6}{B}'
    validators: []                  # bank_code_in_list is available, off (question B7)
    bank_codes: {mode: off, file: config/pii/ifsc_bank_codes.yaml}
    normaliser: ifsc/v1             # trim, upper
    damaged_shapes: []
    default_action: partial         # keep bank code, mask branch
    partial: {keep_first: 5, mask_char: '*'}   # HDFC0******
    text_action: partial

  bank_account:
    label: Bank account
    kind: header_led
    token_prefix: ACCT
    header_hints: [account no, account number, bank account, bank account no, a c no, acc no, acct no, beneficiary account, repayment account, savings account, sb account]
    header_blocks: [loan, lan, customer id, cif, mobile, phone, pin, amount, balance, type, status, flag, name, holder]
    cell: '^[0-9]{9,18}$'
    requires_any: [header_hint, {neighbour_class: ifsc, within_columns: 2, min_share: 0.95}]
    validators: []
    normaliser: bank_account/v1     # trim, remove spaces and hyphens, keep leading zeros
    damaged_shapes:
      - id: sci_notation
        cell: '^[0-9](?:\.[0-9]{1,14})?E\+(?:0?[89]|1[0-7])$'
      - id: float_suffix
        cell: '^[0-9]{9,18}\.0+$'
    default_action: token
    text_action: none               # question B10

  name:
    label: Name
    kind: header_led
    token_prefix: NAME
    header_hints: [name, customer name, cust name, cust nm, full name, first name, last name, middle name, fname, lname, borrower, applicant, co applicant, guarantor, nominee, father, mother, spouse, husband, wife, proprietor, director, contact person, account holder, beneficiary name, manager name, employee name, agent name, collector name]
    header_blocks: [bank name, branch name, product name, scheme name, file name, city, state, district, user name, login]
    review_hints: [company name, employer, firm name, dealer name, builder name]   # may be a person: flag, do not tag
    shape:
      name_cell: '^\p{L}[\p{L}\p{M} .''\-]{1,59}$'   # engine: polars
      min_name_shape_share: 0.80
      avg_tokens: [1.2, 5.0]
      max_digit_cell_share: 0.05     # no minimum on distinct values: a small file may hold one name
    shape_only:                      # no header hint: tag, but ask for review
      min_name_shape_share: 0.90
      avg_tokens: [1.8, 4.0]
      min_distinct: 100
      min_distinct_ratio: 0.01
    normaliser: name/v1              # trim, collapse spaces, casefold
    default_action: token

  address:
    label: Address
    kind: header_led
    token_prefix: ADDR
    header_hints: [address, addr, add1, add2, add3, address line, residence, res address, permanent address, communication address, office address, street, locality, landmark]
    header_blocks: [email, e mail, ip, flag, proof, type, verified]
    shape:
      min_avg_tokens: 3.0
      min_avg_len: 15
      min_digit_cell_share: 0.30
      keywords: [road, rd, street, st, nagar, colony, sector, flat, plot, door, near, opp, post, dist, village, lane, cross, main, layout, apartment, floor, block, phase, salai, marg, chowk, bazaar]
      min_keyword_or_pin_share: 0.30
    shape_only: {min_keyword_share: 0.50, min_avg_tokens: 4.0}
    normaliser: address/v1
    default_action: redact

  free_text:
    label: Free text
    kind: free_text
    header_hints: [remarks, remark, comments, comment, notes, note, narration, description, reason, feedback, observation, follow up, disposition, call summary]
    shape: {min_avg_tokens: 3.0, min_avg_len: 15}
    scan_classes: [email, pan, aadhaar, mobile, ifsc]
    quality_flags: [may_hold_names]
    default_action: replace_found    # question B1: the spec says two different things

  mixed:
    label: Mixed content
    kind: mixed
    scan_classes: [email, pan, aadhaar, mobile, ifsc]
    quality_flags: [may_hold_names]
    default_action: replace_found

  quasi_dob:
    label: Date of birth
    kind: quasi
    header_hints: [dob, date of birth, birth date, birthdate, d o b]
    shape: {min_date_shape_share: 0.80}
    default_action: keep             # flag only
  quasi_pin_code:
    label: PIN code
    kind: quasi
    header_hints: [pin, pincode, pin code, postal code, zip]
    cell: '^[1-9][0-9]{5}$'
    min_share: 0.80
    default_action: keep
  quasi_gender:
    label: Gender
    kind: quasi
    header_hints: [gender, sex]
    domain: [M, F, MALE, FEMALE, T, TRANSGENDER, O, OTHER, OTHERS]
    min_share: 0.80
    default_action: keep

text_overlap:
  rule: longest_span_first
  class_priority: [email, pan, aadhaar_grouped, mobile, aadhaar_solid, ifsc]
```

Header matching: lower-case the header, turn every non-alphanumeric run and every camel-case break into a space, then match hint tokens as whole tokens in order. `pan_no` matches `pan`. `company` and `span` do not. A header that matches a block word is not a hint (`pan_verified_flag`).

The role dictionary (slice 2a) also has header synonyms. A role may carry a `pii_class`. A hint from either list counts. A test fails if the two lists disagree (technical question T1).

### 2.2 Rules per class

**Column tag rule for pattern classes (PAN, Aadhaar, mobile, email, IFSC).**
- `shape` = cells where the whole cell matches the class `cell` pattern. `valid` = shape cells that also pass the validator. `damaged` = cells that match a damaged shape.
- With a header hint: `support = (shape + damaged) / non_null`. Tag when `support >= 0.20`. The validator is not required here. When the header says Aadhaar and the cells are 12 digits, the column is masked even if the checksums fail. Cells that fail get the `INVALID` token. If fewer than 95% of shape cells validate, the column is also marked `needs_review`.
- Without a hint: `support = (valid + damaged) / non_null`. Tag when `support >= 0.90` and `non_null >= 20`, and mark `needs_review`.
- Damaged cells count only together with a header hint or at least one valid cell.
- Reason for the split: with a header, over-masking is the safe mistake. Without one, the checksum is the only thing that separates an Aadhaar from a loan number.
- A column gets one class. If two pass: the header hint wins, then the higher support, then this order: email, pan, ifsc, aadhaar, mobile.

| Class | Detection | Damaged values | Expected false positives and the tie-break |
|---|---|---|---|
| **PAN** | Ten characters: 3 letters, a holder-type letter from `A B C F G H J L P T`, 1 letter, 4 digits, 1 letter. Case-insensitive. No checksum is published, so none is applied. | Excel does not damage it. Lower case and stray spaces are normal variants. | Ten-character codes with the same shape. Rare. A PAN inside a GSTIN is not found (no word break before it). See B11. |
| **Aadhaar** | 12 digits, first digit 2 to 9, optional single space or hyphen between groups of 4, Verhoeff must pass. | `4.12346E+11` and `412345678901.0` count as damaged. The column is still tagged. The cell is not repaired. Scenario 3: 1,800 damaged cells, the rest valid, so support is near 1.0 and the tag holds. | 12-digit loan numbers, UPI reference numbers. 1 in 10 random 12-digit numbers passes Verhoeff: measured 49,768 of 500,000 (9.95%). Tie-break when the header gives no hint: among cells with the 12-digit shape, if 95% or more pass the checksum it is Aadhaar. If 25% or fewer pass (with at least 30 shape cells) it is a look-alike and no cell is masked. Between the two: tag as Aadhaar and mark `needs_review`. A real Aadhaar column measured 100.00% (483,252 of 483,252). |
| **Mobile** | Optional `+91`, `(+91)`, `91` or `0`, then 10 digits with first digit 6 to 9. Allowed groupings: solid, 5-5, 3-3-4, 4-3-3, with one space, dot or hyphen. | `9876543210.0` and `9.19877E+11` count as damaged. | (a) 10-digit customer or account numbers that start 6 to 9. Tie-break: a header block word stops the tag. Without any header hint, value evidence needs support of 0.90 and at least 3 of the leading digits 6, 7, 8, 9 each on 5% of cells. A sequential id series fails that and becomes a look-alike. (b) A mobile written `91XXXXXXXXXX` has the Aadhaar shape. In a real mobile column 49,665 of 500,000 cells had it and 4,966 passed Verhoeff. The column rule keeps the whole column as mobile (mobile support 1.00, Aadhaar checksum share 0.10). |
| **Email** | One `@`, a domain with at least one dot, alphabetic top-level part of 2 or more letters. | None typical. | UPI ids have no dot after the `@`, so they are not emails. A UPI id with a mobile before the `@` gets the mobile masked (400 of 400 in the test). |
| **Bank account** | Header-led. 9 to 18 digits. Tag when the header names an account and digit support is 0.80 or more. With no header hint: tag only when digit support is 0.95 or more and an IFSC column sits within 2 columns, and mark `needs_review`. | Scientific notation (exponent 8 to 17), `.0` suffix. Lost leading zeros and 15-digit truncation cannot be told from valid numbers. Slice 2a's Excel damage checks report them. | Loan numbers, CIF numbers, application numbers, mobiles. Tie-break: the header decides. With an account header the column is a bank account even if every cell looks like a mobile. With no header, mobile wins when the mobile value rule passes. Both are tokenised, so only the label differs. |
| **IFSC** | 4 letters, a zero, 6 letters or digits. Case-insensitive. Shape only (see below). | None typical. A letter O in place of the zero fails the shape. It is not repaired. | 11-character codes with a zero in fifth place. Rare. |
| **Name** | Header hint plus shape: 80% of cells are letters, spaces, dots, apostrophes or hyphens. Average 1.2 to 5 tokens. Under 5% of cells hold a digit. | Not applicable. | Value shape alone cannot tell a name from a code or a city. Measured: a product-code column scored 1.000 on the name shape, the same as the name column. So a header is needed. Without a header, the shape-only rule tags long, high-variety two-token columns and marks them `needs_review`. Organisation names in such a column will be over-masked. |
| **Address** | Header hint plus shape: average 3 or more tokens, 15 or more characters, digits in 30% of cells, and an address keyword or a 6-digit PIN in 30% of cells. | Not applicable. | A long remarks column that mentions places. With no header it is treated as free text, which is also masked. |
| **Free text** | Header hint, or average 3 or more tokens and 15 or more characters when it is not a name or address. Every cell is scanned for the five pattern classes. Flag `may_hold_names`. | A damaged number inside text is not recognised as an ID. Stated limit. | 12-digit ticket numbers (1 in 10 passes Verhoeff: 39 of 400 in the test). 10-digit references starting 6 to 9 (all 400 flagged as mobile, nothing can tell them apart). These are over-masked. Recall comes first. |
| **Quasi-identifiers** | DOB: header plus date shape in 80% of cells. PIN code: header plus 6 digits. Gender: header plus a small domain. | Not applicable. | Flag only. No cell changes. No reason needed for the default. |

**Honest limits for name and address.**
- A name column with a meaningless header is found only by the shape-only rule, which is weak. A branch-manager column with 900 distinct names in 500,000 rows fails the variety test and needs its header.
- Names and addresses inside free text are not detected. The spec already states this.
- Organisation names cannot be told from person names by shape.

**IFSC bank code list.**
- Source: RBI publishes the NEFT and RTGS branch lists as spreadsheets on rbi.org.in. The `razorpay/ifsc` project repackages them.
- Size: 1,511 four-letter bank codes in that project's `banknames.json` today. About 10.6 KB as a list. The full branch list is far larger and is not needed.
- Licence: the project's code is MIT. Its README says "The dataset itself is under public domain". That is the maintainers' statement, not RBI's. The codes are facts, but a vendored data file should have a licence view from the owner.
- It also goes stale when banks merge.
- Proposal: **shape only in v0.1.** The `bank_code_in_list` validator and the `mode` switch exist in config, set to off. If the owner approves a list later it only marks unknown codes as not validated. It never unmasks a cell. See B7.

### 2.3 Measured shape features (500,000 rows)

| Column | Distinct % | Name-shape share | Avg tokens | Avg length | Cells with a digit | Address keyword | 6-digit PIN |
|---|---|---|---|---|---|---|---|
| customer name | 4.80 | 1.000 | 2.20 | 12.7 | 0.000 | 0.000 | 0.000 |
| branch manager name | 0.18 | 1.000 | 2.00 | 12.3 | 0.000 | 0.000 | 0.000 |
| address | 100.00 | 0.000 | 6.07 | 33.2 | 1.000 | 1.000 | 1.000 |
| collector remarks | 4.97 | 0.570 | 4.39 | 27.8 | 0.050 | 0.000 | 0.000 |
| product code | 0.00 | 1.000 | 1.00 | 2.2 | 0.000 | 0.000 | 0.000 |

These are from my own generator, so they only show the features separate the easy cases. Slice 1's generator must be harder (section 8.5).

---

## 3. Token design

### 3.1 Function

```
message = "prepgate/token/v1" 0x00 workspace_id 0x00 pii_class 0x00 normalised_value (UTF-8)
digest  = HMAC-SHA256(workspace_key, message)
token   = PREFIX "_" the first 12 characters of lower(base32(digest)) that do not read as an ID (twelve at a time)
```
- The key comes from `ctx.secrets.get_workspace_key(ctx.workspace_id)`. It is read once inside the `mask` step, held in a local variable, never put on `ctx`, never logged.
- **Domain separation by class.** The same 10 digits as a mobile and as an account number give different tokens.
- **Not by column.** The same mobile in `mobile`, `alt_mobile` and inside remarks gives the same token. Scenario 2 and scenario 4 both rely on this.
- **Workspaces.** Each workspace has its own key (AC 7). The workspace id is also in the message, so two workspaces that were given the same key by mistake still differ.
- **Version string.** A later change to the scheme cannot collide with v1.
- **One way.** Nothing is stored that maps a token back.

### 3.2 Normalisers (versioned, applied before hashing only)

| Id | Steps | Equal after normalising |
|---|---|---|
| `pan/v1` | trim, upper-case | `ABCPK1234L`, `abcpk1234l ` (scenario 2) |
| `aadhaar/v1` | trim, remove spaces and hyphens | solid, `1234 5678 9012` style, hyphen style |
| `mobile/v1` | trim, remove spaces, dots, hyphens, brackets. Then drop one `+91`, or `91` when 12 digits remain, or `0` when 11 digits remain | all eight formats in 2.1 |
| `email/v1` | trim, lower-case | case variants |
| `bank_account/v1` | trim, remove spaces and hyphens. Leading zeros are kept | spaced and solid |
| `ifsc/v1` | trim, upper-case | case variants |
| `name/v1`, `address/v1` | trim, collapse runs of white space to one space, casefold | case and spacing variants only |
| `generic/v1` | trim, collapse white space, casefold | used for cells that do not validate |

Normalising happens in Polars expressions. It is used only as the hash input. It is never written to the frame, so it is not a transform and needs no lineage event.

### 3.3 Alphabet and length

- Alphabet: RFC 4648 base32, lower case (`a` to `z`, `2` to `7`). From the standard library. No `0`, `1`, `8`, `9`, so no O and 0 or l and 1 mix-ups. Case-insensitive tools (Excel, SQL Server default collation) cannot merge two different tokens, which base62 would risk.
- The prefix plus underscore also stops re-detection. `PAN_...` has no word break after the underscore, so the PAN and Aadhaar patterns cannot match inside a token.

Chance that any two different values share a token, per class, per run (`n² / (2 × 32^L)`):

| Distinct values | 10 chars (50 bits) | 12 chars (60 bits) | 16 chars (80 bits) | 10 hex chars (40 bits) |
|---|---|---|---|---|
| 500,000 | 1 in 9,000 | 1 in 9 million | 1 in 10 trillion | 1 in 9 |
| 1 million | 1 in 2,300 | 1 in 2.3 million | 1 in 2.4 trillion | |
| 5 million | 1 in 90 | 1 in 92,000 | 1 in 97 billion | |

- **Pick: 12 characters.** Example: `PAN_k7q2m4xa9bcd` (16 characters in all).
- The spec example shows 10. At 10, a 5-million-value file has a 1 in 90 chance of merging two customers. See B4.
- **In-run check.** After hashing the distinct values of a class, the step asserts that the number of distinct tokens equals the number of distinct normalised values. If not: `EngineError(ErrorCode.TOKEN_COLLISION)` and the run fails. A collision can never pass silently. This check is free because both counts are in memory.

### 3.4 Cells that are damaged or do not validate

A column tagged with a class holds cells like `4.12346E+11`, a 9-character PAN, or stray text. Leaving them is a leak. `4.12346E+11` still shows the first 6 digits of an Aadhaar.

Recommended rule (business question B2):
- Every non-null cell in a PII column is masked, valid or not.
- A cell that validates: `AADHAAR_<12>`, hashed from the class normaliser.
- A cell that does not validate: `AADHAAR_INVALID_<12>`, hashed from `generic/v1` in the domain `aadhaar/invalid`.
- Nothing is repaired. No 12-digit value is rebuilt.
- Equal damaged cells get equal tokens. That is true to the file: they are equal in the file. The marker lets a later step leave them out of duplicate counts.
- For `partial`, a cell that does not validate also gets the `INVALID` token. Showing "the first five characters" of an unknown string is not safe.
- **Null stays null** under every action. Null markers were unified by `standardise` first, so `NA` in a PAN column is null, not a token.

### 3.5 Speed

1. Build the normalised key column as a Polars expression.
2. Take the distinct non-null keys.
3. Hash each distinct key once in Python with `hmac.digest` (one C call per value).
4. Join back with `how="left", maintain_order="left"`.

Measured on 500,000 rows, first with `hmac.new` and a copied prefix: PAN 405,452 distinct in 0.93 s, Aadhaar 413,760 in 1.02 s, mobile 424,834 in 0.89 s, worst case 500,000 distinct in 1.45 s. Then with `hmac.digest`: eight columns (2.32 million distinct values) in 4.22 s in total, joins included. The join took 0.03 to 0.06 s per column and kept row order.

The distinct-to-token frame is a local variable in one function. It is dropped when the function returns. It is never written, cached or attached to `ctx`.

### 3.6 Exact output per action

`<12>` means 12 token characters. Partial formats other than IFSC are proposals (B5).

| Class | token (default unless noted) | partial | redact | drop | keep |
|---|---|---|---|---|---|
| PAN | `PAN_<12>` | `***P******` (holder type only) | `[REDACTED]` | see B3 | unchanged, reason required |
| Aadhaar | `AADHAAR_<12>` | `********9012` (last 4) | `[REDACTED]` | | |
| Mobile | `MOBILE_<12>` | `******3210` (last 4) | `[REDACTED]` | | |
| Email | `EMAIL_<12>` | `***@example.com` (domain kept) | `[REDACTED]` | | |
| Bank account | `ACCT_<12>` | last 4 kept, rest `*`, length kept | `[REDACTED]` | | |
| IFSC | `IFSC_<12>` | **default:** `HDFC0******` | `[REDACTED]` | | |
| Name | **default:** `NAME_<12>` | not offered | `[REDACTED]` | | |
| Address | `ADDR_<12>` | not offered | **default:** `[REDACTED]` | | |
| Free text, mixed | not offered | not offered | `[REDACTED]` | | unchanged, reason required |
| Free text, mixed: `replace_found` | found IDs replaced in place, rest of the text unchanged (section 4) | | | | |
| Quasi-identifier | not offered | not offered | `[REDACTED]` | | **default:** unchanged, flag only, no reason needed |

- Any cell that does not validate in a pattern-class column: `<PREFIX>_INVALID_<12>` under token and partial, `[REDACTED]` under redact.
- `[REDACTED]` is one fixed string. It gives away no length.
- An action not offered for a class is refused before any cell changes: `EngineError(ErrorCode.ACTION_NOT_ALLOWED, column_index=n)`.
- **Keep on a PII class needs a reason** (AC 9, scenario 6). The check runs first, before any cell changes: `EngineError(ErrorCode.KEEP_NEEDS_REASON, column_index=n)`. The reason is trimmed and must not be empty. The reason itself is scanned with the text scanner. If it holds a pattern-class ID it is refused (`ErrorCode.KEEP_REASON_HAS_PII`), because the reason goes to lineage and the pack.

---

## 4. In-text replacement

Applies to `free_text` and `mixed` columns under `replace_found`.

Steps, per column:
1. Polars filters candidate cells with one combined pattern. Row indices are kept. The filter is the union of the class `text` patterns, expanded for Polars. A test proves that every cell the Python scanner would change is a candidate.
2. For each candidate cell, each class `text` pattern is run. Each match is validated (Verhoeff, mobile digits).
3. Overlaps are resolved:
   - The longer span wins. An email whose local part is a mobile number is one email.
   - Equal spans: the class priority in config. One special case: 12 solid digits starting `91` then 6 to 9 are read as a mobile with a country code, even when Verhoeff passes. A 4-4-4 grouped number that passes Verhoeff is read as Aadhaar. Reason: a `91` mobile that passes by chance (1 in 10) is far more common in remarks than an Aadhaar that starts `91` then 6 to 9 (about 1 in 200). And the mobile label gives the same token as the mobile column.
   - Kept spans never overlap.
4. Each kept span is rendered with its class `text_action`: a token for PAN, Aadhaar, mobile and email, `HDFC0******` for IFSC. The token is the same function and normaliser as for columns, so a number in remarks matches the same number in the mobile column.
5. The cell is rebuilt from the untouched pieces and the rendered spans. Text outside spans is byte-for-byte unchanged.
6. New values are written back by row index with `Series.scatter`. Row order cannot change.
7. Counts: cells changed, spans per class. No positions and no values leave the function.

Scenario 4: 312 remarks cells hold a mobile. After Apply those 312 cells hold `MOBILE_<12>` in place, the other cells are unchanged, the column carries `may_hold_names`.

Measured: 24,844 candidate cells of 500,000 scanned and replaced in 0.16 s. 17,277 cells changed.

**Stated limits (they go to `findings.json` for the pack):**
- Names and addresses inside text are not detected.
- A bare account number in text cannot be told from any other number (B10).
- Landlines and UPI ids are outside the eight classes (B12).
- IDs with unusual breaks are missed, for example a PAN typed with spaces inside it.
- Digits written in other scripts or in words are missed.
- A 12-digit number that passes Verhoeff by chance, and a 10-digit reference starting 6 to 9, are masked although they are not PII.

---

## 5. The `standardise` step

### 5.1 Order

Apply runs `standardise → mask → score`. Reasons for `standardise` first:
- Null markers must be unified before masking. Otherwise `NA` in a PAN column becomes a token.
- Trimming first means the detector's view in Inspect and the masker's input in Apply are the same.
- Checks that give the "after" score must see standardised values.
- Collections readiness is scored on contact fields before masking (spec section 8). So the post-fix check results for mobile, DPD and outstanding amount must be taken after `standardise` and before `mask`. Proposal: Apply re-runs the `check` step between the two (technical question T2). As a second source, `mask` writes `cells_valid` and `cells_not_validated` per PII column to `columns.json`.

### 5.2 What "lossless" means here

- A fix may change how a value is written. It may not change what the value says.
- Nothing is guessed. If a fix would need a guess, the cell is left exactly as it was and counted.
- Each fix works cell by cell. No row is dropped, no null is filled, no ID digit is touched.
- The raw file's SHA-256 is kept (slice 2a), so the starting point is fixed.
- A date re-format is lossless in this sense: the same calendar date, written in ISO form. Padding (`3/4` against `03/04`) is not kept. The lineage event records the source format.

### 5.3 The safe fixes

Proposed `config/standardise/safe_fixes.yaml`:

```yaml
version: 0.1.0
null_markers: ["", "NA", "-", "NULL"]      # spec section 5. Compared after trim, case-insensitive
trim_chars: [" ", "\t", "\r", "\n", " ", "​", "﻿"]
fixes:
  - id: STD-TRIM
    applies_to: all_columns
  - id: STD-NULL
    applies_to: all_columns
  - id: STD-DATE
    applies_to: {type: [date], pii_class_not: [pan, aadhaar, mobile, email, bank_account, ifsc, name, address, free_text, mixed]}
    target_format: "%Y-%m-%d"
    unambiguous_formats: ["%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%d-%B-%Y", "%d %B %Y", "%Y/%m/%d"]
    numeric_formats: {dmy: ["%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"], mdy: ["%m/%d/%Y", "%m-%d-%Y", "%m.%d.%Y"]}
    min_evidence_cells: 1
  - id: STD-NUM-SEP
    applies_to: {type: [integer, decimal], role_not: [any_identifier]}
    groupings: [indian, western]
  - id: STD-NUM-CUR
    applies_to: {type: [integer, decimal], role_not: [any_identifier]}
    markers: ["₹", "Rs.", "Rs", "INR", "/-"]
  - id: STD-CODE
    applies_to: {role_in: [code_roles_from_the_role_dictionary]}
```

| Id | What it does | Why it is lossless | Never does |
|---|---|---|---|
| `STD-TRIM` | Removes leading and trailing white space, non-breaking space, zero-width space and BOM. | White space at the ends carries no value. | Does not touch inner spaces. |
| `STD-NULL` | A cell that is exactly a configured null marker becomes null. | The marker and null say the same thing: no value. The count per marker is in lineage. | Does not fill any null. Does not treat `0` or `N` as null. |
| `STD-DATE` | Rewrites a date to `YYYY-MM-DD`. Cell by cell for formats with a month name or a leading 4-digit year. For all-numeric formats, see the rule below. | Same calendar date. Source format recorded. | No two-digit years. No Excel serial numbers. No guessing. Unparsed cells stay exactly as they were. |
| `STD-NUM-SEP` | Removes thousands separators when the grouping is valid Indian (`12,50,000`) or Western (`1,250,000`). Text operation only. | Same number. Digits and decimals are kept as written. No float conversion, so no rounding. | A bad grouping (`12,5000`) is left alone. Leading zeros are never removed. |
| `STD-NUM-CUR` | Removes a leading currency marker or a trailing `/-`. Sets `unit: INR` in `columns.json`. | The unit moves from the cell to the column record. | Does not convert brackets to negatives. Does not touch percent signs. |
| `STD-CODE` | For columns whose confirmed role is a code: collapses inner white space runs and upper-cases. | Codes are case-insensitive labels. | No recoding. `Male` does not become `M`. |

Rules that hold for every fix:
- Number and date fixes never run on a PII-class column or on a column whose role is an identifier (loan id, customer id, account, PIN code). "Never repair a damaged ID" is enforced by this exclusion and by a test.
- All parsing is non-strict. A strict Polars parse puts sample values in its error text (section 10).
- Each fix is a Polars expression. Measured: trim plus null markers on 42 columns of 500,000 rows, with affected counts, 0.15 s.

**The date rule, and `03/04/2026`.**
1. Take the column's all-numeric date cells (`a/b/yyyy` with `/`, `-` or `.`).
2. Count cells where `a > 12` (proves day first) and cells where `b > 12` (proves month first).
3. Only day-first proof: the column is day-first. `03/04/2026` becomes `2026-04-03`.
4. Only month-first proof: the column is month-first. `03/04/2026` becomes `2026-03-04`.
5. No proof either way: every all-numeric cell is left untouched. `03/04/2026` stays `03/04/2026`. The column gets the flag `date_order_unproven`.
6. Proof both ways: every all-numeric cell is left untouched. Flag `date_order_conflict`.
7. A cell with a month name (`03-Apr-2026`) is always parsed. It does not count as proof for its numeric neighbours. Tested: `["03-Apr-2026", "03/04/2026"]` gives no proof, so the second cell stays.

The one assumption: all numeric dates in one column use one order. It is stated in the lineage event (`order_basis: column_evidence`). See B8 for letting the reviewer state the order.

### 5.4 Not done in v0.1, and said so

Bracket negatives, percent signs, two-digit years, Excel serial dates, `.0` suffixes, re-padding lost leading zeros, expanding scientific notation, recoding values, de-duplicating, capping outliers, renaming headers.

---

## 6. Masked export fidelity (AC 10)

**The claim.** Same rows, same columns, same order as the upload. A cell differs only if a lineage event names its column, and then only as that event's operation allows.

**How it is held, at frame level (this slice).**
- Ingest (2a) adds nothing to the frame that could reorder it. `standardise` and `mask` use only `with_columns`, `scatter` by row index, and a left join with `maintain_order="left"`. No `filter`, `sort`, `unique` or `group_by` on the working frame.
- **Shape guard.** `standardise` and `mask` each end with one shared helper. It compares height, column names and column order with the frame the step was given. Any difference raises `EngineError(ErrorCode.SHAPE_CHANGED)`. The 0a runner allows a step to add or drop a column if an event names it. This helper is stricter for these two steps, and it needs no change to the runner.
- **Change guard.** The 0a fingerprint check already fails a step that changes a column without an event.
- **Count guard.** For each event, `rows_affected` must equal the number of cells that differ in that column across the step. `mask` and `standardise` compute it from the actual before and after columns, not from intent.
- Drop does not remove the column in the recommended option (B3).

**How it is held, at file level.**
- The export is a new file written from the masked frame. It is never an edited copy of the upload. A copy could carry hidden sheets, comments, cached values or document properties that were never scanned.
- CSV: written with the dialect that ingest recorded (separator, quote character, line ending, BOM, encoding). Null is written as an empty field. Tokens and `[REDACTED]` are ASCII, so they fit any source encoding. Requirement on 2a: ingest records the dialect on `ctx`.
- XLSX: one sheet (the one chosen at upload), header row, **every cell written as text**. A numeric cell would let Excel drop leading zeros and cut numbers at 15 digits, which would damage untouched IDs. Cost: Excel shows numbers as text. See T3.
- Fidelity is defined through ingest: `ingest(export)` equals `ingest(upload)` in every cell that no lineage event covers.

**Tests.**
1. `test_masked_frame_has_same_rows_columns_and_order`: a row-number column added in the test survives every step in order.
2. `test_cells_differ_only_in_columns_named_by_lineage`: diff the ingested frame against the masked frame, column by column. The set of changed columns must equal the set named in lineage.
3. `test_changed_cell_count_equals_rows_affected`.
4. `test_csv_round_trip_keeps_untouched_cells`: write, re-ingest, compare. The fixture holds hard cells: leading zeros, 19-digit numbers, quotes, commas, line breaks inside a cell, a cell starting with `=`, Tamil text, `1E5`, `TRUE`.
5. `test_xlsx_round_trip_keeps_untouched_cells`: same fixture. I ran this today with xlsxwriter 3.3.4 and fastexcel 0.21.0: 100,008 rows by 42 columns, all cells equal after the round trip, 12.7 s to write, 1.6 s to read.
6. `test_token_join_keeps_row_order`: keys shuffled, order unchanged.
7. `test_shape_guard_fires`: a frame that lost a row, lost a column or changed column order makes the helper raise.

The CSV writer needs no new package. The XLSX writer needs one (xlsxwriter, BSD-2-Clause), and reading XLSX needs one (fastexcel, MIT). Those belong to slices 2a and 5a. So test 5 lands with the XLSX writer. Tests 1 to 4, 6 and 7 land in 3a.

---

## 7. Lineage events

Every event carries the 0a envelope: step, column, operation, parameters, rows affected, engine version, config hashes. Parameters below are examples. They hold counts, config strings and choices only. No parameter is ever taken from a cell.

**`detect_pii` (Inspect). Changes no cell. Events record decisions.**
```json
{"step":"detect_pii","column":"aadhaar_no","operation":"PII-TAG","rows_affected":0,
 "parameters":{"pii_class":"aadhaar","basis":["header_hint","value_share"],"non_null":97100,"cells_valid":95300,
  "cells_damaged":1800,"damaged_shapes":["sci_notation"],"support":1.0,"checksum_share":1.0,
  "default_action":"token","needs_review":false,"recognisers_version":"0.1.0"}}
{"step":"detect_pii","column":"loan_account_no","operation":"PII-LOOKALIKE","rows_affected":0,
 "parameters":{"resembles":"aadhaar","shape_cells":100000,"checksum_share":0.0995,"rule":"checksum_share_at_chance"}}
{"step":"detect_pii","column":"collector_remarks","operation":"PII-TAG","rows_affected":0,
 "parameters":{"pii_class":"free_text","basis":["header_hint","value_shape"],"cells_with_hits":312,
  "spans_mobile":312,"spans_pan":0,"spans_aadhaar":0,"spans_email":0,"spans_ifsc":0,"quality_flags":["may_hold_names"]}}
{"step":"detect_pii","column":null,"operation":"PII-SUMMARY","rows_affected":0,
 "parameters":{"columns_scanned":42,"columns_tagged":9,"columns_lookalike":2,"columns_mixed":0,"columns_clear":31,"scanner":"native/v1"}}
```

**`standardise` (Apply). One event per fix and column that changed at least one cell, plus a summary.**
```json
{"step":"standardise","column":"pan_no","operation":"STD-TRIM","rows_affected":9120,"parameters":{"fix_version":"0.1.0"}}
{"step":"standardise","column":"aadhaar_no","operation":"STD-NULL","rows_affected":2900,
 "parameters":{"markers":["","NA","-","NULL"],"case_sensitive":false}}
{"step":"standardise","column":"disbursal_date","operation":"STD-DATE","rows_affected":99988,
 "parameters":{"target_format":"%Y-%m-%d","order":"dmy","order_basis":"column_evidence","cells_proving_day_first":57140,
  "cells_proving_month_first":0,"source_formats":["%d/%m/%Y","%d-%b-%Y"],"cells_left_untouched":12}}
{"step":"standardise","column":"sanction_date","operation":"STD-DATE-SKIPPED","rows_affected":0,
 "parameters":{"reason":"date_order_unproven","cells_left_untouched":100000}}
{"step":"standardise","column":"sanctioned_amount","operation":"STD-NUM-SEP","rows_affected":100000,
 "parameters":{"groupings":["indian"],"cells_left_untouched":0}}
{"step":"standardise","column":null,"operation":"STD-SUMMARY","rows_affected":0,
 "parameters":{"columns_examined":42,"fixes_enabled":["STD-TRIM","STD-NULL","STD-DATE","STD-NUM-SEP","STD-NUM-CUR","STD-CODE"],"rows_in":100000,"rows_out":100000}}
```

**`mask` (Apply). One event per column with an action.**
```json
{"step":"mask","column":"pan_no","operation":"MASK-TOKEN","rows_affected":95000,
 "parameters":{"pii_class":"pan","action_source":"default","token_scheme":"hmac-sha256/b32/12/v1","normaliser":"pan/v1",
  "cells_valid":94988,"cells_not_validated":12,"distinct_tokens":81250,"nulls_unchanged":5000}}
{"step":"mask","column":"ifsc_code","operation":"MASK-PARTIAL","rows_affected":100000,
 "parameters":{"pii_class":"ifsc","action_source":"default","keep_first":5,"mask_char":"*","cells_valid":100000,"cells_not_validated":0}}
{"step":"mask","column":"address","operation":"MASK-REDACT","rows_affected":100000,
 "parameters":{"pii_class":"address","action_source":"default","marker":"[REDACTED]"}}
{"step":"mask","column":"collector_remarks","operation":"MASK-TEXT-REPLACE","rows_affected":312,
 "parameters":{"pii_class":"free_text","action_source":"default","spans_mobile":312,"spans_pan":0,"spans_aadhaar":0,
  "spans_email":0,"spans_ifsc":0,"scanner":"native/v1","limit":"names_and_addresses_in_text_not_detected"}}
{"step":"mask","column":"branch_manager_name","operation":"MASK-KEEP","rows_affected":0,
 "parameters":{"pii_class":"name","action_source":"user","reason":"<the reason the reviewer typed>"}}
{"step":"mask","column":null,"operation":"MASK-RESIDUAL-SCAN","rows_affected":0,
 "parameters":{"columns_scanned":42,"columns_with_validated_hits":1,"hits_in_kept_columns":0,"hits_in_lookalike_columns":9950}}
```

- `MASK-RESIDUAL-SCAN` is a last read-only Polars pass over the masked frame for validated pattern hits. It costs about 1.4 s on 500,000 rows. Its per-column counts go to `findings.json`. Slice 4a's gates "no unmasked direct identifiers" read them.
- The key never appears. A key check value is optional (T5).

---

## 8. The recall and precision gate (spec section 7, AC 6)

### 8.1 Definitions

A planted item is **found** only when it is fully masked by the default actions. The gate reads the detection output of Inspect. A second test checks the masked output of Apply (8.4).

**Column level** (all classes).
- True positive: a column the manifest marks as class C, tagged as class C.
- Masked under another class: tagged, but with a different PII class. Safe, counted apart, shown in the report.
- Miss: not tagged with any class that masks it.
- False positive: a column tagged C that the manifest does not mark as PII. The manifest's look-alike label gives the reason.

**Cell level, structured columns** (PAN, Aadhaar, mobile, email, IFSC, bank account).
- Planted cells: every non-null cell of a planted class column. Valid variants and damaged cells are both counted, with separate totals.
- Found: the cell's column is tagged with a class whose default action changes the cell, or the cell is covered by an in-place replacement.
- False positive: a cell flagged for masking that is not planted PII, for example a loan number in a column wrongly tagged.

**Span level, free text** (PAN, Aadhaar, mobile, email, IFSC).
- Planted span: class, row, character start and end.
- Found: one detected span covers the whole planted span, whatever class it was given. A different class is counted as "masked under another class".
- Miss: no detected span, or a detected span that covers only part of it. A partial cover leaks digits, so it is a miss.
- False positive: a detected span that overlaps no planted span.

**Formulas**, per class and level:
- `recall = found / planted`
- `precision = detections that hit planted PII / all detections`
- `label accuracy = found under the right class / found`. Reported, not gated.

### 8.2 Thresholds, from config

Proposed `config/pii/gate.yaml`:

```yaml
version: 0.1.0
recall:
  pattern_structured_cells_min: 0.99   # per class: pan, aadhaar, mobile, email, ifsc, bank_account
  pattern_text_spans_min: 0.99         # per class: pan, aadhaar, mobile, email, ifsc
  name_address_columns_min: 0.95       # per class
precision:
  columns_min: 0.95                    # per class
  pattern_cells_and_spans_min: 0.95    # per class, structured cells and text spans pooled
  text_spans_min: null                 # reported only, until B9 is answered
evidence:                              # the gate fails if the fixture set plants fewer than this
  min_planted_cells_per_class: 1000
  min_planted_spans_per_class: 200
  min_planted_columns_per_class: 20
  min_lookalike_columns: 20
  min_lookalike_spans: 200
not_gated_variants: [name_in_text, address_in_text, bank_account_bare_in_text, pan_with_inner_spaces, landline, upi_id]
```

Gate behaviour:
- It fails when any gated number is below its threshold.
- It fails when a planted count is below the `evidence` minimum. Zero found of zero planted is not a pass.
- It fails when a manifest names a class or variant the gate does not know.
- A control test turns one recogniser off and asserts the gate goes red. A gate that has never failed proves nothing.
- Thresholds are read from the file. A test edits a threshold and sees the result change with no code change.

### 8.3 The report the demo shows

`pii_gate_report.json`, counts only, built by a CLI command from a synthetic file and its manifest:

```json
{"report_version":"1.0","file_sha256":"...","recognisers_version":"0.1.0","gate_version":"0.1.0","passed":true,
 "rows":[
  {"class":"aadhaar","level":"structured_cells","planted":97100,"found":97100,"missed":0,"masked_under_other_class":0,
   "false_alarms":0,"recall":1.0,"precision":1.0,"threshold_recall":0.99,"gated":true},
  {"class":"aadhaar","level":"text_spans","planted":2485,"found":2485,"missed":0,"masked_under_other_class":12,
   "false_alarms":780,"recall":1.0,"precision":0.761,"gated_recall":true,"gated_precision":false},
  {"class":"name","level":"text_spans","planted":1500,"found":0,"missed":1500,"gated":false}],
 "missed_why":[{"class":"name","level":"text_spans","reason":"no_pattern_for_class","count":1500}],
 "false_alarm_why":[{"class":"aadhaar","level":"text_spans","reason":"lookalike:ticket_12_digits_checksum_by_chance","count":780}]}
```

Fixed reasons for a miss: `column_not_tagged`, `format_not_supported`, `partial_cover`, `damaged_in_text`, `no_pattern_for_class`, `checksum_failed`.
Fixed reasons for a false alarm: `lookalike:<kind from the manifest>`, `unlabelled`.
The demo table is this file: planted, found, missed, and why.

### 8.4 End-to-end check on the masked output

`test_no_planted_value_survives_masking`: for every planted cell and span in the manifest, read the raw value from the raw fixture at that position, then assert the masked cell at the same position does not contain it, in any normalised form. This uses values in memory only. On failure the test prints the class, column index and row index, never the value.

### 8.5 What this needs from the generator's manifest (slice 1)

Proposed shape. No raw value appears in the manifest. Positions and counts only.

```json
{
  "manifest_version": "1.0",
  "generator": {"name": "prepgate-synth", "version": "0.1.0", "seed": 20261127},
  "file": {"name": "nbfc_retail_100k.csv", "sha256": "...", "format": "csv", "encoding": "utf-8",
           "rows": 100000, "columns": 42, "row_index_base": 0, "span_unit": "unicode_code_points"},
  "columns": [
    {"index": 5, "header": "PAN No", "header_kind": "plain",
     "truth": {"kind": "pii", "class": "pan"},
     "cells": {"non_null": 95000, "null": 3000, "null_markers": 2000},
     "variants": {"upper": 85500, "lower_trailing_space": 9488, "invalid_length": 12},
     "damaged": {}},
    {"index": 6, "header": "aadhaar_no", "header_kind": "plain",
     "truth": {"kind": "pii", "class": "aadhaar"},
     "cells": {"non_null": 97100, "null": 0, "null_markers": 2900},
     "variants": {"solid": 57000, "spaced_4_4_4": 24000, "hyphen_4_4_4": 14300},
     "damaged": {"sci_notation": 1800},
     "damaged_rows_file": "nbfc_retail_100k.rows.jsonl"},
    {"index": 2, "header": "loan_account_no", "header_kind": "plain",
     "truth": {"kind": "lookalike", "resembles": "aadhaar", "lookalike_kind": "loan_number_12_digits_random"}},
    {"index": 16, "header": "collector_remarks", "header_kind": "plain",
     "truth": {"kind": "free_text"},
     "embedded": {"cells_with_pii": 312, "spans_total": 312,
                  "by_class": {"mobile": {"spans": 312, "variants": {"plain": 150, "plus91": 90, "split_5_5": 72}}},
                  "not_gated": {"name_in_text": 1500},
                  "lookalikes": {"ticket_12_digits": 400, "reference_10_digits_starting_1_to_5": 400, "amount_lakh_commas": 2000},
                  "spans_file": "nbfc_retail_100k.spans.jsonl"}}
  ],
  "totals": {"pii_columns": 9, "lookalike_columns": 2, "free_text_columns": 1}
}
```

`spans.jsonl`, one line per planted span or labelled look-alike:
```json
{"col": 16, "row": 30551, "class": "mobile", "variant": "plus91", "start": 41, "end": 54, "gated": true}
{"col": 16, "row": 771, "kind": "lookalike", "lookalike_kind": "ticket_12_digits", "start": 22, "end": 34}
{"col": 16, "row": 902, "class": "name_in_text", "start": 9, "end": 21, "gated": false}
```

Requirements on the generator:
1. Every column has a `truth`: `pii` with a class, `quasi`, `free_text`, `lookalike`, or `clean`.
2. Every format variant in section 2.1 is planted for each class, with counts. Variants the engine is not expected to find are planted too and marked `gated: false`.
3. Damaged cells are counted per shape, with their row indices in a side file.
4. Free-text spans carry row, class, variant, start and end. Units are stated in the manifest.
5. Row index means data rows, zero-based, header excluded. Column index is zero-based position in the file.
6. The same ID appears in several formats and several columns, and the manifest says where (for the token consistency test, scenario 2).
7. **Enough columns.** A 95% bar means nothing on 9 columns. The fixture set needs at least 40 name columns, 40 address columns and 20 columns of each pattern class across its files. A "column corpus" of about 10 small tapes (2,000 rows each) does this cheaply.
8. **Headers written independently.** The generator's header list must not be copied from `recognisers.yaml`. It must include abbreviations (`cust_nm`, `add1`), odd spacing and case, and some meaningless headers (`col_12`). Otherwise name and address recall is 100% by construction.
9. **Negative cases, so precision means something:**
   - Columns: 12-digit loan numbers and UPI reference numbers (about 10% pass Verhoeff). 10-digit sequential customer ids starting 6 to 9, with an id-style header. 10-digit numbers starting 1 to 5. 9 to 18 digit application and receipt numbers under non-account headers. Ten-character codes with a letter outside the holder-type set in fourth place. 11-character codes with a non-zero fifth character. Flag columns named after a class (`pan_verified_flag`, `aadhaar_consent`). Organisation-name columns (`employer_name`, `branch_name`). City and state columns. 6-digit PIN codes. Amounts with lakh commas. Dates.
   - Inside free text: 12-digit ticket numbers, 10-digit references starting 1 to 5 and starting 6 to 9 (labelled as cannot-tell), amounts, dates followed by a number, 13 to 16 digit numbers, loan ids, GSTINs (labelled `embeds: pan`), UPI ids.
   - Each negative has a `lookalike_kind`, so the report can say why a false alarm happened.
10. Cases that no pattern can decide are labelled `undecidable: true`, for example a headerless column of random 10-digit numbers starting 6 to 9. They are reported, not gated. The generator must not hide them.

---

## 9. Dependency proposal

Versions and licences are from a real install today (`uv pip install`, Python 3.12.15, macOS arm64). Licence text is each package's own metadata.

### Option A (D8 as decided): two direct packages, 54 packages in all

| Package | Pin | Licence | Why |
|---|---|---|---|
| presidio-analyzer | 2.2.366 | MIT | Recogniser objects, in-text scan, Verhoeff. PyPI homepage: `github.com/data-privacy-stack/presidio`. Uploaded 27 Oct 2026. |
| presidio-anonymizer | 2.2.366 | MIT | Replace, mask and custom operators. |

Pulled in by presidio-analyzer (49 packages, PyYAML is already present):
- spacy 3.8.18 (MIT, 20.4 MB, library only, no model), with thinc 8.3.14 (MIT), blis 1.3.4 (BSD), srsly 2.5.6 (MIT), preshed 3.0.13 (MIT), cymem 2.0.16 (MIT), murmurhash 1.0.16 (MIT), wasabi 1.1.3 (MIT), weasel 1.0.1 (MIT), confection 1.3.4 (MIT), catalogue 2.0.10 (MIT), spacy-legacy 3.0.12 (MIT), spacy-loggers 1.0.5 (MIT), typer 0.29.3 (MIT), rich 15.0.0 (MIT), pygments 2.21.0 (BSD-2-Clause), shellingham 1.5.4 (ISC), markdown-it-py 4.3.0 (MIT), mdurl 0.1.2 (MIT), annotated-doc 0.0.7 (MIT), jinja2 3.1.6 (BSD-3-Clause), markupsafe 3.0.4 (BSD-3-Clause), smart-open 10.0.0 (MIT), cloudpathlib 0.26.0 (MIT), wrapt 2.5.2 (BSD-2-Clause), tqdm 4.70.1 (MPL-2.0 AND MIT), httpx 0.29.0 (BSD-3-Clause), httpcore 1.0.9 (BSD-3-Clause), h11 0.16.0 (MIT), anyio 4.16.0 (MIT), packaging 26.4 (Apache-2.0 OR BSD-2-Clause), setuptools 84.2.1 (MIT).
- numpy 2.4.6 (19.5 MB). Licence expression: `BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0`. **Flag: CC0-1.0 is a public-domain dedication and is not on the OSI approved list.** numpy's own code is BSD-3-Clause. The owner should rule on this against the "OSI-approved only" rule.
- phonenumbers 9.0.44 (Apache-2.0, 21.9 MB).
- pydantic 2.14.4 (MIT), pydantic-core 2.50.5 (MIT), annotated-types 0.8.0 (MIT), typing-inspection 0.4.5 (MIT), typing-extensions 4.16.0 (PSF-2.0).
- regex 2026.11.25 (Apache-2.0 AND CNRI-Python).
- click 8.5.1 (BSD-3-Clause).
- tldextract 5.4.0 (BSD-3-Clause), with requests 2.34.2 (Apache-2.0), requests-file 3.0.1 (Apache-2.0), filelock 4.3.1 (MIT), idna 3.20 (BSD-3-Clause), certifi 2026.11.20 (MPL-2.0), urllib3 2.8.0 (MIT), charset-normalizer 3.5.3 (MIT).

Pulled in by presidio-anonymizer (3 packages): cryptography 50.0.2 (Apache-2.0 OR BSD-3-Clause, 11.0 MB), cffi 2.1.1 (MIT-0), pycparser 3.12 (BSD-3-Clause).

Notes for Option A:
- No model weights are installed, so no weights licence check is needed.
- The image carries HTTP client libraries (requests, httpx, urllib3) that the engine never needs.
- Total added: 112 MB of files.

### Option B (recommended): no new run-time package

- Run time: nothing new. Standard library `hmac`, `hashlib`, `base64`, `re`, plus Polars and PyYAML that are already allowed.
- Dev group only: presidio-analyzer 2.2.366 (MIT) and its 49 packages above, for one CI cross-check test. presidio-anonymizer is not needed. The Docker image is built without the dev group. The numpy flag still needs a ruling, for dev use.

### Option C: nothing new at all.

### Not part of 3a, noted because AC 10 touches them
- xlsxwriter 3.3.4 (BSD-2-Clause) to write `masked.xlsx`. fastexcel 0.21.0 (MIT) to read XLSX. Both resolved and ran today. They belong to slices 2a and 5a.
- An IFSC bank code file would be data, not a package. It needs its own licence view (B7).

---

## 10. Security review of this design

| # | Where a raw value could leak | Evidence or reason | Control | Test |
|---|---|---|---|---|
| 1 | Polars error text | Measured: strict `cast`, strict `str.to_date` and `str.to_integer` errors contain the cell value. `replace_strict` and bad-regex errors did not. | Only non-strict parsing, so the error does not arise. Behind that, the 0a runner already reduces anything a step raises to its class name and drops the message and traceback. | `test_forced_parse_error_carries_no_value`: plant a sentinel in a date column, force the error path, assert the sentinel is absent from the error, the log and stderr. `test_no_strict_parse_calls`: an AST scan of `steps/` and `pii/` fails on `cast(` without `strict=False`, `to_date` and `to_integer` without `strict=False`. |
| 2 | Python error text | Measured: `int(value)` and a `KeyError` on a dict keyed by a cell value both print the value. | No `int()` or `float()` on cell text. Dicts keyed by values are read with `.get` only. | `test_scanner_fault_injection_carries_no_value`: make the token function raise inside the text pass, assert no sentinel in what surfaces. |
| 3 | Regex | Rust regex is linear time. Python `re` on free text could be slow on a hostile cell. Patterns have no nested quantifiers. | Candidate filter in Polars first. A cap on the cell length handed to Python (longer cells are scanned in chunks on white space). | `test_text_scan_100kb_cell_under_one_second`. `test_patterns_have_no_nested_quantifiers`. |
| 4 | Presidio logs (Option A, or dev) | Measured: DEBUG logs held no planted value. `log_decision_process=True` can log tokens with a real NLP engine. Upstream may change. | The 0a log formatter already drops the text of any record that did not come through `log_event`. On top of that: Presidio loggers at WARNING, `log_decision_process=False` asserted. | `test_presidio_debug_log_holds_no_sentinel`. `test_presidio_makes_no_network_call_and_loads_no_model` (run under 0a's `tests/no_network` guard, model list empty). The CI job that runs the image with the network off covers native code. |
| 5 | Token map on disk | The distinct-to-token frame exists while one column is masked. | Local variable only. Not on `ctx`. No cache, no pickle, no temp file. Eager Polars only, no streaming sink. | `test_no_unexpected_file_after_apply`: list the bundle folder and the temp folder, compare with the expected file set. The canary scan in row 9 covers contents. `test_ctx_holds_no_raw_pii_after_mask`: scan every frame reachable from `ctx` for sentinels. |
| 6 | The key | Read from the secret store. | Local variable in `mask`. Never in lineage, `columns.json`, logs or errors. | `test_key_absent_from_bundle_and_logs`: the test key in raw, hex and base64 form is absent from every bundle file and every log line (AC 8). |
| 7 | Damaged values | `4.12346E+11` shows 6 digits of an Aadhaar. | Every non-null cell in a PII column is masked (3.4). | `test_damaged_cells_do_not_survive` (scenario 3, Apply side). |
| 8 | Value shapes in the output | Tokens are fixed length. `[REDACTED]` is fixed. `INVALID` shows validity only. Partial masks show what the owner chose. | Partial formats are a business choice (B5). | `test_token_length_is_fixed`. `test_redact_marker_is_fixed`. |
| 9 | Masked output still holds PII | A missed column, a missed format, names in text. | The gate (section 8), the residual scan, the `may_hold_names` flag, the stated limits. | Canary, extended (below). `test_no_planted_value_survives_masking`. |
| 10 | Lineage parameters | Parameters are counts and config strings. The Keep reason is typed by a person. | Reason scanned for pattern PII and refused if found. The 0a writer already limits parameter types. | `test_lineage_holds_no_sentinel`. `test_keep_reason_with_pii_is_refused`. |
| 11 | `columns.json`, `findings.json`, gate report | Counts only. | No samples, no min or max, no top values for any column that is not clear. | `test_columns_json_holds_no_sentinel`. |
| 12 | Half-masked frame after a crash | Scenario 10. | `mask` builds the new frame fully, then swaps `ctx.frame` once. On any error nothing is swapped and nothing is written. | `test_failure_mid_mask_leaves_no_partial_output`. |
| 13 | Token re-detected as PII | A token could look like an ID. | Prefix and underscore remove the word break. | `test_detect_on_masked_output_finds_no_pattern_pii`: run `detect_pii` on the masked frame, expect zero validated hits in masked columns. |
| 14 | Formula cells in the export | A cell starting `=` in the upload is still there in the export. | Not changed, because AC 10 says untouched cells stay. XLSX cells are written as text, not formulas. Noted for 5a (T9). | `test_xlsx_cell_starting_with_equals_is_text`. |

**Limits of consistent tokens, stated plainly.**
- Equal values give equal tokens. Frequency and equality are visible by design.
- PAN, mobile and Aadhaar have small value spaces. Anyone who holds the key can rebuild the mapping by trying every value. The key is the whole protection. AC 8 is true only while the key stays in the secret store.
- A tokenised column with very few distinct values (three branch managers) can be re-identified from context.

**Canary test, extended to the masked output (AC 14).**
- Sentinels: 0a already has `tests/canary/sentinels.py` with five values (PAN, mobile, email, a 12-digit id, a name) and a three-row fixture. 3a adds a Verhoeff-valid Aadhaar, a bank account, an IFSC and an address. The existing 12-digit id fails Verhoeff, so it stays as the "does not validate" case.
- Each sentinel gains a `forms()` list: as written, trimmed, digits only, with and without `+91`, and the scientific-notation form (the first 6 digits of the Aadhaar sentinel followed by `E+11`). The helper is already case-blind.
- The 0a fixture drove two rule changes in this design. Its `aadhaar` column holds only numbers that fail the checksum, and its name column has one distinct name. A rule that needed valid checksums or 20 distinct names would have left both unmasked. See the column tag rule in 2.2.
- Planted in the fixtures in every class and format, in a PII column, inside remarks, and as a damaged cell.
- The scan reads each output in its own format. Plain text for CSV, JSON and JSONL. Every string cell for Parquet, read through Polars. Every member of the zip for XLSX (a byte search of a zip finds nothing). Captured logs and stderr. The message of a forced `EngineError`.
- New targets in 3a: the masked frame, `masked.csv`, `dataset.parquet` if 3a writes it, `columns.json`, `findings.json`, `lineage.jsonl`, the gate report.
- Two controls keep the canary honest: a test with action Keep (and a reason) must find the sentinel in the export, and a test that scans the raw fixture must find every form.

---

## 11. Test plan, red first

Each test is written and seen to fail before its code. Test names hold no cell values. AC = acceptance criterion, S = scenario.

**PR 3a-1: detect_pii and the gate**

| # | Test | Covers |
|---|---|---|
| 1 | `test_recognisers_yaml_has_version_and_every_pattern_compiles_in_both_engines` | config rule |
| 2 | `test_patterns_match_the_same_text_in_rust_and_python` (fixture includes IDs glued to Indic text), `test_every_python_hit_is_a_polars_candidate` | 2.1 |
| 3 | `test_verhoeff_expression_matches_reference` (and matches Presidio's, in the dev group) | 1.4 |
| 4 | `test_detect_changes_no_cell` | S3 "nothing is repaired" |
| 5 | `test_aadhaar_column_with_1800_scientific_cells_is_tagged_aadhaar` | S3 |
| 6 | `test_twelve_digit_loan_numbers_are_a_lookalike_not_aadhaar` | AC 6 precision |
| 7 | `test_mobile_column_with_country_code_is_not_aadhaar` | AC 6 precision |
| 8 | `test_ten_digit_customer_ids_are_not_mobile` | AC 6 precision |
| 9 | `test_flag_column_named_after_a_class_is_not_tagged` | AC 6 precision |
| 10 | `test_bank_account_needs_header_or_ifsc_neighbour` | section 6 of the spec |
| 11 | `test_name_and_address_columns_tagged_by_header_and_shape`, `test_headerless_name_column_is_tagged_for_review` | AC 6 |
| 12 | `test_free_text_column_is_flagged_may_hold_names` | S4 |
| 13 | `test_quasi_identifiers_are_flagged_and_not_masked` | spec section 6 |
| 14 | `test_text_scanner_finds_every_class_and_format`, `test_longer_span_wins`, `test_solid_91_number_is_mobile`, `test_grouped_valid_number_is_aadhaar` | section 4 |
| 15 | `test_only_clear_columns_are_marked_clear` | AC 4 seam |
| 16 | `test_gate_counts_match_a_hand_built_manifest` | AC 6 |
| 17 | `test_gate_passes_on_the_fixture_set` | AC 6 |
| 18 | `test_gate_goes_red_when_a_recogniser_is_off` | AC 6 control |
| 19 | `test_gate_fails_when_too_little_is_planted` | AC 6 control |
| 20 | `test_gate_thresholds_come_from_config` | AC 6, constitution 3 |
| 21 | `test_detect_outputs_hold_no_sentinel` (logs, `columns.json`, findings, lineage, gate report) | AC 14 |
| 22 | `test_detect_500k_by_42_within_budget` (slow marker), `test_python_scanner_sees_only_candidate_cells` | AC 27, perf |
| 23 | `test_happy_path_tags_nine_columns` | S1, needs slice 1's tape |

**PR 3a-2: standardise, mask, tokens, fidelity, canary**

| # | Test | Covers |
|---|---|---|
| 1 | `test_same_pan_in_three_formats_gets_one_token` | S2, AC 7 |
| 2 | `test_each_format_variant_normalises_to_one_token` (per class) | AC 7 |
| 3 | `test_two_workspace_keys_give_different_tokens` | AC 7 |
| 4 | `test_same_digits_in_two_classes_give_different_tokens` | section 3 |
| 5 | `test_token_matches_hmac_sha256_known_answer`, `test_one_key_bit_changes_every_token` | AC 8 |
| 6 | `test_key_absent_from_bundle_and_logs` | AC 8 |
| 7 | `test_token_collision_fails_the_run` (length forced to 2) | section 3.3 |
| 8 | `test_null_stays_null_under_every_action` | section 3.4 |
| 9 | `test_keep_on_pii_column_without_reason_is_refused_and_nothing_changes` | AC 9, S6 |
| 10 | `test_keep_reason_reaches_lineage`, `test_keep_reason_with_pii_is_refused` | S6 |
| 11 | `test_damaged_cells_do_not_survive`, `test_no_damaged_id_is_repaired` | S3 |
| 12 | `test_ids_in_remarks_are_replaced_in_place` (312 cells, same token as the mobile column, other text unchanged) | S4 |
| 13 | `test_ifsc_keeps_bank_code`, `test_address_is_redacted`, one test per partial format | spec section 6 |
| 14 | One test per fix: `STD-TRIM`, `STD-NULL`, `STD-DATE`, `STD-NUM-SEP`, `STD-NUM-CUR`, `STD-CODE` | D6 |
| 15 | `test_ambiguous_date_is_left_untouched`, `test_day_first_proof_parses_the_column`, `test_conflicting_proof_leaves_the_column` | section 5.3 |
| 16 | `test_standardise_never_drops_a_row_or_fills_a_null`, `test_identifier_columns_are_never_number_parsed` | constitution 3 |
| 17 | `test_masked_frame_has_same_rows_columns_and_order`, `test_cells_differ_only_in_columns_named_by_lineage`, `test_csv_round_trip_keeps_untouched_cells`, `test_token_join_keeps_row_order`, `test_shape_guard_fires` | AC 10 |
| 18 | `test_xlsx_round_trip_keeps_untouched_cells` | AC 10 (with the XLSX writer) |
| 19 | `test_every_changed_column_has_a_lineage_event`, `test_fix_without_event_fails_the_run`, `test_rows_affected_equals_cells_changed` | AC 11 |
| 20 | `test_lineage_parameters_hold_no_cell_value` | AC 11, AC 14 |
| 21 | `test_sentinels_absent_from_masked_outputs`, `test_canary_finds_sentinel_when_column_is_kept` | AC 14 |
| 22 | `test_forced_parse_error_carries_no_value`, `test_failure_mid_mask_leaves_no_partial_output`, `test_no_unexpected_file_after_apply` | AC 14, S10 |
| 23 | `test_no_planted_value_survives_masking` | AC 6 end to end |
| 24 | `test_detect_on_masked_output_finds_no_pattern_pii` | section 10 |

---

## 12. Files to add or change

Paths are relative to `engine/`. The package root is `src/prepgate_engine/`, as in 0a. Config paths are relative to the config folder passed with `--config`.

**PR 3a-1 (detect_pii, config, gate). About 900 lines of code, 900 of tests.**

| File | New or changed | Size |
|---|---|---|
| `config/pii/recognisers.yaml` | new | 190 |
| `config/pii/gate.yaml` | new | 25 |
| `src/prepgate_engine/pii/patterns.py` (load, validate, compile for both engines) | new | 120 |
| `src/prepgate_engine/pii/validators.py` (Verhoeff expression and reference, mobile digits) | new | 110 |
| `src/prepgate_engine/pii/headers.py` (header tokenising, hints, blocks) | new | 70 |
| `src/prepgate_engine/pii/column_classifier.py` (features and the decision table) | new | 260 |
| `src/prepgate_engine/pii/text_scanner.py` (`Span`, `NativeScanner`, overlap rule) | new | 150 |
| `src/prepgate_engine/pii/presidio_scanner.py` (Option A only) | new | 120 |
| `src/prepgate_engine/steps/detect_pii.py` | new | 110 |
| `src/prepgate_engine/pii/gate.py` and a `gate` CLI command | new | 220 |
| `context.py`: `ColumnMeta` gains `pii_basis`, `needs_review`, `pii_stats`, `clear` | changed | 20 |
| `tests/pii/...`, `tests/steps/test_detect_pii.py`, `tests/gate/...` | new | 900 |

**PR 3a-2 (standardise, mask, tokens, fidelity, canary). About 800 lines of code, 1,000 of tests.**

| File | New or changed | Size |
|---|---|---|
| `config/standardise/safe_fixes.yaml` | new | 40 |
| `logging_setup.py`: no new log event is needed. Step start, end and failure are already logged by the runner. Columns appear in logs by index only | unchanged | 0 |
| `src/prepgate_engine/steps/standardise.py` | new | 240 |
| `src/prepgate_engine/pii/normalise.py` (versioned normalisers as Polars expressions) | new | 90 |
| `src/prepgate_engine/pii/tokens.py` (HMAC, base32, collision check) | new | 80 |
| `src/prepgate_engine/pii/actions.py` (token, partial, redact, drop, keep, replace_found) | new | 200 |
| `src/prepgate_engine/steps/mask.py` (pre-flight checks, per-column masking, residual scan, atomic swap) | new | 200 |
| `shape.py`: the shape helper used by `standardise` and `mask` | new | 25 |
| `errors.py`: add `KEEP_NEEDS_REASON`, `KEEP_REASON_HAS_PII`, `ACTION_NOT_ALLOWED`, `TOKEN_COLLISION`, `SHAPE_CHANGED` to `ErrorCode` and `MESSAGES`. Parameters are whole numbers only, so a column is named by `column_index` | changed | 25 |
| `context.py`: `ColumnMeta` gains `keep_reason`, `action_source`, `unit`. `steps.py`: register the three steps | changed | 25 |
| `tests/canary/sentinels.py` and scan readers for Parquet and XLSX | changed | 120 |
| `tests/steps/test_standardise.py`, `test_mask.py`, `tests/pii/test_tokens.py`, `tests/fidelity/...` | new | 900 |

**Why two PRs.** One PR would be about 3,500 lines with two risk tags. The seam is clean:
- 3a-1 is Inspect only. It needs no secret. Its risk is performance and accuracy.
- 3a-2 is Apply only. It reads nothing from 3a-1 except `columns.json` fields and the scanner module. Its risk is security.
- 3a-1 can merge and be demonstrated (the gate report) before 3a-2 exists.

**Depends on.** 0a (runner, lineage, error catalogue, secret store, canary helper, network-off harness). Slice 1 (fixtures and manifest in the shape of 8.5). Slice 2a (ingest, the role dictionary, the CSV dialect on `ctx`).

---

## 13. Questions

### Business questions (the spec does not settle these)

**B1. Free text: what is the default action?** The spec says two things. The table in section 6 says "default redact". Scenario 4 says that with defaults the 312 numbers are tokens in place.
- A. Replace found IDs in place, keep the rest of the text. Scenario 4 as written. Names in remarks stay in the masked file, flagged.
- B. Redact the whole cell. The table as written. Scenario 4 then needs the words "with the action set to replace found IDs".
- Recommendation: A, because scenario 4 is the testable statement and the RAG use case needs text. It is one line in `recognisers.yaml` either way. The risk with A is real: a masked file can still hold names.

**B2. A cell in a PII column that is damaged or does not validate.**
- A. Token with an `INVALID` marker (`AADHAAR_INVALID_<12>`). Never leaks. Keeps the fact that the cell was bad.
- B. Plain token, same look as a valid one. Never leaks. Hides the damage, and equal damaged cells look like one customer.
- C. `[REDACTED]`.
- Recommendation: A.

**B3. "Drop" against AC 10 ("same columns").**
- A. The column is removed. AC 10 gets the words "except columns the reviewer dropped".
- B. The header stays and every cell is empty. AC 10 holds as written. Files with a fixed layout still load.
- Recommendation: B.

**B4. Token length.** The spec example shows 10 characters.
- 10: 1 in 9,000 chance of a clash at 500,000 values, 1 in 90 at 5 million.
- 12: 1 in 9 million, and 1 in 92,000.
- 16: no practical chance. Longer cells.
- Recommendation: 12, plus the in-run clash check that fails the run.

**B5. Partial mask: what stays visible?** Only IFSC is decided.
- Proposal: PAN shows the holder-type letter only. Aadhaar, mobile and bank account show the last 4 digits. Email shows the domain. Not offered for name, address or free text.
- Alternative: offer partial for IFSC only in v0.1.
- Recommendation: the proposal, if you accept that the last 4 digits next to other fields can help re-identify a person. Otherwise the alternative.

**B6. Presidio.** Evidence in section 1.6.
- A. Presidio at run time (D8 as decided). 54 more packages, 112 MB.
- B. Our own scanner at run time. Presidio in CI only, as a cross-check.
- C. No Presidio.
- Recommendation: B.

**B7. IFSC bank code list.**
- A. Shape only.
- B. Vendor the 1,511-code list from the public `razorpay/ifsc` data (their README calls the dataset public domain, sourced from RBI lists), with a source date and hash.
- Recommendation: A for v0.1. B needs your licence view and someone to refresh it.

**B8. A date column with no cell that proves the order.**
- A. Leave it untouched and flag it.
- B. As A, and let the reviewer state the order per column. The choice goes to lineage. This needs a field in the review screen (slice 3b).
- C. Assume day first for Indian data. This is a guess.
- Recommendation: A now, B when 3b is built. Not C.

**B9. Does the 95% precision bar apply inside free text?** A bare 12-digit number that passes Verhoeff cannot be told from an Aadhaar. 1 in 10 random ones pass.
- A. Gate precision per class with structured cells and text spans pooled. Report free-text precision without gating it.
- B. Gate free text too. This needs a context word before a bare number, and recall drops.
- C. Gate free text at a lower bar that you choose.
- Recommendation: A. A missed ID is a leak. An over-masked ticket number is a nuisance.

**B10. Bank account numbers inside free text.**
- A. Not detected. Stated as a limit.
- B. Detected only after a cue such as "a/c" or "account no".
- C. Mask every run of 9 to 18 digits in free text. Loan numbers in remarks go too.
- Recommendation: B. It is a config addition and it is gated only for the cue variant.

**B11. GSTIN holds the owner's PAN.** The spec leaves GSTIN for later. The PAN pattern does not fire inside a GSTIN.
- A. Leave as is and state the limit.
- B. Add GSTIN as a ninth class now (config only, default token).
- Recommendation: B, if proprietors appear in your target tapes.

**B12. Landlines and UPI ids.** Outside the eight classes. A UPI id that starts with a mobile number gets that number masked.
- Recommendation: confirm they stay out of v0.1, and that the pack lists them as limits.

**B13. What counts as "found".** A planted Aadhaar that is masked under the mobile label is safe but mislabelled.
- Recommendation: count it as found for recall, and show label accuracy next to it. Please confirm.

**B14. Null markers.** The spec lists `NA`, `-`, `NULL` and blank.
- Recommendation: exactly those four, case-insensitive. `N/A` and `#N/A` are a config edit when you want them.

### Technical questions

- **T1. Header synonyms.** The role dictionary (2a) and `recognisers.yaml` both list headers. Proposal: a role may carry `pii_class`, both lists count as hints, a test fails on a contradiction.
- **T2. Post-fix checks before masking.** Collections is scored on contact fields before masking. Proposal: Apply re-runs `check` between `standardise` and `mask`. This touches 2a and 4a. In 0a a step has one phase and a unique name, so this is a second step object, for example `check_after_fixes` in the Apply phase, sharing the check code.
- **T3. Export writer.** CSV in the recorded dialect. XLSX as text cells in a fresh workbook. Who owns it: 5a, with xlsxwriter (BSD-2-Clause). Measured 12.7 s to write 100,008 by 42. Its temp folder should sit inside the run's working folder.
- **T4. Parquet types.** `standardise` leaves canonical text and sets `type` in `columns.json`. Proposal: the export step casts when writing Parquet, non-strict, and keeps text if any cell fails.
- **T5. Key check value.** Proposal: `key_id = HMAC(key, "prepgate/key-id/v1")[0:8 hex]` in lineage, like a bank key check value. It is not the key. It shows which key a run used. Needs your yes, because AC 8 says the key is absent from the bundle.
- **T6. PAN holder-type letters.** Ten letters are used: A, B, C, F, G, H, J, L, P, T. Presidio uses the same ten. Some public lists also show K. Config change if wanted.
- **T7. Polars version.** 0a's `uv.lock` holds Polars 2.2.0. Every expression here was run on that version. `pyproject.toml` says `polars>=1.0`, so the lock file is what pins it. Keep `uv sync --frozen` in CI.
- **T8. Headerless files.** Lineage and `columns.json` carry header text. If the first row is data, a header is a cell value. 2a's ingest must name such columns `col_1`, `col_2`.
- **T9. Formula cells.** A cell starting `=` passes through unchanged. Escaping it would break AC 10. Decide in 5a.
- **T10. Review choices at Apply.** `mask` reads `masking_action`, `keep_reason` and `action_source` per column from the reviewed `columns.json`. The CLI flag and file for this belong to 2a.
- **T11. Scanner name in lineage.** Events carry `scanner: native/v1` or `scanner: presidio/2.2.366`, so a change of scanner is visible in every run.
- **T12. Unicode.** Patterns use ASCII digits and the ASCII word boundary `{B}` (section 2.1). Full-width or Devanagari digits are missed. Stated as a limit. Normalising to NFKC in the detector's view would catch full-width digits. Not proposed for v0.1.
- **T13. Keep reason against the 0a lineage rule.** 0a's rule says every lineage parameter comes from config or from a constant in code. The Keep reason is typed by the reviewer, and the spec wants it in lineage (scenario 6). Proposal: name this one exception in the lineage writer's rule. The reason is trimmed, capped at 500 characters, scanned for pattern PII and refused if any is found.
- **T14. Errors name a column by index.** `EngineError` takes whole numbers only, so "Keep needs a reason" can say which column only as `column_index`. The web app maps the index back to the header. Logs already work this way in 0a.

---

## Appendix: experiment files

All in `exp-3a/`. Synthetic data only. Nothing touches the repo.

| File | What it measured |
|---|---|
| `gen.py` | The 500,000 by 42 tape, format-valid fake IDs, seeded |
| `footprint.py` | Installed packages, sizes, licences |
| `bench_presidio.py`, `bench_presidio2.py` | Per-cell Presidio speed, model and network checks, per-column hits |
| `bench_polars.py` | Column-level pattern counts on 21 million cells |
| `bench_verhoeff.py`, `equiv.py`, `dialect.py` | Verhoeff in Polars, token speed, agreement of regex engines and validators, the ASCII boundary |
| `check_doc.py` | Loads the YAML in this document, compiles every pattern in both engines, re-runs the labelled test with them |
| `eval_text.py`, `final_patterns.py` | Labelled free-text comparison, own patterns against Presidio |
| `bench_anon.py` | Presidio anonymiser tie-break, debug log check, speed |
| `leak_demo.py` | Which errors carry cell values |
| `proto2.py` | Timing of standardise and mask on 500,000 rows, the date rule |
| `shapes.py` | Name, address and free-text shape features |
| `fidelity.py` | CSV and XLSX round trip |
