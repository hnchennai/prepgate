import type { Metadata } from "next";
import { ChevronRight } from "lucide-react";
import Link from "next/link";
import { notFound } from "next/navigation";
import { CheckStatusLabel } from "@/components/check-status";
import { checkStatus, leftOutWords, orderFindings, reasonWords, resultWords, statusWords, type CheckStatus } from "@/lib/bundle-words";
import { CHECK_GROUPS, checksPageAnchors } from "@/lib/check-anchors";
import { formatIndianNumber, formatShare } from "@/lib/format";
import type { Finding } from "@/lib/inspect-view";
import { CHECKS_NOTE, INSPECT_ROW_NOTE } from "@/lib/readiness-words";
import { isRunId } from "@/lib/run-id";
import type { CatalogueEntry } from "@/lib/server/catalogue";
import { loadCatalogue, loadInspect, loadRunState } from "@/lib/server/home";
import { NotReady, RunSubpageHead } from "../run-head";
import { LandedRow } from "./landed-row";

// The checks (AC 5, D29): every finding of bundle/findings.json with its check id, name, column,
// count, pass share and status. Each opens to why it matters (D49), then what the check counts
// (config/checks/checks.yaml). Status follows D52: Warning under 98% pass, Minor at 98% or more.
// Each row carries one anchor, on the row itself (slice 4b, D70; lib/check-anchors.ts), so the
// readiness page links here. The row a link lands on is marked and focused (LandedRow).

const GROUPS: { status: readonly CheckStatus[]; title: (n: number) => string; testId: string }[] = [
  { status: CHECK_GROUPS[0]!, title: (n) => `Found something (${formatIndianNumber(n)})`, testId: "group-found" },
  { status: CHECK_GROUPS[1]!, title: (n) => `Could not check (${formatIndianNumber(n)})`, testId: "group-not-checked" },
  { status: CHECK_GROUPS[2]!, title: (n) => `Passed (${formatIndianNumber(n)})`, testId: "group-passed" },
];

export const metadata: Metadata = { title: "Checks" };

export default async function ChecksPage({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;
  if (!isRunId(runId)) notFound();
  const [lookup, bundle, catalogue] = await Promise.all([loadRunState(runId), loadInspect(runId), loadCatalogue()]);
  if (lookup.kind === "missing") notFound();
  const datasetName = lookup.kind === "found" ? lookup.state.run.datasetName : "Run";
  const findings = bundle.findings;
  const ordered = findings ? orderFindings(findings.findings) : [];
  const checks = new Set(ordered.map((f) => f.checkId)).size;
  const anchors = checksPageAnchors(findings ? findings.findings : []);
  const job = lookup.kind === "found" ? lookup.state.job : null;
  const applied = job?.job === "apply" && job.state === "done";
  return (
    <>
      <RunSubpageHead runId={runId} datasetName={datasetName} title="Checks">
        {applied && findings ? (
          <p className="max-w-[90ch] font-medium" data-testid="from-inspect">
            {CHECKS_NOTE[0]}
            <Link href={`/runs/${runId}/readiness`} className="underline underline-offset-2" data-testid="from-inspect-link">
              {CHECKS_NOTE[1]}
            </Link>
            {CHECKS_NOTE[2]}
          </p>
        ) : null}
        {findings ? (
          <div className="grid max-w-[90ch] gap-1 text-ink-muted">
            <p className="tabular-nums">
              {formatIndianNumber(checks)} {checks === 1 ? "check" : "checks"}, {formatIndianNumber(ordered.length)} {ordered.length === 1 ? "result" : "results"}: one for each
              column or group of columns a check looked at.
            </p>
            <p className="tabular-nums" data-testid="left-out">
              {leftOutWords(findings.leftOut)}
            </p>
          </div>
        ) : null}
      </RunSubpageHead>
      {findings === null ? (
        <NotReady runId={runId} what="The checks are not ready" />
      ) : (
        <>
        <LandedRow />
        {GROUPS.map((group) => {
          const items = ordered.filter((f) => group.status.includes(checkStatus(f)));
          return items.length === 0 ? null : (
            <section key={group.testId} className="grid gap-3" data-testid={group.testId}>
              <h2 className="text-section">{group.title(items.length)}</h2>
              <div className="rounded-lg border border-rule bg-surface">
                <div aria-hidden="true" className="hidden grid-cols-[160px_80px_minmax(0,1fr)_minmax(140px,auto)_88px_16px] gap-4 border-b border-rule px-4 py-2 text-caption font-medium text-ink-muted min-[1024px]:grid">
                  <span>Status</span>
                  <span>Check</span>
                  <span>Name and column</span>
                  <span>Result</span>
                  <span className="text-right">Pass share</span>
                  <span />
                </div>
                {items.map((f, i) => (
                  <CheckRow key={`${f.checkId}-${i}`} finding={f} words={catalogue.get(f.checkId) ?? {}} rowId={anchors.byRow.get(f)!} />
                ))}
              </div>
            </section>
          );
        })}
        </>
      )}
    </>
  );
}

function columnsWords(columns: string[]) {
  if (columns.length === 0) return null;
  const shown = columns.slice(0, 3);
  return (
    <span className="block text-caption text-ink-muted">
      {columns.length === 1 ? "Column " : "Columns "}
      {shown.map((c, i) => (
        <span key={`${c}-${i}`}>
          {i > 0 ? ", " : null}
          <span className="font-mono text-mono text-ink">{c}</span>
        </span>
      ))}
      {columns.length > shown.length ? `, and ${formatIndianNumber(columns.length - shown.length)} more` : null}
    </span>
  );
}

/** DESIGN.md section 4: icon, check name, result count, and what it counts on expand. */
function CheckRow({ finding: f, words, rowId }: { finding: Finding; words: CatalogueEntry; rowId: string }) {
  const reason = reasonWords(f.reason);
  return (
    <>
      <details
        id={rowId}
        className="group scroll-mt-4 border-b border-rule last:border-b-0 outline-accent target:bg-accent-soft focus:outline-2 focus:outline-offset-[-2px] data-landed:bg-accent-soft"
        data-testid="check-row"
        data-check={f.checkId}
      >
        <summary className="grid cursor-pointer list-none grid-cols-[minmax(0,1fr)_16px] items-center gap-x-4 gap-y-1 px-4 py-2 transition-colors duration-150 ease-out hover:bg-accent-soft focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-accent min-[1024px]:min-h-10 min-[1024px]:grid-cols-[160px_80px_minmax(0,1fr)_minmax(140px,auto)_88px_16px] [&::-webkit-details-marker]:hidden">
          <span className="min-[1024px]:col-auto">
            <CheckStatusLabel status={checkStatus(f)} label={statusWords(f)} />
          </span>
          <span className="font-mono text-mono max-[1023px]:hidden">{f.checkId}</span>
          <span className="min-w-0 max-[1023px]:col-start-1">
            <span className="font-mono text-mono min-[1024px]:hidden">{f.checkId} </span>
            {f.name}
            {columnsWords(f.columns)}
            <span className="hidden text-caption font-medium text-accent group-target:block group-data-landed:block" data-testid="landed-note">
              {INSPECT_ROW_NOTE}
            </span>
          </span>
          <span className="tabular-nums max-[1023px]:col-start-1">{resultWords(f)}</span>
          <span className="text-right tabular-nums max-[1023px]:col-start-1 max-[1023px]:text-left">
            {f.passShare === null ? <span className="text-ink-muted">Not measured</span> : <><span className="sr-only">Pass share </span>{formatShare(f.passShare)}</>}
          </span>
          <ChevronRight aria-hidden="true" className="size-4 text-ink-muted transition-transform duration-200 ease-out group-open:rotate-90 max-[1023px]:col-start-2 max-[1023px]:row-start-1 motion-reduce:transition-none" />
        </summary>
        <div className="grid max-w-[90ch] gap-1 px-4 pb-3.5 text-ink-muted min-[1024px]:pl-[176px]">
          {words.why ? <p>Why it matters: {words.why}</p> : <p>Why it matters is not in the check catalogue.</p>}
          {words.measures ? <p>What it counts: {words.measures}</p> : <p>What it counts is not in the check catalogue.</p>}
          {reason ? <p>{reason}</p> : null}
        </div>
      </details>
    </>
  );
}
