# PrepGate CONSTITUTION

Status: approved by the maintainer on 27 Nov 2026. Amended on 30 Nov 2026 (section 2 and 4: the v0.1 demo runs on one laptop, with no accounts and no database). Every contributor, human or agent, obeys this file. A violation is always a blocker. Amend only with the maintainer's explicit approval. Amended on 10 Dec 2026 (section 4: open data licences for data files a dependency bundles). Amended on 11 Dec 2026 (section 1: the banned words bind PrepGate's own words, not names from the uploaded file). Amended on 23 Dec 2026 (section 5: Claude merges PRs). Amended on 27 Dec 2026 (section 2: a raw file whose deletion cannot be recorded is kept and tried again).

## 1. Product truths
- PrepGate is a pre-flight check for lender data before it reaches any AI model.
- The reader is the head of data (CDO or head of the Data Function) at an Indian bank or NBFC.
- It is a check, not a certification. The words "compliant", "certified" and "guaranteed" never appear in the UI, the evidence pack or the copy. This binds PrepGate's own words. A name taken from the uploaded file (a column or sheet name) is shown as data, in mono, exactly as the file has it. Amended 11 Dec 2026.
- Every number on screen or in the pack traces to a check, a count and a lineage entry.
- Same file plus same config gives the same result, every time.
- Each readiness result says what cannot be told from the file.
- No credit decisioning. Phase 2 propensity is for marketing only.

## 2. Security and tenancy
- Synthetic data only in dev, tests and demo. No real customer data in anything we host.
- The v0.1 demo runs on one laptop: web app and engine on `localhost`, no account, no database, no cloud service. It must work with the network off. Nothing leaves the machine.
- Raw cell values exist in two places only: the engine's memory, and the short-lived raw file object.
- Raw values never reach a log, an error message, Postgres, an API response, a screen, the PDF or an LLM.
- PII detection runs before any value is shown. A column shows value statistics or samples only after detection has cleared it or masked it.
- Raw files are deleted when processing ends, on cancel, or at the idle limit, whichever comes first. Retention is a config value. Each deletion is verified and written to lineage. If a deletion cannot be recorded, the raw file is kept and the engine tries again each minute until it can. Amended 27 Dec 2026.
- No LLM in v0.1. If one is ever added: off by default, column stats and masked samples only, every call in the lineage log, and the maintainer approves first.
- Masking is one way. Tokens come from a keyed hash with a per-workspace key. The key lives only in the engine's secret store.
- Any hosted deployment: every table carries `workspace_id` with row-level security, even with one user. Sign-in is by allowlist. There is no public sign-up. The local demo has no tables and no sign-in, and listens on `localhost` only.
- Any hosted deployment: the engine accepts only signed requests from the web app, and health is its only open endpoint. In the local demo the engine listens on `localhost` only and refuses requests from any other origin.
- Secrets never appear in code, chat, client bundles or logs.

## 3. Data rules
- Every transform writes a lineage event: step, column, operation, parameters, rows affected, engine version, config hashes. The log is append-only and hash-chained. No transform without an event.
- Fixes are lossless standardising only: trim, unify null markers, parse dates and numbers, tidy codes. Never drop a row, never fill a missing value, never repair a damaged ID.
- The cleaned, masked dataset is stored as Parquet with a `columns.json` sidecar (type, role, PII class, quality flags, outcome flag). That pair is the contract for every later step.
- Regulatory mappings, scoring gates, weights, thresholds, recogniser patterns and the column dictionary live in versioned config files, not in code. The pack prints each config's version and hash.
- A regulatory mapping row counts as verified only after a named person has checked it against the source text and dated it. Until then the pack prints it as unverified.
- Detection claims are measured. The synthetic generator writes a manifest of planted PII and defects. CI fails if recall or precision falls below the thresholds in config.

## 4. Engineering rules
- Two deployables in one repo: `web/` (Next.js, shadcn/ui) and `engine/` (Python, one Docker image). Supabase and Vercel are for a hosted deployment, not for the v0.1 demo.
- The engine has no dependency on Supabase, Vercel or any cloud. Storage and secrets go through adapters. It runs end to end from a CLI on a local folder with the network off.
- The engine is a pipeline of steps behind one interface. A new step (for example "model") plugs in after "mask" without changing the others.
- Test first: a failing test, then the code, then green. A behaviour change without a test that failed first is sent back.
- Canary test on every PR: sentinel PII values planted in fixtures must be absent from every log, error, database row, API response, PDF and masked export.
- Dependencies: OSI-approved licences only, pinned, licence checked before adding. Model weights get their own licence check. Open data licences (CC-BY-4.0, CC0-1.0) are allowed for data files that a dependency bundles, such as browser support tables. Amended 10 Dec 2026. Adding a dependency needs the maintainer's yes.
- UI follows `DESIGN.md`. English only. Desktop first.
- Every route has a loading state. Every server action uses the shared pending button. No double submit.
- Regions, for any hosted deployment: web functions in Mumbai (`bom1`, pinned in `vercel.json` with a test), database in Mumbai, engine in Mumbai.
- Git: one branch and one PR per slice, squash merge, explicit `git add`, never `-A`.

## 5. Checkpoints (always stop and ask the maintainer)
- Merging to main. Claude merges a PR once CI is green and the reviewers have nothing open, and tells the maintainer after. Amended 23 Dec 2026.
- A PR that needs one of the other checkpoints below (a dependency, `DESIGN.md`, a scoring gate, a regulatory mapping, this file) waits for the maintainer's yes in chat before it is merged.
- Production deploys and anything applied to the production database.
- Creating or changing any paid resource or account.
- Changes to this file, `DESIGN.md`, the scoring gates or a regulatory mapping.
- Adding a dependency or model weights.
- Any use of an LLM. Any contact with real customer data.
- Destructive or irreversible actions.

## 6. Out of bounds
- Every other app's repo, Supabase org, Vercel project and connector. Nothing is shared with other apps.
- KYC PDFs and document parsing, LOS and LMS connectors, billing, multi-tenant admin.
- Propensity modelling (phase 2) and credit decisioning (never without an amendment).
