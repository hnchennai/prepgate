// The two files a run offers once its Apply is done (spec D72, slice 5b). The address holds one of
// two fixed words, never a file name. Safe to import from a page or the route: no server code.

export const DOWNLOAD_WORDS = ["pack", "masked"] as const;
export type DownloadWord = (typeof DOWNLOAD_WORDS)[number];

export const isDownloadWord = (value: string): value is DownloadWord => (DOWNLOAD_WORDS as readonly string[]).includes(value);

export const downloadHref = (runId: string, word: DownloadWord) => `/runs/${runId}/download/${word}`;

/** What the run page offers: each file's size in bytes, or null when it is not there to serve. */
export interface Downloads {
  pack: number | null;
  masked: { format: "CSV" | "XLSX"; size: number } | null;
}

/** Why nothing was sent, in fixed words. */
export const DOWNLOAD_REFUSALS = {
  missing: {
    title: "This run has no such file to download.",
    what: "A run offers its evidence pack and its masked file once Apply has finished. Nothing was sent.",
    next: "Open the run to see where it is.",
  },
  not_matching: {
    title: "The file was not sent.",
    what: "It does not match what the engine recorded when it wrote the file, or that record could not be read. Nothing was changed.",
    next: "Start a new run with the original file to write it again.",
  },
  other_site: {
    title: "The file was not sent.",
    what: "Downloads start only from PrepGate's own pages. Nothing was changed.",
    next: "Open the run and use its download buttons.",
  },
} as const;
export type DownloadRefusal = keyof typeof DOWNLOAD_REFUSALS;
