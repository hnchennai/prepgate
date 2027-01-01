# config/checks

Data quality checks: ids, settings and the columns they apply to.

`checks.yaml` is the check catalogue. 42 entries, each with its code in the engine.

The engine holds the catalogue against its code at start-up. An entry with no code, a check in code with no entry, an entry marked for the wrong slice, or a setting a check does not declare stops the engine with a fixed error. So a typing slip in a setting name is refused, not ignored.

A change to a setting changes the findings with no code change. The file's SHA-256 is in `findings.json` and in the run manifest.

`manifest_comparison` is read by CI only. It holds the recall and precision floors for the four heuristic checks. Starting values, owner to confirm.

Every `*.yaml` file here needs a top-level `version` key. The engine records each file's version and SHA-256 in lineage and in the run manifest.
