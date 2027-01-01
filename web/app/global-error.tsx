"use client";

import { ErrorPanel } from "@/components/error-panel";
import { inter, plexMono } from "./fonts";
import "./globals.css";

// The boundary for errors in the root layout. It replaces the layout, so it draws its own document,
// fonts and styles. The error itself is never passed on or shown.
export default function GlobalError({ retry }: { error: unknown; retry: () => void; reset: () => void }) {
  return (
    <html lang="en-IN" className={`${inter.variable} ${plexMono.variable}`}>
      <body className="min-h-screen font-sans">
        <title>PrepGate</title>
        <main className="mx-auto grid w-full max-w-[1200px] content-start gap-6 p-4 min-[701px]:p-6">
          <ErrorPanel retry={retry} />
        </main>
      </body>
    </html>
  );
}
