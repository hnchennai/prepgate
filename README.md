# PrepGate

A pre-flight check for lender data before it reaches an AI model.

PrepGate reads a loan tape (CSV or XLSX), profiles it, finds Indian PII (PAN, Aadhaar, mobile, email, account numbers, IFSC, names and addresses), masks it, scores the file's readiness for three AI use cases, and writes an evidence pack PDF. Every transform goes into a hash-chained lineage log.

It is a check, not a certification. It says what it found, what it did, and what it cannot tell from the file.

Created by Suresh Kumar Rajendran ([@hnchennai](https://github.com/hnchennai)). Licensed under Apache-2.0.

## What it does

- **Inspect.** Reads the file as text, detects PII before any value is shown, profiles each column, and runs 42 data quality checks. Nothing is changed.
- **Review.** A person confirms column roles and picks an action per PII column: token, partial mask, redact, drop, replace the IDs found in free text, or keep with a typed reason.
- **Apply.** Lossless fixes only (trim, unify nulls, parse dates and numbers), then masking with keyed tokens, a residual scan of every exported cell, and the export as CSV or XLSX plus Parquet.
- **Readiness.** A verdict per use case (credit model, RAG / LLM, collections bot). Gates decide the verdict. A score shows before and after the fixes. Each verdict lists what cannot be told from the file.
- **Evidence pack.** A ten-section PDF: what was checked, what was found, what was masked and how, the lineage, the readiness verdicts, and a mapping to the RBI draft guidance on data governance (July 2026).

## What it will not do

- Send data anywhere. The engine opens no socket. CI runs its Docker image with the network off.
- Write a raw value to a log, an error, the pack or any output other than the masked export's kept columns.
- Use an LLM. There is none in v0.1.
- Keep the raw file. It is deleted after processing by default. Retention is a config value.
- Make a credit decision.

## Quick start

You need [uv](https://docs.astral.sh/uv/) and Python 3.12. The PDF needs Pango (`brew install pango` on a Mac, `libpango-1.0-0` and `libpangoft2-1.0-0` on Debian).

All data here is synthetic. Make a demo tape first:

```bash
cd synth && uv sync --frozen && uv run prepgate-synth build --set demo --out out/demo && cd ..
```

Inspect it, then apply the default actions:

```bash
cd engine && uv sync --frozen
uv run prepgate-engine run --phase inspect --input ../synth/out/demo/nbfc_retail_100k.csv --out ../runs/demo --config ../config --workspace demo --as-of 2026-10-31 --synthetic
uv run prepgate-engine run --phase apply --input ../synth/out/demo/nbfc_retail_100k.csv --out ../runs/demo --config ../config --workspace demo
```

Open `runs/demo/evidence_pack.pdf`. On the default actions all three use cases come out Not ready, and the pack says why: the demo tape plants defects on purpose, and a few loan numbers pass the Aadhaar checksum by chance, so they are hidden until a person keeps that column with a reason. Apply runs once per folder: to try other choices, run Inspect into a new folder, edit its `columns.json`, and pass it to Apply with `--columns`.

Check the lineage:

```bash
uv run prepgate-engine verify-lineage ../runs/demo/lineage.jsonl
```

A command-line run never deletes the input file it was given. The masking key for the workspace is made on first use in `~/.prepgate/keys` (see `engine/README.md`, "Where the workspace key lives in CLI runs").

## Repository

| Path | What it is |
|---|---|
| `engine/` | The processing engine. Python 3.12, Polars, one Docker image. Runs from a CLI on a local folder with the network off. `engine/README.md` documents every step, file and limit. |
| `synth/` | The synthetic loan tape generator. Writes a ground-truth manifest beside each file. CI measures detection against it. |
| `config/` | Everything that is policy, not code: the column dictionary, PII patterns, checks, readiness gates and weights, retention, and the regulatory mapping. Each file is versioned, and the pack prints each one's version and SHA-256. |
| `docs/specs/v0.1.md` | The v0.1 spec and its decisions. |
| `docs/design/` | Design passes written before the build. |
| `CONSTITUTION.md` | The rules every change obeys. |
| `DESIGN.md` | Look and feel for the web app (not built yet). |

## Limits, stated plainly

- **Detection is measured, not complete.** On an independent reviewer's set of headers, 64% of 94 PII columns were tagged, and none of the missed ones was cleared for display. A missed column is hidden, not shown, but it is not masked either. Names and addresses inside free text are not detected. `engine/README.md` lists every known gap under "Limits".
- **The regulatory mapping is unverified.** Every row of `config/regulatory/rbi-dg-draft-2026-07.yaml` is a proposal, and the pack prints it as "Proposed, unverified". The RBI guidance is itself a draft. Check each row against the source text before you rely on it.
- **Tokens are a keyed hash.** Anyone with the workspace key can test candidate PAN, Aadhaar or mobile values. Equal values give equal tokens. Protect the key.
- **v0.1 is a single-user tool for one laptop.** No web app yet, no sign-in, no multi-tenant storage.

## Data

Synthetic data only, in this repo, its tests and its demo. Never commit a real file, a real name tied to a real ID, or a real export. `synth/README.md` explains how the synthetic data is made.

## Contributing and security

See `CONTRIBUTING.md`. To report a vulnerability, see `SECURITY.md`. Please do not open a public issue for one.

## Dependencies and their licences

Every dependency is pinned in `engine/uv.lock` and `synth/uv.lock`. Licences are as declared by each package.

Run time (installed in the engine image):

| Package | Version | Licence |
|---|---|---|
| brotli | 1.2.1 | MIT |
| brotlicffi | 1.2.1.0 | MIT (PyPy only, not installed on CPython) |
| cffi | 2.1.1 | MIT-0 |
| cssselect2 | 0.10.1 | BSD-3-Clause |
| fonttools | 4.69.1 | MIT |
| pillow | 13.0.0 | MIT-CMU |
| polars | 2.2.0 | MIT |
| polars-runtime-32 | 2.2.0 | MIT |
| pycparser | 3.12 | BSD-3-Clause |
| pydyf | 0.13.0 | BSD-3-Clause |
| pyphen | 0.19.0 | GPL-2.0-or-later OR LGPL-2.1-or-later OR MPL-1.1, used under MPL-1.1 |
| python-calamine | 0.9.1 | MIT |
| pyyaml | 6.0.4 | MIT |
| tinycss2 | 1.5.1 | BSD-3-Clause |
| tinyhtml5 | 2.1.0 | MIT |
| weasyprint | 70.0 | BSD-3-Clause |
| webencodings | 0.6.1 | BSD-3-Clause |
| xlsxwriter | 3.3.4 | BSD-2-Clause |
| zopfli | 0.4.3 | Apache-2.0 |

Fonts embedded in the pack (in `engine/src/prepgate_engine/pack/fonts/`, each beside its licence text): Inter and IBM Plex Mono, SIL Open Font License 1.1.

Development and CI only (tests, lint and the Presidio cross-check). None of these is in the engine image:

- MIT: annotated-doc, annotated-types, anyio, catalogue, charset-normalizer, cloudpathlib, confection, cymem, filelock, h11, iniconfig, markdown-it-py, mdurl, murmurhash, pluggy, preshed, presidio-analyzer, pydantic, pydantic-core, pytest, rich, ruff, setuptools, smart-open, spacy, spacy-legacy, spacy-loggers, srsly, thinc, typer, typing-inspection, urllib3, wasabi, weasel.
- BSD-3-Clause: click, colorama, httpcore, httpx, idna, jinja2, markupsafe, pypdf, tldextract. BSD: blis. BSD-2-Clause: pygments, wrapt. ISC: shellingham.
- Apache-2.0: phonenumbers, requests, requests-file. Apache-2.0 OR BSD-2-Clause: packaging. Apache-2.0 AND CNRI-Python: regex.
- numpy: BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0. certifi: MPL-2.0. tqdm: MPL-2.0 AND MIT. typing-extensions: PSF-2.0.
