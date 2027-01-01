import type { Metadata } from "next";
import { loadSamples } from "@/lib/server/home";
import { UploadForm } from "./upload-form";

export const metadata: Metadata = { title: "New run" };

export default async function UploadPage() {
  const samples = await loadSamples();
  return (
    <>
      <header className="grid gap-1.5">
        <h1 className="text-title">New run</h1>
        <p className="text-ink-muted">One loan tape, CSV or XLSX. The file stays on this laptop.</p>
        {/* D55, A14: the size cap, in rows a person can picture. */}
        <p className="text-ink-muted">Up to 50 MB. A 42-column file reaches that near 1,30,000 rows.</p>
        {/* S7, DESIGN.md section 9: upload is a desktop task, and says so below 1024 px. At 701 px
            and less the layout's own desktop note says it, so this one stands aside there. */}
        <p className="font-medium max-[701px]:hidden min-[1024px]:hidden" data-testid="desktop-task">
          Uploading a file is a desktop task. Use a laptop or a wider window.
        </p>
      </header>
      <UploadForm samples={samples} />
    </>
  );
}
