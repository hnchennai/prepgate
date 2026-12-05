# config/regulatory

Regulatory mapping and classification for the evidence pack (slice 5a).

- `rbi-dg-draft-2026-07.yaml`: the RBI draft guidance on data governance, one row per clause: topic, evidence in the pack, checks, coverage, verified by and on.
- `cross-references.yaml`: short cross-references to other instruments.
- `classification.yaml`: the sensitivity tier of a column from its PII class and role.

A row counts as verified only after a named person has checked it against the source text and dated it (`verified_by`, `verified_on`). Until then the pack prints "unverified". No clause text is copied into these files.

Every `*.yaml` file here needs a top-level `version` key. The engine records each file's version and SHA-256 in lineage and in the run manifest, and the pack prints them on its cover.
