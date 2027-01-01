# config/readiness

Readiness gates, weights and thresholds per use case. One file per use case, named after it: `credit_model.yaml`, `rag_llm.yaml`, `collections_bot.yaml`. The use case ids are in `config/ingest/ingest.yaml`.

Each file holds the ready score, the map from the check catalogue's dimensions to the RBI draft's names, the weight of each check, the VAL-001 rule, the gates with their thresholds, the warning rules, the cannot-tell list and the mark on the export. All numbers are starting values, owner to confirm. Changes to gates need the maintainer's approval.

A change here changes `scores.json` with no code change. `prepgate-engine score --bundle` tries a changed file on a finished run. The engine refuses a file that names a check the catalogue does not have, a role the dictionary does not have, a share outside 0 to 1, or that weights VAL-001 without the full list of more specific checks. `engine/README.md`, "Readiness", has the rules.

Every `*.yaml` file here needs a top-level `version` key. The engine records each file's version and SHA-256 in lineage, in the run manifest and in `scores.json`.

Every gate needs a `needs` key (slice 4b, spec D69): one plain line on what the file must have for the gate to be met. The readiness page shows it under a failed gate, beside the measured and needed values, so it holds no number of its own. The engine refuses a gate with no `needs` line, or with one that is not plain text of at most 160 characters. `scores.json` does not carry it: the web reads it from these files by gate id, and shows a line only while the file's SHA-256 is the one `scores.json` names. The lines were approved on 24 Dec 2026.
