# config/readiness

Readiness gates, weights and thresholds per use case. One file per use case, named after it: `credit_model.yaml`, `rag_llm.yaml`, `collections_bot.yaml`. The use case ids are in `config/ingest/ingest.yaml`.

Each file holds the ready score, the map from the check catalogue's dimensions to the RBI draft's names, the weight of each check, the VAL-001 rule, the gates with their thresholds, the warning rules, the cannot-tell list and the mark on the export. All numbers are starting values, owner to confirm. Changes to gates need the maintainer's approval.

A change here changes `scores.json` with no code change. `prepgate-engine score --bundle` tries a changed file on a finished run. The engine refuses a file that names a check the catalogue does not have, a role the dictionary does not have, a share outside 0 to 1, or that weights VAL-001 without the full list of more specific checks. `engine/README.md`, "Readiness", has the rules.

Every `*.yaml` file here needs a top-level `version` key. The engine records each file's version and SHA-256 in lineage, in the run manifest and in `scores.json`.
