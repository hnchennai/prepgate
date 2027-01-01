import type { Metadata } from "next";
import { CircleX } from "lucide-react";
import Link from "next/link";
import { notFound } from "next/navigation";
import { isRunId } from "@/lib/run-id";
import { expiredSentence, expiredWords } from "@/lib/run-view";
import { outcomeProtectedShown } from "@/lib/review-view";
import { reviewRoles } from "@/lib/server/dictionary";
import { loadColumnNames, loadRawFile, loadReview, loadRoles, loadRunState } from "@/lib/server/home";
import type { ReviewRead } from "@/lib/server/review";
import { NotReady, RunSubpageHead } from "../run-head";
import { ReviewScreen } from "./review-screen";

// The column review (slice 3b-2, D43, D56 to D63): read from the engine with GET /review, names
// joined from bundle/columns.json by position. Saves and Apply go through ./actions.ts.

const READ_WORDS: Record<Exclude<ReviewRead["kind"], "ok" | "not_ready">, { what: string; next: string }> = {
  unreadable: { what: "The review of this run could not be read.", next: "Reload the page. If it happens again, start a new run with the file." },
  engine_down: { what: "The engine is not running, so the review cannot be read.", next: "Start the engine, then reload the page." },
  no_answer: { what: "The engine did not answer in time, so the review cannot be shown.", next: "Reload the page." },
};

export const metadata: Metadata = { title: "Review" };

export default async function ReviewPage({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;
  if (!isRunId(runId)) notFound();
  const [lookup, read, names, roles] = await Promise.all([loadRunState(runId), loadReview(runId), loadColumnNames(runId), loadRoles()]);
  if (lookup.kind === "missing") notFound();
  const datasetName = lookup.kind === "found" ? lookup.state.run.datasetName : "Run";
  const head = (
    <RunSubpageHead runId={runId} datasetName={datasetName} title="Review">
      <p className="max-w-[90ch] text-ink-muted">Confirm each column&apos;s role and masking before Apply. No cell value is shown.</p>
    </RunSubpageHead>
  );
  if (read.kind === "not_ready") {
    return (
      <>
        {head}
        <NotReady runId={runId} what="The review is not ready" />
      </>
    );
  }
  if (read.kind !== "ok") {
    const words = READ_WORDS[read.kind];
    return (
      <>
        {head}
        <section role="alert" className="grid justify-items-start gap-2 rounded-lg border border-fail bg-surface p-6" data-testid="review-unread">
          <p className="flex items-start gap-2 font-medium text-fail">
            <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
            {words.what}
          </p>
          <p className="text-ink-muted">{words.next}</p>
          <Link href={`/runs/${runId}`}>Back to the run</Link>
        </section>
      </>
    );
  }
  const { review } = read;
  const job = lookup.kind === "found" ? lookup.state.job : null;
  const outcome = review.outcome_position;
  // 3b contract note, item 19: once Apply has finished, the outcome column's protected flag is the
  // one Apply wrote to bundle/columns.json. Before that, the GET's own tag is shown.
  const outcomeProtected = outcomeProtectedShown(job, outcome, outcome === null ? undefined : names?.get(outcome)?.protected);
  const nameByPosition: Record<number, string> = {};
  for (const [position, entry] of names ?? []) nameByPosition[position] = entry.name;
  const expired = lookup.kind === "found" ? lookup.state.expired : null;
  const expiredLine = lookup.kind === "found" && expired ? expiredWords(expired, await loadRawFile(lookup.state)) : null;
  return (
    <ReviewScreen
      head={
        <>
          {head}
          {roles.length === 0 ? (
            <p className="text-ink-muted" data-testid="roles-unread">
              The list of column roles could not be read, so only No role can be picked. Reload the page to try again.
            </p>
          ) : null}
        </>
      }
      runId={runId}
      initial={review}
      names={nameByPosition}
      roles={reviewRoles(roles)}
      outcomeLabel={roles.find((r) => r.id === "outcome")?.label ?? "outcome"}
      outcomeProtected={outcomeProtected}
      expiredLine={expiredLine}
      expiredWhy={expired ? expiredSentence(expired, job) : undefined}
    />
  );
}
