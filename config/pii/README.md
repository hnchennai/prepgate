# config/pii

PII recogniser patterns, column rules, the clearing rule and the gate thresholds.

- `recognisers.yaml`: one entry per class (PAN, Aadhaar, mobile, email, IFSC, bank account, name, address, free text, mixed, and the three quasi-identifiers), the header hint and block words, the patterns, the thresholds for tagging a column, the rule for clearing one, and the suggested masking action per class.
- `masking.yaml`: the token scheme, length and class prefixes, the redact marker, the IFSC partial mask and the cap on a keep reason.
- `gate.yaml`: the recall and precision thresholds CI holds detection to, and how much must be planted before a pass counts. Also the manifest words that may appear in the gate report.

Several values of the clearing rule have a limit written in code (`engine/src/prepgate_engine/pii/config.py`). A file that goes past one is refused, so an edit here cannot switch fail-closed off. Each is marked in the file.

Every pattern must compile in Rust regex and in Python `re`. `{B}` is an ASCII word boundary in both.

Every `*.yaml` file here needs a top-level `version` key. The engine records each file's version and SHA-256 in lineage and in the run manifest.
