import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { PiiTag } from "@/components/pii-tag";
import { StickyTh, TableScroll } from "@/components/table-scroll";
import { missingWords, typeWords, withheldWords } from "@/lib/bundle-words";
import { formatIndianNumber, formatMonth } from "@/lib/format";
import { QUANTILES, withReviewCleared, type ProfileRow } from "@/lib/inspect-view";
import { isRunId } from "@/lib/run-id";
import { loadInspect, loadReview, loadRunState } from "@/lib/server/home";
import { NotReady, RunSubpageHead } from "../run-head";

// The profile (AC 4, D21, D26, spec section 5): one row per column, from bundle/profile.json.
// Only what the engine wrote is shown. Percentiles only for a column the review shows as cleared
// (D58, slice 3b-2): a class a person gave hides them. With no review state, none are shown.

export const metadata: Metadata = { title: "Profile" };

export default async function ProfilePage({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;
  if (!isRunId(runId)) notFound();
  const [lookup, bundle, review] = await Promise.all([loadRunState(runId), loadInspect(runId), loadReview(runId)]);
  if (lookup.kind === "missing") notFound();
  const datasetName = lookup.kind === "found" ? lookup.state.run.datasetName : "Run";
  const cleared = review.kind === "ok" ? new Map(review.review.columns.map((c) => [c.position, c.cleared])) : null;
  const profile = bundle.profile ? withReviewCleared(bundle.profile, cleared) : null;
  return (
    <>
      <RunSubpageHead runId={runId} datasetName={datasetName} title="Profile">
        {profile ? (
          <p className="max-w-[90ch] text-ink-muted">
            {formatIndianNumber(profile.rows.length)} {profile.rows.length === 1 ? "column" : "columns"}. No cell value is shown. A column cleared of
            personal data shows five rounded percentiles, and nothing more.
          </p>
        ) : null}
        {profile && cleared === null ? (
          <p className="text-ink-muted" data-testid="percentiles-hidden">
            The review could not be read, so no column shows percentiles.
          </p>
        ) : null}
      </RunSubpageHead>
      {profile === null ? (
        <NotReady runId={runId} what="The profile is not ready" />
      ) : (
        <TableScroll label="Profile">
          <table className="w-full border-collapse" data-testid="profile-table">
            <thead>
              <tr>
                <StickyTh className="left-0 z-20 shadow-[inset_-1px_-1px_0_var(--color-rule)]">Column</StickyTh>
                <StickyTh>PII</StickyTh>
                <StickyTh>Type</StickyTh>
                <StickyTh numeric>Missing</StickyTh>
                <StickyTh numeric>Distinct</StickyTh>
                <StickyTh numeric>Length</StickyTh>
                <StickyTh>Value shapes</StickyTh>
                <StickyTh>Percentiles</StickyTh>
              </tr>
            </thead>
            <tbody>
              {profile.rows.map((row) => (
                <ProfileTableRow key={row.position} row={row} />
              ))}
            </tbody>
          </table>
        </TableScroll>
      )}
    </>
  );
}

const muted = (text: string) => <span className="text-ink-muted">{text}</span>;

function ProfileTableRow({ row }: { row: ProfileRow }) {
  return (
    <tr className="border-t border-rule align-top transition-colors duration-150 ease-out first:border-t-0 hover:bg-accent-soft" data-testid="profile-row">
      {/* N5: the column's name stays in view when the table scrolls sideways. */}
      <th scope="row" className="sticky left-0 z-[5] bg-surface px-4 py-2.5 text-left font-normal shadow-[inset_-1px_0_0_var(--color-rule)]" data-testid="profile-column-cell">
        <span className="font-mono text-mono">{row.name}</span>
        {row.headerShown ? null : <span className="block text-caption text-ink-muted">Header not shown</span>}
      </th>
      <td className="px-4 py-2.5">{row.pii ? <PiiTag tag={row.pii} /> : null}</td>
      <td className="px-4 py-2.5 whitespace-nowrap">{typeWords(row.type)}</td>
      <td className="px-4 py-2.5 text-right whitespace-nowrap tabular-nums">{missingWords(row)}</td>
      <td className="px-4 py-2.5 text-right whitespace-nowrap tabular-nums">
        {row.distinct === undefined ? null : row.distinct === null ? muted("Withheld") : formatIndianNumber(row.distinct)}
      </td>
      <td className="px-4 py-2.5 text-right whitespace-nowrap tabular-nums">
        {row.length === undefined ? null : "withheld" in row.length ? muted(withheldWords(row.length.withheld)) : row.length.min === row.length.max ? formatIndianNumber(row.length.min) : `${formatIndianNumber(row.length.min)} to ${formatIndianNumber(row.length.max)}`}
      </td>
      <td className="px-4 py-2.5">
        <Shapes shapes={row.shapes} />
      </td>
      <td className="px-4 py-2.5">
        <Percentiles row={row} />
      </td>
    </tr>
  );
}

function Shapes({ shapes }: { shapes: ProfileRow["shapes"] }) {
  if (shapes === undefined) return null;
  if ("withheld" in shapes) return muted(withheldWords(shapes.withheld));
  return (
    <ul className="grid gap-0.5">
      {shapes.top.slice(0, 3).map((s) => (
        <li key={s.shape} className="flex gap-2 whitespace-nowrap">
          <span className="font-mono text-mono">{s.shape}</span>
          <span className="text-caption text-ink-muted tabular-nums">{formatIndianNumber(s.count)}</span>
        </li>
      ))}
      {shapes.withheldShapes ? (
        <li className="text-caption text-ink-muted tabular-nums">
          {formatIndianNumber(shapes.withheldShapes)} rare {shapes.withheldShapes === 1 ? "shape" : "shapes"} withheld
        </li>
      ) : null}
    </ul>
  );
}

function Percentiles({ row }: { row: ProfileRow }) {
  const p = row.percentiles;
  if (p === null) return null;
  return (
    <dl className="grid grid-cols-[auto_auto] gap-x-2 text-mono whitespace-nowrap tabular-nums">
      {QUANTILES.map((q) => (
        <div key={q} className="contents">
          <dt className="text-caption text-ink-muted">{q}</dt>
          <dd className="font-mono">{p.kind === "numbers" ? formatIndianNumber(p.values[q]) : formatMonth(p.values[q])}</dd>
        </div>
      ))}
    </dl>
  );
}
