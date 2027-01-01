import { REPO, WEB } from "./source";

// What must never reach the browser: engine address, run store location, file paths (AC 10).
const SERVER_ONLY_MARKERS = [
  "PREPGATE_HOME",
  "PREPGATE_ENGINE_URL",
  "127.0.0.1:8787",
  ":8787",
  ".local/prepgate",
  "run.json",
  "job.json",
  "lib/server",
  "node:fs",
  WEB,
  REPO,
];

export function serverMarkersIn(text: string, extra: string[] = []): string[] {
  return [...SERVER_ONLY_MARKERS, ...extra].filter((marker) => text.includes(marker));
}
