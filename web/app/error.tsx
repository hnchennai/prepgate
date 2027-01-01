"use client";

import { ErrorPanel } from "@/components/error-panel";

// The error boundary inside the shell. The error itself is never passed on or shown.
export default function ErrorPage({ retry }: { error: unknown; retry: () => void; reset: () => void }) {
  return <ErrorPanel retry={retry} />;
}
