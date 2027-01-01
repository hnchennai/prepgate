import Link from "next/link";
import { shortRunId } from "@/lib/run-id";

/** The head of the run's own pages: where it sits, its title, and the run it belongs to. */
export function RunSubpageHead({ runId, datasetName, title, children }: { runId: string; datasetName: string; title: string; children?: React.ReactNode }) {
  return (
    <header className="grid gap-1.5">
      <p className="text-caption text-ink-muted">
        <Link href="/" className="underline underline-offset-2">
          Runs
        </Link>{" "}
        /{" "}
        <Link href={`/runs/${runId}`} className="underline underline-offset-2">
          {datasetName}
        </Link>{" "}
        / {title}
      </p>
      <h1 className="text-title">{title}</h1>
      <p className="text-caption text-ink-muted">
        {datasetName}, run <span className="font-mono text-mono">{shortRunId(runId)}</span>
      </p>
      {children}
    </header>
  );
}

/** Said when Inspect has not written the file a page reads. */
export function NotReady({ runId, what }: { runId: string; what: string }) {
  return (
    <section className="grid justify-items-start gap-3 rounded-lg border border-rule bg-surface p-6" data-testid="not-ready">
      <h2 className="text-section">{what}</h2>
      <p className="text-ink-muted">It is written when Inspect finishes. The run page shows where the run is.</p>
      <Link href={`/runs/${runId}`}>Back to the run</Link>
    </section>
  );
}
