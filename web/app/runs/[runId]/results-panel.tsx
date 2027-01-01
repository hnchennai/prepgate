import { Download } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { VerdictLabel } from "@/components/verdict-label";
import { downloadHref, type Downloads, type DownloadWord } from "@/lib/downloads";
import { formatFileSize } from "@/lib/format";
import type { ScoresRead } from "@/lib/readiness-view";
import { exportMarkHeadWords, PANEL_WORDS } from "@/lib/readiness-words";

/**
 * What a finished Apply gives (D68, D72): each scored use case's verdict and any export mark, then
 * the evidence pack and the masked file to download. The verdicts come first at every width, so
 * "Not ready" is read before a button is reached. The downloads never depend on the verdicts.
 */
export function ResultsPanel({ runId, downloads, read }: { runId: string; downloads: Downloads; read: ScoresRead }) {
  const { pack, masked } = downloads;
  return (
    <section className="grid gap-6 rounded-lg border border-rule bg-surface p-6 min-[1024px]:grid-cols-2" data-testid="results">
      <div className="grid content-start justify-items-start gap-3" data-testid="readiness-summary">
        <h2 className="text-section">Readiness</h2>
        {read.kind === "ok" ? (
          <ul className="grid gap-1.5">
            {read.scores.results.map((result) => (
              <li key={result.useCase} className="flex flex-wrap gap-x-2" data-testid="readiness-line" data-use-case={result.useCase}>
                <span className="font-medium">{result.title}:</span>
                <VerdictLabel verdict={result.verdict} />
                {result.exportMark ? <span className="font-medium">{exportMarkHeadWords(result.exportMark)}</span> : null}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-ink-muted">{PANEL_WORDS.unreadable}</p>
        )}
        <Link href={`/runs/${runId}/readiness`} className="underline underline-offset-2" data-testid="readiness-link">
          Open readiness
        </Link>
      </div>
      <div className="grid content-start justify-items-start gap-3" data-testid="downloads">
        <h2 className="text-section">Downloads</h2>
        {pack === null ? (
          <p className="text-ink-muted">The evidence pack is not in this run&apos;s folder. Start a new run with the original file to write it again.</p>
        ) : (
          <DownloadLink runId={runId} word="pack" variant="primary" label="Evidence pack (PDF)" size={pack} />
        )}
        {masked === null ? (
          <p className="text-ink-muted">The masked file is not in this run&apos;s folder. Start a new run with the original file to write it again.</p>
        ) : (
          <DownloadLink runId={runId} word="masked" variant="secondary" label={`Masked file (${masked.format})`} size={masked.size} />
        )}
      </div>
    </section>
  );
}

/**
 * A plain link, not next/link: the router must not fetch the file ahead of a press. It has no
 * `download` attribute: the browser would save a refusal page as if it were the file.
 */
function DownloadLink({ runId, word, variant, label, size }: { runId: string; word: DownloadWord; variant: "primary" | "secondary"; label: string; size: number }) {
  return (
    <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <Button asChild variant={variant}>
        <a href={downloadHref(runId, word)} className="no-underline" data-testid={`download-${word}`}>
          <Download aria-hidden="true" />
          {label}
        </a>
      </Button>
      <span className="text-caption text-ink-muted tabular-nums">{formatFileSize(size)}</span>
    </p>
  );
}
