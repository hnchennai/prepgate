# SPDX-License-Identifier: Apache-2.0
"""Data quality checks: a catalogue in config, code per check, one pass over the data.

Importing this package registers every check. `validate_catalogue` then holds the
catalogue in `config/checks/checks.yaml` against the checks in code.
"""

from prepgate_engine.checks import (
    completeness,
    consistency,
    excel_damage,
    id_formats,
    outliers,
    structure,
    timeliness,
    uniqueness,
    validity,
)
from prepgate_engine.checks.engine import CheckRun, Finding, Result, Stage, run_checks
from prepgate_engine.checks.findings import (
    FINDINGS_NAME,
    findings_bytes,
    findings_document,
    quality_flags,
)
from prepgate_engine.checks.registry import NOT_BUILT, REGISTRY, validate_catalogue

FAMILIES = (
    structure,
    completeness,
    uniqueness,
    validity,
    id_formats,
    consistency,
    excel_damage,
    outliers,
    timeliness,
)

__all__ = [
    "FAMILIES",
    "FINDINGS_NAME",
    "NOT_BUILT",
    "REGISTRY",
    "CheckRun",
    "Finding",
    "Result",
    "Stage",
    "findings_bytes",
    "findings_document",
    "quality_flags",
    "run_checks",
    "validate_catalogue",
]
