# SPDX-License-Identifier: Apache-2.0
"""Completeness checks. Every data row counts, so a missing cell is counted here once.

A row flagged as a total is no loan record. The view leaves it out (spec decision D29).
"""

from collections.abc import Mapping

from prepgate_engine.checks.engine import Probe
from prepgate_engine.checks.registry import check
from prepgate_engine.checks.view import ColumnRef, View
from prepgate_engine.settings import ParamValue

type Columns = tuple[ColumnRef, ...]
type Params = Mapping[str, ParamValue]


@check("CMP-001")
def missing_values(view: View, columns: Columns, params: Params) -> Probe:
    return Probe(fail=view.missing(columns[0].index))


@check("CMP-002")
def null_markers(view: View, columns: Columns, params: Params) -> Probe:
    return Probe(fail=view.null_marker(columns[0].index))


@check("CMP-003")
def outcome_filled(view: View, columns: Columns, params: Params) -> Probe:
    return Probe(fail=view.missing(columns[0].index))
