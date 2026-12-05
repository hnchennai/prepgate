# SPDX-License-Identifier: Apache-2.0
"""ID format checks and the shared mobile (slice 3a-1): VAL-020 to VAL-026 and UNQ-003.

The patterns are those of `config/pii/recognisers.yaml`, the same ones PII detection
uses, so a cell that detection calls valid is a cell these checks pass. A check counts.
It never rewrites a cell, and a damaged ID is not repaired.

Denominator: non-missing cells, as for every validity check.

Each of them follows detection (fix round 1, S7): it runs on the column that holds its
role, and also on a column with no role that PII detection tagged with the role's class.
A finding that rests on detection alone says `role_basis: detected`.
"""

from collections.abc import Mapping

import polars as pl

from prepgate_engine.checks.engine import Probe
from prepgate_engine.checks.registry import check
from prepgate_engine.checks.view import ColumnRef, View
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.pii.config import rust_pattern
from prepgate_engine.pii.validators import verhoeff_expr
from prepgate_engine.settings import ParamValue

type Columns = tuple[ColumnRef, ...]
type Params = Mapping[str, ParamValue]

SLICE = "3a"


def _valid(view: View, index: int, class_id: str) -> pl.Expr:
    """True where the trimmed cell is written as the class asks. Null cells are null."""
    if view.recognisers is None:
        raise EngineError(ErrorCode.CONFIG_FILE_NEEDED)
    item = view.recognisers.of(class_id)
    value = view.value(index)
    fits = value.str.contains(rust_pattern(item.cell or ""))
    if item.validator == "verhoeff":
        fits = fits & verhoeff_expr(value)
    return fits


def _format_probe(view: View, columns: Columns, class_id: str) -> Probe:
    index = columns[0].index
    return Probe(
        fail=~_valid(view, index, class_id).fill_null(False),
        examined=view.value(index).is_not_null(),
    )


@check("VAL-020", slice=SLICE, follows_detection=True)
def pan_format(view: View, columns: Columns, params: Params) -> Probe:
    return _format_probe(view, columns, "pan")


@check("VAL-021", slice=SLICE, follows_detection=True)
def aadhaar_format(view: View, columns: Columns, params: Params) -> Probe:
    """Twelve digits, first digit 2 to 9, grouped 4-4-4 or solid, and the checksum."""
    return _format_probe(view, columns, "aadhaar")


@check("VAL-022", slice=SLICE, follows_detection=True)
def mobile_format(view: View, columns: Columns, params: Params) -> Probe:
    return _format_probe(view, columns, "mobile")


@check("VAL-023", slice=SLICE, follows_detection=True)
def email_format(view: View, columns: Columns, params: Params) -> Probe:
    return _format_probe(view, columns, "email")


@check("VAL-024", slice=SLICE, follows_detection=True)
def ifsc_format(view: View, columns: Columns, params: Params) -> Probe:
    return _format_probe(view, columns, "ifsc")


@check("VAL-025", slice=SLICE, follows_detection=True)
def bank_account_format(view: View, columns: Columns, params: Params) -> Probe:
    """9 to 18 digits. One space or hyphen between digits is still the same account."""
    return _format_probe(view, columns, "bank_account")


@check("VAL-026", slice=SLICE, follows_detection=True)
def pin_code_format(view: View, columns: Columns, params: Params) -> Probe:
    return _format_probe(view, columns, "quasi_pin_code")


@check("UNQ-003", slice=SLICE, follows_detection=True)
def mobile_shared_across_borrowers(view: View, columns: Columns, params: Params) -> Probe:
    """Rows whose mobile number, normalised to its ten digits, sits under more than one
    customer id. Only rows with a valid mobile and a customer id can be asked the question,
    so they are the denominator."""
    mobile, customer = columns[0].index, columns[1].index
    valid = _valid(view, mobile, "mobile").fill_null(False)
    borrower = view.value(customer).str.to_uppercase()
    examined = valid & borrower.is_not_null()
    number = pl.when(examined).then(
        view.value(mobile).str.replace_all(r"[^0-9]", "").str.slice(-10)
    )
    borrowers = pl.when(examined).then(borrower).drop_nulls().n_unique().over(number)
    return Probe(fail=examined & (borrowers > 1), examined=examined)
