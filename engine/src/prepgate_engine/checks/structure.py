# SPDX-License-Identifier: Apache-2.0
"""Structure checks. Most are answered from the ingest report, which found them.

Ingest leaves title rows out and keeps total rows (spec decision D16). It keeps the
extra fields of a long CSV record in extra unnamed columns (D23). These checks report
what it found. The rules it used are in `config/ingest/ingest.yaml`.

Spec decision D29: the total rows are left out of every row and cell count. STR-004 is
the check that reports them, out of all data rows. The checks about headers, columns,
title rows and sheets are about the file and read every row. STR-007 counts records, so
it leaves a total record out.
"""

from collections.abc import Mapping

from prepgate_engine.checks.engine import Probe, Result, Tally
from prepgate_engine.checks.registry import check
from prepgate_engine.checks.view import ColumnRef, View
from prepgate_engine.settings import ParamValue

type Columns = tuple[ColumnRef, ...]
type Params = Mapping[str, ParamValue]


def _per_column(view: View, positions: list[int]) -> Probe:
    """A count of columns, out of the columns the header names."""
    return Probe(
        result=Result(
            count=len(positions),
            denominator=len(view.header_columns),
            detail={"positions": sorted(positions)},
        )
    )


@check("STR-001")
def blank_headers(view: View, columns: Columns, params: Params) -> Probe:
    return _per_column(view, view.report.blank_headers)


@check("STR-002")
def duplicate_headers(view: View, columns: Columns, params: Params) -> Probe:
    return _per_column(view, view.report.duplicate_headers)


@check("STR-003")
def empty_columns(view: View, columns: Columns, params: Params) -> Probe:
    """Counted on the frame as it is now, so the count is right at every stage."""
    header = view.header_columns

    def finish(tally: Tally, result: Result) -> Result:
        empty = [column.position for column in header if tally.scalars[str(column.index)]]
        return Result(count=len(empty), denominator=len(header), detail={"positions": empty})

    return Probe(
        scalars={str(column.index): view.missing(column.index).all() for column in header},
        finish=finish,
        # About the columns of the file: a column that only a total row fills is not empty.
        every_row=True,
    )


@check("STR-004")
def total_rows(view: View, columns: Columns, params: Params) -> Probe:
    """The total rows themselves, out of all data rows. Every other row and cell count
    leaves them out."""
    found = view.report.total_rows
    return Probe(
        result=Result(
            count=len(found),
            denominator=view.rows,
            rows=sorted(row.source_row for row in found),
            detail={
                "keyword": sum(row.basis == "keyword" for row in found),
                "sum_row": sum(row.basis == "sum_row" for row in found),
            },
        )
    )


@check("STR-005")
def layout_rows(view: View, columns: Columns, params: Params) -> Probe:
    report = view.report
    parts = {
        "preamble_rows": report.preamble_rows,
        "merged_ranges_header": report.merged_ranges_header,
        "merged_ranges_data": report.merged_ranges_data,
    }
    return Probe(
        result=Result(count=sum(parts.values()), denominator=1, detail=dict(parts), flag=True)
    )


@check("STR-006")
def other_sheets(view: View, columns: Columns, params: Params) -> Probe:
    return Probe(result=Result(count=view.report.other_sheets, denominator=1, flag=True))


@check("STR-007")
def ragged_rows(view: View, columns: Columns, params: Params) -> Probe:
    """Ragged records among the counted rows. A total record with the wrong number of
    fields is left out, like a total row anywhere else."""
    ragged = view.report.ragged_rows
    totals = view.report.ragged_total_rows
    left_out = set(view.left_out_source_rows)
    return Probe(
        result=Result(
            count=ragged.count - totals.count,
            denominator=view.counted_rows,
            rows=sorted(row for row in ragged.source_rows if row not in left_out),
            rows_complete=not ragged.truncated,
            detail={
                "long": ragged.long - totals.long,
                "short": ragged.short - totals.short,
                "overflow_columns": len(view.report.overflow_columns),
            },
        )
    )


@check("STR-008")
def unsafe_headers(view: View, columns: Columns, params: Params) -> Probe:
    unsafe = sorted(view.report.unsafe_headers)
    return Probe(
        result=Result(
            count=len(unsafe),
            denominator=1,
            detail={
                "positions": unsafe,
                # Slice 3a-1: the ones the PII scanner hid, for an ID inside the cell.
                "pii_pattern_positions": sorted(view.report.pii_headers),
            },
            flag=True,
        )
    )
