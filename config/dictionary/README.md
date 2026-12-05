# config/dictionary

The column dictionary: loan-tape roles, their header synonyms and their expected types. The engine suggests a role from the header. A person confirms it.

`loan_tape.yaml` holds 42 roles. The core-field, protected and leakage flags in it are starting values for the owner to confirm.

Every `*.yaml` file here needs a top-level `version` key. The engine records each file's version and SHA-256 in lineage and in the run manifest.
