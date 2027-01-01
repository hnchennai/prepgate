import type { Metadata } from "next";
import { CircleX, TimerOff, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { notFound } from "next/navigation";
import { LiveRefresh } from "@/components/live-refresh";
import { Stepper } from "@/components/stepper";
import { StillWorking } from "@/components/still-working";
import { Button } from "@/components/ui/button";
import { formatDateTimeIst, formatIndianNumber, formatIsoDate } from "@/lib/format";
import { summarise } from "@/lib/inspect-view";
import { isRunId, shortRunId } from "@/lib/run-id";
import type { CodeWords } from "@/lib/error-codes";
import type { RawFileView } from "@/lib/raw-record";
import { expiredSentence, expiredWords, jobWords, runPanel, startProblem, stepWords, stoppedWords, type RunPanel } from "@/lib/run-view";
import { loadDownloads, loadInspect, loadRawFile, loadRunState, loadScores } from "@/lib/server/home";
import { reviewOffered } from "@/lib/stage";
import { RawFilePanel } from "./raw-file-panel";
import { ResultsPanel } from "./results-panel";
import { CancelJob, DeleteRun, PickSheet, StartInspect } from "./run-controls";

/** An empty field on the run record reads "Not given", never a bare label. */
const orNotGiven = (value: string) => (value.trim() === "" ? "Not given" : value);

const rowsWords = (rows: number) => (rows === 1 ? "1 data row" : `${formatIndianNumber(rows)} data rows`);

export const metadata: Metadata = { title: "Run" };

export default async function RunPage({ params, searchParams }: { params: Promise<{ runId: string }>; searchParams: Promise<{ problem?: string | string[] }> }) {
  const { runId } = await params;
  // S6: why Inspect did not start, carried from the upload. Shown only while it has not started.
  const problem = startProblem((await searchParams).problem);
  // The id is checked before the run store builds any path from it.
  if (!isRunId(runId)) notFound();
  const result = await loadRunState(runId);
  if (result.kind === "missing") notFound();
  if (result.kind === "unreadable") {
    return (
      <section role="alert" className="grid justify-items-start gap-3" data-testid="unreadable-run">
        <h1 className="flex items-center gap-2 text-title">
          <TriangleAlert aria-hidden="true" className="size-6 text-warn" />
          This run&apos;s record could not be read.
        </h1>
        <p>{result.jobMayRun ? "A job may be running on it, so nothing can be started or deleted now. Nothing was changed. This page tries again by itself." : "Nothing was changed."}</p>
        <Link href="/">Back to runs</Link>
        <LiveRefresh active={result.jobMayRun} />
        {result.jobMayRun ? null : <DeleteRun runId={runId} />}
      </section>
    );
  }
  const { state } = result;
  const { run } = state;
  const panel = runPanel(state);
  const rawFile = await loadRawFile(state);
  // The page is read again while a job runs, and while what the run is doing could not be read.
  const reads = panel?.kind === "running" || panel?.kind === "job_unreadable";
  // The raw file panel gives the time when it knows it, so the time is on the page once.
  const expiredAt = rawFile && "deletedAt" in rawFile ? null : (state.expired?.expiredAt ?? null);
  const detail =
    panel?.kind === "running" ? [stepWords(panel.step), panel.rows === null ? null : rowsWords(panel.rows)].filter(Boolean).join(", ") : undefined;

  return (
    <>
      <header className="grid gap-1.5">
        <p className="text-caption text-ink-muted">
          <Link href="/" className="underline underline-offset-2">
            Runs
          </Link>{" "}
          / {run.datasetName}
        </p>
        <h1 className="text-title">{run.datasetName}</h1>
        <p className="flex flex-wrap gap-x-4 gap-y-1 text-caption text-ink-muted tabular-nums">
          <span>
            Run <span className="font-mono text-mono">{shortRunId(run.runId)}</span>
          </span>
          <span>{formatDateTimeIst(run.createdAt)}</span>
          <span>As of {formatIsoDate(run.asOf)}</span>
          <span>Source system: {orNotGiven(run.sourceSystem)}</span>
          <span>Owner: {orNotGiven(run.owner)}</span>
        </p>
      </header>
      {/* D68: the Score step opens the readiness page once it is done. */}
      <Stepper stage={run.stage} detail={detail} links={{ Score: `/runs/${run.runId}/readiness` }} />
      {state.expired ? (
        <section className="grid gap-1 rounded-lg border border-rule bg-surface p-4" data-testid="expired">
          <p className="flex flex-wrap items-center gap-x-2 font-medium">
            <TimerOff aria-hidden="true" className="size-4 shrink-0 text-ink-muted" />
            {expiredWords(state.expired, rawFile)}
            {expiredAt ? <span className="font-normal text-ink-muted tabular-nums">{formatDateTimeIst(expiredAt)}</span> : null}
          </p>
          <p className="text-ink-muted">{expiredSentence(state.expired, state.job)}</p>
        </section>
      ) : null}
      {/* Kept mounted across refreshes: it reads the page again only while a job runs or may. */}
      <LiveRefresh active={reads} />
      {/* Kept mounted too: a screen reader says its words when they change. */}
      <p role="status" className="sr-only" data-testid="job-status">
        {jobWords(panel)}
      </p>
      {/* A new kind of panel is a new element: a screen reader says an alert that comes onto the page,
          and may not say one that was a plain part of it before. */}
      <Panel key={panel?.kind ?? "none"} runId={run.runId} panel={panel} problem={problem} reviewReady={reviewOffered(run.stage)} rawFile={rawFile} />
      {rawFile ? <RawFilePanel view={rawFile} /> : null}
      {panel?.kind === "running" ? (
        <p className="text-ink-muted" data-testid="delete-later">
          To delete this run, cancel the job first.
        </p>
      ) : panel?.kind === "job_unreadable" ? null : (
        <DeleteRun runId={run.runId} />
      )}
    </>
  );
}

function Panel({ runId, panel, problem, reviewReady, rawFile }: { runId: string; panel: RunPanel; problem: CodeWords | null; reviewReady: boolean; rawFile: RawFileView | null }) {
  if (panel === null) return null;
  switch (panel.kind) {
    case "job_unreadable":
      return (
        <section role="alert" className="grid justify-items-start gap-3 rounded-lg border border-rule bg-surface p-6" data-testid="job-unreadable">
          <h2 className="flex items-center gap-2 text-section">
            <TriangleAlert aria-hidden="true" className="size-5 shrink-0 text-warn" />
            This run&apos;s state could not be read
          </h2>
          <p>A job may be running on it, so nothing can be started, cancelled or deleted now. Nothing was changed. This page tries again by itself. If this stays, the run&apos;s record may be damaged: start a new run with the original file.</p>
        </section>
      );
    case "running":
      return (
        <section className="grid justify-items-start gap-3 rounded-lg border border-rule bg-surface p-6" data-testid="running">
          <h2 className="text-section">{panel.job === "inspect" ? "Inspect is running" : "Apply is running"}</h2>
          <p>{stepWords(panel.step)}. This page updates by itself.</p>
          <StillWorking startedAt={panel.startedAt} />
          <CancelJob runId={runId} job={panel.job} />
        </section>
      );
    case "pick_sheet":
      return (
        <section className="grid gap-3 rounded-lg border border-rule bg-surface p-6" data-testid="pick-sheet">
          <h2 className="text-section">This workbook has {formatIndianNumber(panel.sheets.length)} sheets</h2>
          <p className="text-ink-muted">Inspect reads one sheet. Pick it, and Inspect starts.</p>
          <PickSheet runId={runId} sheets={panel.sheets} chosen={panel.chosen} />
        </section>
      );
    case "not_started":
      return (
        <section className="grid justify-items-start gap-3 rounded-lg border border-rule bg-surface p-6" data-testid="not-started">
          <h2 className="text-section">Inspect has not started</h2>
          <p className="text-ink-muted">
            {panel.sheetsListed
              ? "The file is stored. The engine has not started Inspect on it."
              : "The file is stored. The engine has not listed its sheets or started Inspect. Start Inspect tries both again."}
          </p>
          {problem ? (
            <div className="grid gap-1 rounded-lg border border-fail bg-surface p-4" data-testid="start-problem">
              <p className="flex items-start gap-2 font-medium text-fail">
                <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                {problem.what}
              </p>
              <p className="text-ink-muted">{problem.next}</p>
            </div>
          ) : null}
          <StartInspect runId={runId} />
        </section>
      );
    case "no_file":
      return (
        <section className="grid justify-items-start gap-3 rounded-lg border border-rule bg-surface p-6" data-testid="no-file">
          <h2 className="text-section">This run has no file</h2>
          <p className="text-ink-muted">Nothing can run on it. Start a new run with the file.</p>
          <NewRunButton />
        </section>
      );
    case "inspected":
      return <Summary runId={runId} reviewReady={reviewReady} />;
    case "applied":
      return (
        <>
          <Results runId={runId} />
          <Summary runId={runId} reviewReady={reviewReady} applied />
        </>
      );
    case "stopped":
      return <Stopped panel={panel} rawFile={rawFile} />;
  }
}

function NewRunButton() {
  return (
    <Button asChild variant="primary">
      <Link href="/upload" className="no-underline">
        Start a new run
      </Link>
    </Button>
  );
}

async function Summary({ runId, reviewReady, applied = false }: { runId: string; reviewReady: boolean; applied?: boolean }) {
  const bundle = await loadInspect(runId);
  const summary = summarise(bundle.profile, bundle.pii, bundle.findings);
  const stats = [
    { label: "Columns profiled", value: summary.columnsProfiled },
    { label: "Columns tagged PII", value: summary.columnsTaggedPii },
    { label: "Checks with findings", value: summary.checksWithFindings },
  ];
  return (
    <section className="grid gap-4 rounded-lg border border-rule bg-surface p-6" data-testid="summary">
      <h2 className="text-section">{applied ? "What Inspect found" : "Inspect is done"}</h2>
      <dl className="grid gap-4 min-[701px]:grid-cols-3">
        {stats.map((stat) => (
          <div key={stat.label} className="grid gap-0.5">
            <dt className="text-caption text-ink-muted">{stat.label}</dt>
            <dd className="text-section tabular-nums">
              {stat.value === null ? <span className="text-body text-ink-muted">Could not be read</span> : formatIndianNumber(stat.value)}
            </dd>
          </div>
        ))}
      </dl>
      {/* D43: Mask reads "Ready for review" after Inspect. The review is where Apply starts. */}
      {reviewReady ? (
        <p>
          <Button asChild variant="primary">
            <Link href={`/runs/${runId}/review`} className="no-underline" data-testid="review-link">
              Open the review
            </Link>
          </Button>
        </p>
      ) : null}
      <p className="flex flex-wrap gap-x-6 gap-y-2">
        <Link href={`/runs/${runId}/profile`}>Open the profile</Link>
        <Link href={`/runs/${runId}/checks`}>Open the checks</Link>
      </p>
    </section>
  );
}

/** D68 and D72: after Apply, the downloads, and each scored use case's verdict beside them. */
async function Results({ runId }: { runId: string }) {
  const [downloads, read] = await Promise.all([loadDownloads(runId), loadScores(runId)]);
  return <ResultsPanel runId={runId} downloads={downloads} read={read} />;
}

function Stopped({ panel, rawFile }: { panel: Extract<RunPanel, { kind: "stopped" }>; rawFile: RawFileView | null }) {
  const word = panel.job === "inspect" ? "Inspect" : "Apply";
  const words = stoppedWords(panel, rawFile);
  return (
    <section role="alert" className="grid justify-items-start gap-3 rounded-lg border border-fail bg-surface p-6" data-testid="stopped">
      <h2 className="flex items-center gap-2 text-section text-fail">
        <CircleX aria-hidden="true" className="size-5 shrink-0" />
        {panel.state === "failed" ? `${word} failed` : `${word} was cancelled`}
      </h2>
      <p>{words.what}</p>
      <p>{panel.hasResults ? "Results of the last finished Inspect are kept." : "No profile or check results were written."}</p>
      <p className="text-ink-muted">{words.next}</p>
      {panel.code ? (
        <p className="text-caption text-ink-muted">
          Engine code <span className="font-mono text-mono">{panel.code}</span>
        </p>
      ) : null}
      <NewRunButton />
    </section>
  );
}
