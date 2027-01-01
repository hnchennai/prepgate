# SPDX-License-Identifier: Apache-2.0
"""Expression builders that read text cells as nulls, numbers, dates and booleans.

They are shared by profile, checks and standardise. Each returns Polars expressions:
a parsed value and a success mask. Nothing here casts strictly, so nothing here can
raise with a cell value in its message. Nothing here rewrites a cell.
"""

from prepgate_engine.parsing.booleans import boolean_mask, parse_boolean
from prepgate_engine.parsing.common import Parsed, trimmed
from prepgate_engine.parsing.dates import (
    DateEvidence,
    DateParts,
    ParsedDate,
    any_date_gate,
    date_evidence,
    date_evidences,
    date_parts,
    looks_like_date,
    parse_date,
)
from prepgate_engine.parsing.distinct import CELL, ROWS, distinct_cells, rows_where
from prepgate_engine.parsing.nulls import is_missing, is_null_marker
from prepgate_engine.parsing.numbers import (
    amount_mask,
    integer_mask,
    looks_like_number,
    parse_number,
    plain_number_mask,
)

__all__ = [
    "CELL",
    "ROWS",
    "DateEvidence",
    "DateParts",
    "Parsed",
    "ParsedDate",
    "amount_mask",
    "any_date_gate",
    "boolean_mask",
    "date_evidence",
    "date_evidences",
    "date_parts",
    "distinct_cells",
    "integer_mask",
    "is_missing",
    "is_null_marker",
    "looks_like_date",
    "looks_like_number",
    "parse_boolean",
    "parse_date",
    "parse_number",
    "plain_number_mask",
    "rows_where",
    "trimmed",
]
