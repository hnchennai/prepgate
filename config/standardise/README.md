# config/standardise

Which safe fixes the standardise step applies before masking: trim, null markers, dates, numbers, codes. One switch per fix.

The lists the fixes work from (null markers, date formats, currency marks, grouping patterns) are in `config/parsing/parsing.yaml` only.

Every `*.yaml` file here needs a top-level `version` key. The engine records each file's version and SHA-256 in lineage and in the run manifest.
