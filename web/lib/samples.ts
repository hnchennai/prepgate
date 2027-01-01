// The sample files on the upload page (slice 6, D75). Shared by the browser and the server. What a
// sample is called and says is here. What is true of its data (the as-of date, the outcome column
// and its meaning) comes from the generator's own manifest, read by lib/server/samples.ts.

import type { OutcomeMeaningId } from "@/lib/upload-rules";

/** The closed list. The browser sends one of these words, never a file name or a path. */
export const SAMPLES = {
  nbfc: {
    file: "nbfc_retail_100k.csv",
    label: "Retail loan book (CSV)",
    line: "Shows PII in columns and in free text, and what masking does to it.",
    datasetName: "Sample retail loan book",
    sourceSystem: "PrepGate sample generator",
    owner: "PrepGate demo",
    purpose: "Demo of PrepGate on synthetic data",
    retention: "Delete after the demo",
  },
  psb: {
    file: "psb_mis_extract.xlsx",
    label: "Bank MIS extract (Excel)",
    line: "Shows Excel damage: ID numbers that Excel stored as numbers, and phone numbers that end in .0.",
    datasetName: "Sample bank MIS extract",
    sourceSystem: "PrepGate sample generator",
    owner: "PrepGate demo",
    purpose: "Demo of PrepGate on synthetic data",
    retention: "Delete after the demo",
  },
} as const;

export type SampleWord = keyof typeof SAMPLES;

export function isSampleWord(value: unknown): value is SampleWord {
  return typeof value === "string" && Object.hasOwn(SAMPLES, value);
}

/** One sample as the form offers it. */
export interface Sample {
  word: SampleWord;
  size: number;
  asOf: string;
  outcomeColumn: string;
  outcomeMeaning: OutcomeMeaningId;
}

/** What choosing a sample types into the form, by the name of the form control. */
export function sampleFields(sample: Sample): Record<string, string> {
  const { datasetName, sourceSystem, owner, purpose, retention } = SAMPLES[sample.word];
  return {
    dataset_name: datasetName,
    source_system: sourceSystem,
    owner,
    as_of: sample.asOf,
    outcome_column: sample.outcomeColumn,
    outcome_meaning: sample.outcomeMeaning,
    purpose,
    retention,
  };
}
