import type { Metadata } from "next";
import { Suspense, type ReactNode } from "react";
import { AppNav } from "@/components/shell/nav";
import { EngineStatusLine, EngineStatusPlaceholder } from "@/components/shell/engine-status";
import { PageFocus } from "@/components/shell/page-focus";
import { inter, plexMono } from "./fonts";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "PrepGate", template: "%s | PrepGate" },
  description: "Pre-flight check for lender data before it reaches an AI model.",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en-IN" className={`${inter.variable} ${plexMono.variable}`}>
      <body className="min-h-screen font-sans">
        <div className="grid min-h-screen grid-cols-[minmax(0,1fr)] grid-rows-[auto_minmax(0,1fr)] lg:grid-cols-[240px_minmax(0,1fr)] lg:grid-rows-1">
          <AppNav />
          <PageFocus />
          <div className="flex min-w-0 flex-col">
            <main className="mx-auto grid w-full max-w-[1200px] flex-1 content-start gap-6 p-4 min-[701px]:p-6">
              <p className="hidden rounded-lg border border-rule bg-surface px-4 py-3 max-[701px]:block" data-testid="desktop-note">
                Upload and masking setup are desktop tasks. Open PrepGate on a laptop to do them. Results read fine here.
              </p>
              <Suspense fallback={<EngineStatusPlaceholder />}>
                <EngineStatusLine />
              </Suspense>
              {children}
            </main>
            <footer className="border-t border-rule px-4 pt-5 pb-10 text-caption text-ink-muted min-[701px]:px-6">
              <p>Pre-flight check. Not a certification.</p>
            </footer>
          </div>
        </div>
      </body>
    </html>
  );
}
