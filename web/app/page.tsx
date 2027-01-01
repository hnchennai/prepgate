import type { Metadata } from "next";
import { CircleCheck, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { STEP_STATUS_WORD, StepStatusIcon } from "@/components/step-status";
import { StickyTh, TableScroll } from "@/components/table-scroll";
import { formatDateTimeIst, formatIndianNumber } from "@/lib/format";
import { shortRunId } from "@/lib/run-id";
import { FocusOnMount } from "@/components/focus-on-mount";
import { deletedLine, type DeletedRun } from "@/lib/deleted-run";
import { loadDeletedRun, loadRuns, loadUnfinishedDeletes } from "@/lib/server/home";

// The layout's "%s | PrepGate" is for the pages under it, not for the page beside it.
export const metadata: Metadata = { title: "Runs | PrepGate" };

export default async function RunsPage({ searchParams }: { searchParams: Promise<{ deleted?: string | string[] }> }) {
  // The address only names a run id. Whether that run was deleted is read from the engine's record.
  const { deleted: deletedId } = await searchParams;
  const [{ runs, unreadable }, deleted, unfinished] = await Promise.all([loadRuns(), loadDeletedRun(deletedId), loadUnfinishedDeletes()]);
  // The one the address names is said first, and once.
  const others = unfinished.filter(({ runId }) => deleted === null || runId !== deletedId);
  return (
    <>
      <header>
        <h1 className="text-title">Runs</h1>
      </header>

      {deleted && typeof deletedId === "string" ? (
        <FocusOnMount key={deletedId} role="status" data-testid="deleted-run" data-state={deleted.state}>
          <DeletedLine runId={deletedId} run={deleted} />
        </FocusOnMount>
      ) : null}

      {others.length > 0 ? (
        <ul className="grid gap-1.5" data-testid="unfinished-deletes">
          {others.map(({ runId, run }) => (
            <li key={runId}>
              <DeletedLine runId={runId} run={run} />
            </li>
          ))}
        </ul>
      ) : null}

      {unreadable > 0 ? (
        <p className="flex items-center gap-1.5 text-ink-muted" data-testid="unreadable-note">
          <TriangleAlert aria-hidden="true" className="size-4 shrink-0 text-warn" />
          {unreadable === 1
            ? "1 run record could not be read and is not listed. Nothing was changed."
            : `${formatIndianNumber(unreadable)} run records could not be read and are not listed. Nothing was changed.`}
        </p>
      ) : null}

      {runs.length === 0 ? (
        <section className="grid justify-items-start gap-3 rounded-lg border border-dashed border-rule bg-surface p-6" data-testid="empty-state">
          <h2 className="text-lead">No runs yet</h2>
          <p className="text-ink-muted">A run starts with one loan tape, CSV or XLSX.</p>
          {/* A link, not an action: it opens the upload form (D44, DESIGN.md section 4). */}
          <Button asChild variant="primary">
            <Link href="/upload" className="no-underline">
              Upload a file
            </Link>
          </Button>
        </section>
      ) : (
        <TableScroll label="Runs">
          <table className="w-full border-collapse">
            <thead>
              <tr>
                <StickyTh>Dataset</StickyTh>
                <StickyTh>Run</StickyTh>
                <StickyTh>Created</StickyTh>
                <StickyTh>Stage</StickyTh>
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => (
                <tr key={run.runId} className="border-t border-rule first:border-t-0 transition-colors duration-150 ease-out hover:bg-accent-soft">
                  <td className="h-10 px-4 whitespace-nowrap">
                    <Link href={`/runs/${run.runId}`}>{run.datasetName}</Link>
                  </td>
                  <td className="h-10 px-4 font-mono text-mono whitespace-nowrap tabular-nums">{shortRunId(run.runId)}</td>
                  <td className="h-10 px-4 whitespace-nowrap tabular-nums">{formatDateTimeIst(run.createdAt)}</td>
                  <td className="h-10 px-4 whitespace-nowrap">
                    <span className="inline-flex items-center gap-1.5">
                      <StepStatusIcon status={run.stage.current.status} />
                      {run.stage.current.name}: {STEP_STATUS_WORD[run.stage.current.status].toLowerCase()}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableScroll>
      )}
    </>
  );
}

function DeletedLine({ runId, run }: { runId: string; run: DeletedRun }) {
  return (
    <p className="flex items-start gap-1.5">
      {run.state === "deleted" && !run.rawUnconfirmed ? (
        <CircleCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-pass" />
      ) : (
        <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warn" />
      )}
      {deletedLine(runId, run)}
    </p>
  );
}
