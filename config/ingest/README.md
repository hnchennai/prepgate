# config/ingest

Limits and layout rules for reading an uploaded file: size, row and column caps, CSV delimiters, how the header row is found, header safety, the title-row policy and the lists of allowed run inputs.

Every `*.yaml` file here needs a top-level `version` key. The engine records each file's version and SHA-256 in lineage and in the run manifest.
