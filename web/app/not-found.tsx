import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = { title: "Not found" };

export default function NotFound() {
  return (
    <section className="grid justify-items-start gap-3" data-testid="not-found">
      <h1 className="text-title">Not found</h1>
      <p className="text-ink-muted">There is no run or page at this address.</p>
      <Link href="/">Back to runs</Link>
    </section>
  );
}
