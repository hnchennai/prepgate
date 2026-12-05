# SPDX-License-Identifier: Apache-2.0
"""Consistency checks between two columns of one row. Only rows where both sides parse count."""

from collections.abc import Mapping

from prepgate_engine.checks.engine import Probe
from prepgate_engine.checks.registry import check
from prepgate_engine.checks.view import ColumnRef, View
from prepgate_engine.settings import ParamValue

type Columns = tuple[ColumnRef, ...]
type Params = Mapping[str, ParamValue]


def _date_order(view: View, columns: Columns, params: Params) -> Probe:
    """The first date must not be after the second. `allow_equal` says if the same day passes."""
    first, second = (view.dates(column).value for column in columns)
    late = first > second if params["allow_equal"] else first >= second
    return Probe(fail=late, examined=first.is_not_null() & second.is_not_null())


@check("CON-001", params={"allow_equal": "flag"}, dates=True)
def sanction_not_after_disbursal(view: View, columns: Columns, params: Params) -> Probe:
    return _date_order(view, columns, params)


@check("CON-002", params={"allow_equal": "flag"}, dates=True)
def disbursal_before_maturity(view: View, columns: Columns, params: Params) -> Probe:
    return _date_order(view, columns, params)


@check("CON-003", params={"tolerance": "number"})
def disbursed_not_above_sanctioned(view: View, columns: Columns, params: Params) -> Probe:
    disbursed, sanctioned = (view.number(column.index) for column in columns)
    return Probe(
        fail=disbursed > sanctioned + params["tolerance"],
        examined=disbursed.is_not_null() & sanctioned.is_not_null(),
    )
