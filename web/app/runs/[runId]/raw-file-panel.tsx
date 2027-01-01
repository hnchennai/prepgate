import { CircleCheck, TriangleAlert } from "lucide-react";
import { formatDateTimeIst } from "@/lib/format";
import { RAW_SENTENCES, sizeWords, type RawFileView } from "@/lib/raw-record";

/** What became of the uploaded file, as the engine recorded it (slice 5b). */
export function RawFilePanel({ view }: { view: RawFileView }) {
  const rows: { label: string; value: string; mono?: boolean }[] = [];
  if (view.kind === "deleted" || view.kind === "several") {
    if (view.sha256 !== null) rows.push({ label: "SHA-256 (file fingerprint)", value: view.sha256, mono: true });
    if (view.sizeBytes !== null) rows.push({ label: "Size", value: sizeWords(view.sizeBytes) });
    rows.push({ label: "Deleted", value: formatDateTimeIst(view.deletedAt) });
    if (view.why !== null) rows.push({ label: "Why", value: view.why });
  }
  const gone = view.kind === "deleted" || view.kind === "several";
  return (
    <section className="grid gap-3 rounded-lg border border-rule bg-surface p-6" data-testid="raw-file" data-state={view.kind}>
      <h2 className="text-section">Raw file</h2>
      <p className="flex items-start gap-2">
        {gone ? (
          <CircleCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-pass" />
        ) : (
          <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warn" />
        )}
        {RAW_SENTENCES[view.kind]}
      </p>
      {rows.length > 0 ? (
        <dl className="grid gap-x-6 gap-y-2 min-[701px]:grid-cols-[max-content_1fr]">
          {rows.map(({ label, value, mono }) => (
            <div key={label} className="contents">
              <dt className="text-ink-muted">{label}</dt>
              <dd className={mono ? "font-mono text-mono break-all" : "tabular-nums"}>{value}</dd>
            </div>
          ))}
        </dl>
      ) : null}
    </section>
  );
}
