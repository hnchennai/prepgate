import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  checkRunForm,
  fileRefusal,
  MAX_OUTCOME_COLUMN_CHARS,
  MAX_TEXT_CHARS,
  MAX_UPLOAD_BYTES,
  OUTCOME_MEANINGS,
  USE_CASES,
  type RunForm,
} from "@/lib/upload-rules";
import { read, REPO } from "../helpers/source";

// The web checks a run's details before anything is written, with the engine's own limits
// (run_inputs.py, config/ingest/ingest.yaml), so a refusal shows on the form and not after an upload.

const ingest = read(path.join(REPO, "config", "ingest", "ingest.yaml"));
const listIn = (text: string, key: string) =>
  /\[([^\]]*)\]/
    .exec(new RegExp(`^\\s*${key}:\\s*(\\[[^\\]]*\\])`, "m").exec(text)?.[1] ?? "")?.[1]
    ?.split(",")
    .map((s) => s.trim()) ?? [];

describe("the limits are the engine's (spec section 4, run_inputs.py)", () => {
  it("50 MB is config's max_bytes", () => {
    expect(MAX_UPLOAD_BYTES).toBe(Number(/^\s*max_bytes:\s*(\d+)/m.exec(ingest)?.[1]));
  });

  it("free text is capped at config's max_text_chars", () => {
    expect(MAX_TEXT_CHARS).toBe(Number(/^\s*max_text_chars:\s*(\d+)/m.exec(ingest)?.[1]));
  });

  it("an outcome column name is capped as run_inputs.py caps a column name", () => {
    const runInputs = read(path.join(REPO, "engine", "src", "prepgate_engine", "run_inputs.py"));
    expect(MAX_OUTCOME_COLUMN_CHARS).toBe(Number(/^MAX_NAME_CHARS = (\d+)/m.exec(runInputs)?.[1]));
  });

  it("offers the three use cases of config, with their titles from config/readiness", () => {
    expect(USE_CASES.map((u) => u.id)).toEqual(listIn(ingest, "use_cases"));
    for (const { id, label } of USE_CASES) {
      const yaml = read(path.join(REPO, "config", "readiness", `${id}.yaml`));
      expect(/^use_case: (\S+)$/m.exec(yaml)?.[1]).toBe(id);
      expect(/^title: (.+)$/m.exec(yaml)?.[1]).toBe(label);
    }
  });

  it("offers the outcome meanings of config, in words (AC 3)", () => {
    expect(OUTCOME_MEANINGS.map((m) => m.id)).toEqual(listIn(ingest, "outcome_meanings"));
    expect(OUTCOME_MEANINGS.map((m) => m.label)).toEqual(["Converted", "Churned", "Topped up", "Defaulted", "Other"]);
  });
});

const GOOD: RunForm = {
  datasetName: "Synthetic retail book",
  sourceSystem: "Synthetic LOS",
  owner: "Demo owner",
  asOf: "2026-10-31",
  useCases: ["credit_model", "collections_bot"],
  outcomeColumn: "",
  outcomeMeaning: "",
  purpose: "",
  retention: "",
  synthetic: true,
};

describe("checkRunForm (AC 3)", () => {
  it("passes good details, trimmed, with no outcome", () => {
    const result = checkRunForm({ ...GOOD, datasetName: "  Synthetic retail book " });
    expect(result).toEqual({
      ok: true,
      value: {
        datasetName: "Synthetic retail book",
        sourceSystem: "Synthetic LOS",
        owner: "Demo owner",
        asOf: "2026-10-31",
        useCases: ["credit_model", "collections_bot"],
        outcome: null,
        purpose: null,
        retention: null,
        synthetic: true,
      },
    });
  });

  it("keeps an outcome column with its meaning", () => {
    const result = checkRunForm({ ...GOOD, outcomeColumn: "converted_flag", outcomeMeaning: "converted" });
    expect(result.ok && result.value.outcome).toEqual({ column: "converted_flag", meaning: "converted" });
  });

  it.each([
    ["datasetName", { datasetName: " " }, "Give the dataset a name."],
    ["sourceSystem", { sourceSystem: "" }, "Name the source system."],
    ["owner", { owner: "" }, "Name the data owner."],
    ["asOf", { asOf: "" }, "Give the as-of date."],
    ["asOf", { asOf: "2026-02-30" }, "Give the as-of date."],
    ["useCases", { useCases: [] }, "Pick at least one use case."],
    ["useCases", { useCases: ["credit_model", "credit_model"] }, "Pick from the use cases listed."],
    ["useCases", { useCases: ["fraud"] }, "Pick from the use cases listed."],
    ["outcomeMeaning", { outcomeColumn: "converted_flag" }, "Say what the outcome column means."],
    ["outcomeColumn", { outcomeMeaning: "converted" }, "Name the outcome column, or leave its meaning empty."],
    ["outcomeMeaning", { outcomeColumn: "x", outcomeMeaning: "won" }, "Say what the outcome column means."],
  ] as const)("refuses a bad %s", (field, change, message) => {
    const result = checkRunForm({ ...GOOD, ...change } as RunForm);
    expect(result.ok).toBe(false);
    expect(!result.ok && result.errors[field]).toBe(message);
  });

  it("refuses text over the engine's limit", () => {
    const result = checkRunForm({ ...GOOD, owner: "x".repeat(MAX_TEXT_CHARS + 1) });
    expect(!result.ok && result.errors.owner).toBe(`Use ${MAX_TEXT_CHARS} characters or fewer.`);
    expect(checkRunForm({ ...GOOD, owner: "x".repeat(MAX_TEXT_CHARS) }).ok).toBe(true);
  });

  it("refuses an outcome column name over 256 characters", () => {
    const result = checkRunForm({ ...GOOD, outcomeColumn: "c".repeat(257), outcomeMeaning: "other" });
    expect(!result.ok && result.errors.outcomeColumn).toBe("Use 256 characters or fewer.");
  });

  it.each(["tab\there", "zero​width", "soft­hyphen", "line\nbreak"])("refuses a control or format character: %j", (text) => {
    const result = checkRunForm({ ...GOOD, sourceSystem: text });
    expect(!result.ok && result.errors.sourceSystem).toBe("Remove the hidden or control characters.");
  });

  it("refuses a word that claims more than a pre-flight check can (AC 21)", () => {
    const result = checkRunForm({ ...GOOD, datasetName: "Fully " + "certi" + "fied book" });
    expect(!result.ok && result.errors.datasetName).toBe("Use other words. A pre-flight check cannot make that claim.");
  });
});

describe("fileRefusal (T3, scenario 9)", () => {
  it("passes a file at the cap exactly", () => {
    expect(fileRefusal(MAX_UPLOAD_BYTES)).toBeNull();
  });

  it("refuses one byte over the cap, says how big, and that nothing was stored", () => {
    expect(fileRefusal(MAX_UPLOAD_BYTES + 1)).toBe("This file is 50.1 MB. The limit is 50 MB. Nothing was stored.");
    expect(fileRefusal(70 * 1024 * 1024)).toBe("This file is 70.0 MB. The limit is 50 MB. Nothing was stored.");
  });

  it("refuses an empty file and no file", () => {
    expect(fileRefusal(0)).toBe("This file is empty. Nothing was stored.");
    expect(fileRefusal(null)).toBe("Choose a CSV or XLSX file.");
  });
});

describe("the request limits of next.config.ts (T3)", () => {
  it("let a full upload through whole, and no more: 51 MB is MAX_REQUEST_BYTES", async () => {
    const { MAX_REQUEST_BYTES } = await import("@/lib/upload-rules");
    const config = read(path.join(REPO, "web", "next.config.ts"));
    expect(MAX_REQUEST_BYTES).toBe(51 * 1024 * 1024);
    expect(config).toMatch(/serverActions: \{ bodySizeLimit: "51mb" \}/);
    expect(config).toMatch(/proxyClientMaxBodySize: "51mb"/);
  });
});
