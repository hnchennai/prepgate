// The checks page's row anchors (slice 4b, D70; fix round 1 item 8). One anchor per row, on the
// row itself. The readiness page links here by the same rule, so both pages work it out here.
//
// Page order: the checks page groups rows by status (found, could not check, passed), each group
// in orderFindings order. A check's first row in that order carries `check-<id>`, so a link at
// check level lands on it. Every other row carries `check-<id>-col-<position>`, or
// `check-<id>-row-<n>` when it has no column of its own or the column id is taken.

import { checkStatus, orderFindings, type CheckStatus } from "@/lib/bundle-words";
import type { Finding } from "@/lib/inspect-view";

/** The checks page's groups, in page order. */
export const CHECK_GROUPS: readonly (readonly CheckStatus[])[] = [["warning", "minor"], ["not_evaluable", "not_run"], ["passed"]];

/** The rows of the checks page, in page order. */
export function checksPageRows(findings: readonly Finding[]): Finding[] {
  const ordered = orderFindings(findings);
  return CHECK_GROUPS.flatMap((group) => ordered.filter((f) => group.includes(checkStatus(f))));
}

export interface ChecksAnchors {
  /** Each row's one anchor. */
  byRow: Map<Finding, string>;
  /** A check's first row. */
  firstRow: Map<string, string>;
  /** The row of a check on a column, by `<check id>:<position>`. */
  byColumn: Map<string, string>;
  /** Every anchor the page has. */
  ids: Set<string>;
}

export const checkAnchor = (checkId: string) => `check-${checkId}`;
const columnKey = (checkId: string, position: number) => `${checkId}:${position}`;

export function checksPageAnchors(findings: readonly Finding[]): ChecksAnchors {
  const out: ChecksAnchors = { byRow: new Map(), firstRow: new Map(), byColumn: new Map(), ids: new Set() };
  const rowsSeen = new Map<string, number>();
  for (const f of checksPageRows(findings)) {
    const n = (rowsSeen.get(f.checkId) ?? 0) + 1;
    rowsSeen.set(f.checkId, n);
    const position = typeof f.position === "number" ? f.position : null;
    const candidates = [
      n === 1 ? checkAnchor(f.checkId) : null,
      position === null ? null : `check-${f.checkId}-col-${position}`,
      `check-${f.checkId}-row-${n}`,
    ];
    const id = candidates.find((c): c is string => c !== null && !out.ids.has(c))!;
    out.ids.add(id);
    out.byRow.set(f, id);
    if (n === 1) out.firstRow.set(f.checkId, id);
    if (position !== null && !out.byColumn.has(columnKey(f.checkId, position))) out.byColumn.set(columnKey(f.checkId, position), id);
  }
  return out;
}

/** Where a link to a check lands: its column's row when asked and the page has it, else its first row. */
export function checkRowAnchor(anchors: ChecksAnchors, checkId: string, position: number | null = null): string {
  const column = position === null ? undefined : anchors.byColumn.get(columnKey(checkId, position));
  return column ?? anchors.firstRow.get(checkId) ?? checkAnchor(checkId);
}
