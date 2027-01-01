import type { Metadata } from "next";
import { CircleX, TimerOff } from "lucide-react";
import Link from "next/link";
import { notFound } from "next/navigation";
import { LiveRefresh } from "@/components/live-refresh";
import { checksPageAnchors } from "@/lib/check-anchors";
import { boundNeeds, readinessPanel, type ReadinessPanel } from "@/lib/readiness-view";
import { PANEL_WORDS, UNREADABLE_NEXT } from "@/lib/readiness-words";
import { isRunId } from "@/lib/run-id";
import { expiredSentence } from "@/lib/run-view";
import { loadCatalogue, loadColumnNames, loadInspect, loadNeedsFor, loadRoles, loadRunState, loadScores } from "@/lib/server/home";
import { reviewOffered } from "@/lib/stage";
import { RunSubpageHead } from "../run-head";
import { ReadinessCard, type CardContext } from "./readiness-card";

// Readiness (slice 4b, D68 to D70): one card per scored use case, in the order of
// bundle/scores.json. Verdicts come from the engine; this page never scores. Before Apply has
// finished, one line says when readiness is scored (D63).

export const metadata: Metadata = { title: "Readiness" };

export default async function ReadinessPage({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;
  if (!isRunId(runId)) notFound();
  const [lookup, read] = await Promise.all([loadRunState(runId), loadScores(runId)]);
  if (lookup.kind === "missing") notFound();
  const state = lookup.kind === "found" ? lookup.state : null;
  const datasetName = state ? state.run.datasetName : "Run";
  const panel: ReadinessPanel = state === null || state.jobUnreadable ? { kind: "state_unreadable" } : readinessPanel(state.job, state.expired !== null, read);
  const head = (
    <RunSubpageHead runId={runId} datasetName={datasetName} title="Readiness">
      <p className="max-w-[90ch] text-ink-muted">
        One verdict per use case, from the gates first and the score second. A pre-flight check, not a certification.
      </p>
    </RunSubpageHead>
  );
  if (panel.kind !== "cards") {
    return (
      <>
        {head}
        <LiveRefresh active={panel.kind === "applying" || panel.kind === "state_unreadable"} />
        <NotScored runId={runId} panel={panel} expiredWhy={expiredSentence(state?.expired ?? null, state?.job ?? null)} reviewReady={state ? reviewOffered(state.run.stage) : false} />
      </>
    );
  }
  const results = panel.scores.results;
  const [names, roles, catalogue, inspect, needs] = await Promise.all([
    loadColumnNames(runId),
    loadRoles(),
    loadCatalogue(),
    loadInspect(runId),
    Promise.all(results.map((r) => loadNeedsFor(r.config.file))),
  ]);
  const nameByPosition: Record<number, string> = {};
  for (const [position, entry] of names ?? []) nameByPosition[position] = entry.name;
  const labels = new Map(roles.map((r) => [r.id, r.label]));
  const checkNames: Record<string, string> = {};
  for (const [id, entry] of catalogue) if (entry.name) checkNames[id] = entry.name;
  // Positions detection gave a direct identifier class: the identifier gate words them apart from free text.
  const identifiers = new Set<number>();
  for (const [position, pii] of inspect.pii ?? []) if (pii.tag?.direct) identifiers.add(position);
  const base: Omit<CardContext, "needs"> = {
    runId,
    names: nameByPosition,
    // A role the dictionary does not name reads as a plain "a role", never as the raw id.
    roleLabel: (role) => labels.get(role) ?? "Another role",
    checkNames,
    identifiers,
    anchors: checksPageAnchors(inspect.findings?.findings ?? []),
  };
  return (
    <>
      {head}
      {results.map((result, i) => (
        <ReadinessCard key={result.useCase} result={result} ctx={{ ...base, needs: boundNeeds(needs[i] ?? null, result) }} />
      ))}
    </>
  );
}

function NotScored({
  runId,
  panel,
  expiredWhy,
  reviewReady,
}: {
  runId: string;
  panel: Exclude<ReadinessPanel, { kind: "cards" }>;
  expiredWhy: string;
  reviewReady: boolean;
}) {
  const failed = panel.kind === "unreadable" || panel.kind === "state_unreadable" || panel.kind === "apply_failed";
  return (
    <section
      role={failed ? "alert" : undefined}
      className={`grid justify-items-start gap-3 rounded-lg border bg-surface p-6 ${failed ? "border-fail" : "border-rule"}`}
      data-testid="not-scored"
      data-state={panel.kind}
    >
      <p className="flex items-start gap-2 font-medium">
        {failed ? <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-fail" /> : null}
        {panel.kind === "expired" ? <TimerOff aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-ink-muted" /> : null}
        {PANEL_WORDS[panel.kind]}
      </p>
      {panel.kind === "expired" ? <p className="text-ink-muted">{expiredWhy}</p> : null}
      {panel.kind === "unreadable" ? <p className="text-ink-muted">{UNREADABLE_NEXT}</p> : null}
      <p className="flex flex-wrap gap-x-6 gap-y-2">
        {panel.kind === "not_applied" && reviewReady ? (
          <Link href={`/runs/${runId}/review`} data-testid="review-link">
            Open the review
          </Link>
        ) : null}
        <Link href={`/runs/${runId}`}>Back to the run</Link>
      </p>
    </section>
  );
}
