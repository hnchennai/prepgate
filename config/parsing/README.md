# config/parsing

Null markers, boolean words, number grouping patterns, date formats and the type inference thresholds. This is the only home of these lists. Profile reads them now. Checks and standardise read the same file later.

Every `*.yaml` file here needs a top-level `version` key. The engine records each file's version and SHA-256 in lineage and in the run manifest.
