# SPDX-License-Identifier: Apache-2.0
"""The run context. Every step takes it and returns it."""

import hashlib
import json
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, BinaryIO

import polars as pl

from prepgate_engine.config import LoadedConfig
from prepgate_engine.lineage import LineageWriter
from prepgate_engine.run_inputs import RunInputs
from prepgate_engine.secret_store import SecretStore
from prepgate_engine.storage import StorageAdapter

if TYPE_CHECKING:
    from prepgate_engine.roles.reviewed import ApplyReview, ReviewedColumns


class Phase(StrEnum):
    INSPECT = "inspect"
    APPLY = "apply"


# In `pii_flags`: the header holds a protected word (`clearing.protected_header_words`
# of the recognisers config). The column is flagged protected and is never cleared.
PROTECTED_HEADER = "protected_header"


# The key in each column of `columns.json` that ties the file to the Inspect it came
# from: the upload and the config, never the run id. Two Inspects of the same upload with
# the same config write the same bytes (criterion I), and a review of one fits the other.
INSPECT_FINGERPRINT = "inspect_fingerprint"
_FINGERPRINT_DOMAIN = b"prepgate/inspect/v1"


def inspect_fingerprint(input_sha256: str, config_hashes: dict[str, str]) -> str:
    """SHA-256 over the upload's SHA-256 and the hash of every config file."""
    message = json.dumps({"input": input_sha256, "config": config_hashes}, sort_keys=True)
    return hashlib.sha256(_FINGERPRINT_DOMAIN + b"\x00" + message.encode("utf-8")).hexdigest()


@dataclass
class ColumnMeta:
    """What the engine knows about one column. Serialises to `columns.json`."""

    type: str | None = None
    role: str | None = None
    pii_class: str | None = None
    masking_action: str | None = None
    quality_flags: list[str] = field(default_factory=list)
    outcome: bool = False
    leakage_suspect: bool = False
    # Why the column is a leakage suspect: "role", "role_when_outcome" or "header_keyword".
    leakage_basis: str | None = None
    protected: bool = False
    # 1-based place of the column in the file, left to right.
    position: int | None = None
    # What the engine suggests from the header. `role` stays empty until a person confirms.
    role_suggestion: dict[str, object] | None = None
    unit_hint: str | None = None
    # True only after PII detection has cleared the column. Until then the profile shows
    # no value statistics for it. Only the `detect_pii` step sets it.
    pii_cleared: bool = False
    # Why the column got its PII class, or why it was or was not cleared. Codes written
    # in code, never text from the file.
    pii_basis: list[str] = field(default_factory=list)
    needs_review: bool = False
    # Counts and shares behind the decision. Never a value.
    pii_stats: dict[str, int | float] = field(default_factory=dict)
    # What the engine would do with the column by default. A person chooses in Apply.
    suggested_action: str | None = None
    pii_flags: list[str] = field(default_factory=list)
    # Apply (slice 3a-2). Why the column has its masking action: "default", "user",
    # "fallback_default", "residual_scan" or "not_pii".
    action_source: str | None = None
    # The reason a person typed for keeping a PII column. Scanned for IDs before use.
    # repr=False: a person typed it, and a dataclass prints its fields.
    keep_reason: str | None = field(default=None, repr=False)
    # Counts of what the mask step did to the column. Never a value.
    mask_stats: dict[str, int] = field(default_factory=dict)
    # The safe fixes that changed at least one cell of the column, in the order applied.
    fixes: list[str] = field(default_factory=list)
    # Set when a currency mark was taken out of the cells: the unit named in config.
    unit: str | None = None
    # What the mask step left in the column: "token", "partial", "redacted", "dropped",
    # "text_replaced", "cells_redacted" (some cells, see `mask_stats`) or "none".
    masked_as: str | None = None
    # Set by the date fix of Apply: the format the column's dates were rewritten to, and
    # the cells of a column the fix examined that are not in it (not a date, or a date
    # that needed a guess). The number fix sets `cells_unparsed` too: the cells of a
    # column it changed that still do not read as a number. None when no fix touched it.
    date_format: str | None = None
    cells_unparsed: int | None = None
    # What a person typed about the column on the review screen (D39, D60). Held to the
    # keep reason's rules. repr=False: a person typed it.
    description: str | None = field(default=None, repr=False)
    # Inspect only (slice 3b-1): what the residual scan of Apply would do to the column
    # if it is not masked whole, from the safe fixes and the scan run on a copy of the
    # frame. `{"cells": <hit cells>, "whole_column": <the D33 rule>}`. Counts only.
    residual_preview: dict[str, int | bool] | None = None


@dataclass(frozen=True)
class RawFile:
    """Where the uploaded file sits. It is kept apart from the run bundle."""

    storage: StorageAdapter
    key: str
    # The SHA-256 the upload had when the run read it. A `delete` retention deletes the
    # file only while it still has this hash (slice 5a).
    sha256: str | None = None
    # Device, inode and link count of the upload's own name when the run read it. A
    # `delete` retention removes that name only while it is still this file (fix round 1).
    identity: tuple[int, int, int] | None = None


@dataclass
class RunContext:
    run_id: str
    workspace_id: str
    phase: Phase
    storage: StorageAdapter
    secrets: SecretStore
    config: LoadedConfig
    lineage: LineageWriter
    raw: RawFile | None = None
    # repr=False: printing a frame prints cell values.
    frame: pl.DataFrame | None = field(default=None, repr=False)
    columns: dict[str, ColumnMeta] = field(default_factory=dict)
    # repr=False: a person typed these, and a name or an owner is not for a log line.
    run_inputs: RunInputs = field(default_factory=RunInputs, repr=False)
    # The roles a person confirmed, from a reviewed `columns.json`. repr=False: its keys
    # are column names, and a column name is header text.
    reviewed: "ReviewedColumns | None" = field(default=None, repr=False)
    # Apply only: the choices of the reviewed file and the classes Inspect recorded.
    # repr=False: it holds column names and a reason a person typed.
    apply_review: "ApplyReview | None" = field(default=None, repr=False)
    # Set by ingest from the upload's SHA-256 and the config: see `inspect_fingerprint`.
    fingerprint: str | None = None
    # Apply only (slice 5a): "keep" or "delete", see `raw_file.py`. Set once the raw file
    # was kept or deleted, so a failure after that does not do it twice.
    raw_retention: str = "keep"
    raw_disposed: bool = False
    # What the lineage event of this run's own deletion holds, set right before the
    # unlink. From then on the file is never taken for one that was not there.
    raw_deletion: dict[str, int | bool | str | None] | None = None
    # The upload itself, open from its hash to the end of its deletion, and whether the
    # unlink returned. Only the open file says that it went (slice 5b, fix round 6).
    raw_open: BinaryIO | None = field(default=None, repr=False)
    raw_unlinked: bool = False
    # In-memory working notes of the phase: the ingest report, the stored kind of each
    # XLSX cell. Never written out, never printed, emptied when the phase ends.
    scratch: dict[str, object] = field(default_factory=dict, repr=False)

    def columns_json(self) -> dict[str, dict[str, object]]:
        """Every column carries the fingerprint of its Inspect, so that Apply can refuse
        a reviewed file made from another upload or another config (slice 3a-2, S5)."""
        return {
            name: {**asdict(meta), INSPECT_FINGERPRINT: self.fingerprint}
            for name, meta in self.columns.items()
        }
