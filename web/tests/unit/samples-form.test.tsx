// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { UploadProblem } from "@/app/upload/actions";
import { UploadForm } from "@/app/upload/upload-form";
import { sampleFields, type Sample } from "@/lib/samples";
import { checkRunForm, readRunForm } from "@/lib/upload-rules";
import { checkElement } from "../helpers/axe";
import { render, type Rendered } from "../helpers/render";

// Slice 6, part B (D75) in the browser: choosing a sample fills the form, and nothing else is needed.

const uploadAndInspect = vi.hoisted(() => vi.fn<(data: FormData) => Promise<UploadProblem>>());
vi.mock("@/app/upload/actions", () => ({ uploadAndInspect }));

const NBFC: Sample = { word: "nbfc", size: 40_826_453, asOf: "2026-10-31", outcomeColumn: "outcome_a", outcomeMeaning: "converted" };
const PSB: Sample = { word: "psb", size: 5_767_311, asOf: "2026-09-30", outcomeColumn: "OUTCOME_B", outcomeMeaning: "churned" };

let view: Rendered;
beforeEach(async () => {
  uploadAndInspect.mockReset().mockResolvedValue({ kind: "invalid", errors: {} });
  view = await render(<UploadForm samples={[NBFC, PSB]} />);
});
// D77: whatever state a test ends in, axe-core finds nothing wrong with it.
afterEach(async () => {
  const found = await checkElement(view.container);
  view.unmount();
  expect(found).toEqual([]);
});

const field = (name: string) => view.container.querySelector<HTMLInputElement>(`[name='${name}']`)!;
const radio = (word: string) => view.container.querySelector<HTMLInputElement>(`input[name='sample'][value='${word}']`)!;
const choose = (word: string) => act(async () => radio(word).click());
const press = () => act(async () => [...view.container.querySelectorAll("button")].find((b) => b.textContent!.includes("Upload and inspect"))!.click());
const typed = () => Object.fromEntries(Object.keys(sampleFields(NBFC)).map((name) => [name, field(name).value]));
async function ownFile(file: File | null) {
  Object.defineProperty(field("file"), "files", { value: file ? [file] : [], configurable: true });
  await act(async () => field("file").dispatchEvent(new Event("change", { bubbles: true })));
}

describe("the sample choice (item 6)", () => {
  it("is not shown when there are no samples", async () => {
    view.unmount();
    view = await render(<UploadForm samples={[]} />);
    expect(view.container.textContent).not.toContain("sample");
    expect(field("sample")).toBeNull();
  });

  it("offers two samples, each with one line on what it shows, and none is chosen", () => {
    const group = view.container.querySelector("[data-testid='samples']")!;
    expect(group.querySelector("legend")!.textContent).toBe("Use a sample file");
    expect([...group.querySelectorAll("label")].map((l) => [...l.querySelectorAll("span > span")].map((s) => s.textContent))).toEqual([
      ["Retail loan book (CSV)", "Shows PII in columns and in free text, and what masking does to it."],
      ["Bank MIS extract (Excel)", "Shows Excel damage: ID numbers that Excel stored as numbers, and phone numbers that end in .0."],
      [],
    ]);
    expect(group.textContent).toContain("Each holds synthetic data. Choosing one fills in the fields that are empty");
    expect(group.querySelector<HTMLInputElement>("input:checked")!.closest("label")!.textContent).toBe("No sample. I will choose a file of my own.");
  });

  it("speaks of one sample when there is one", async () => {
    view.unmount();
    view = await render(<UploadForm samples={[PSB]} />);
    expect(view.container.querySelector("#sample-hint")!.textContent).toMatch(/^It holds synthetic data\. Choosing it fills/);
    expect(view.container.textContent).not.toMatch(/\b(Both|Each holds)\b/);
  });

  it("fills the whole form, so one press is all that is left, and sends the word and no file", async () => {
    await choose("nbfc");
    expect(typed()).toEqual(sampleFields(NBFC));
    expect(view.container.querySelector("[role='status']")!.textContent).toBe("The form is filled in. Press Upload and inspect.");
    expect(view.container.querySelector("[data-testid='file-size']")!.textContent).toBe("Sample file chosen, 38.9 MB.");
    await press();
    expect(uploadAndInspect).toHaveBeenCalledTimes(1);
    const sent = uploadAndInspect.mock.calls[0]![0];
    expect(sent.getAll("sample")).toEqual(["nbfc"]);
    expect(sent.has("file")).toBe(false);
    expect(sent.get("synthetic")).toBe("yes");
    expect(sent.getAll("use_cases")).toHaveLength(3);
    expect(checkRunForm(readRunForm(sent))).toMatchObject({ ok: true, value: { synthetic: true, outcome: { column: "outcome_a", meaning: "converted" } } });
  });

  it("ticks Synthetic, as every sample is, and the use cases only when none is ticked", async () => {
    const cases = () => [...view.container.querySelectorAll<HTMLInputElement>("[name='use_cases']")];
    await act(async () => (field("synthetic").click(), cases()[0]!.click()));
    await choose("psb");
    expect(field("synthetic").checked).toBe(true);
    expect(cases().map((box) => box.checked)).toEqual([false, true, true]);
    await act(async () => cases().forEach((box) => box.checked && box.click()));
    await choose("nbfc");
    expect(cases().map((box) => box.checked)).toEqual([true, true, true]);
  });

  it("changing the sample keeps what the person typed, before the first one and after it (fix round 1, item 17)", async () => {
    field("dataset_name").value = "My name for it";
    await choose("nbfc");
    expect(typed()).toEqual({ ...sampleFields(NBFC), dataset_name: "My name for it" });
    field("owner").value = "Another team";
    field("as_of").value = "2026-01-31";
    await choose("psb");
    expect(typed()).toEqual({ ...sampleFields(PSB), dataset_name: "My name for it", owner: "Another team", as_of: "2026-01-31" });
    // An outcome column of the person's own is not given the sample's meaning.
    field("outcome_column").value = "my_outcome";
    field("outcome_meaning").value = "";
    await choose("nbfc");
    expect([field("outcome_column").value, field("outcome_meaning").value]).toEqual(["my_outcome", ""]);
  });

  it("a sample can be taken out again: its words go, the person's stay, and no word is sent", async () => {
    await choose("nbfc");
    field("owner").value = "Another team";
    await choose("");
    expect(typed()).toEqual({ ...Object.fromEntries(Object.keys(typed()).map((k) => [k, ""])), owner: "Another team" });
    expect(radio("nbfc").checked).toBe(false);
    expect(view.container.querySelector("[data-testid='file-size']")!.textContent).toBe("No file chosen.");
    await press();
    expect(uploadAndInspect).not.toHaveBeenCalled();
    expect(view.container.textContent).toContain("Choose a file");
    const own = new File(["loan_id\nSYN1\n"], "own.csv");
    for (const [name, value] of Object.entries(sampleFields(PSB))) field(name).value = value;
    await ownFile(own);
    await press();
    expect(uploadAndInspect.mock.calls[0]![0].has("sample")).toBe(false);
  });

  it("another sample replaces the first, and clears the first try's errors", async () => {
    await press();
    expect(view.container.querySelectorAll("[aria-invalid='true']").length).toBeGreaterThan(0);
    await choose("nbfc");
    await choose("psb");
    expect(typed()).toEqual(sampleFields(PSB));
    expect(view.container.querySelectorAll("[aria-invalid='true']")).toHaveLength(0);
  });

  it("a field can still be changed, and the change is what is sent", async () => {
    await choose("nbfc");
    field("owner").value = "Another team";
    await press();
    expect(uploadAndInspect.mock.calls[0]![0].get("owner")).toBe("Another team");
  });
});

describe("a file of the person's own after a sample", () => {
  const own = new File(["loan_id\nSYN1\n"], "own.csv");

  it("clears what the sample filled in, and sends the file and no sample", async () => {
    await choose("nbfc");
    await ownFile(own);
    expect(Object.values(typed()).every((v) => v === "")).toBe(true);
    expect(radio("nbfc").checked).toBe(false);
    expect(view.container.querySelector("[data-testid='file-size']")!.textContent).toBe("1 file chosen, 13 bytes.");
    await press();
    expect(uploadAndInspect).not.toHaveBeenCalled();
    for (const [name, value] of Object.entries(sampleFields(PSB))) if (!name.startsWith("outcome")) field(name).value = value;
    await press();
    const sent = uploadAndInspect.mock.calls[0]![0];
    expect(sent.get("file")).toBe(own);
    expect(sent.has("sample")).toBe(false);
  });

  it("keeps what the person typed over it, and never leaves half of the sample's outcome", async () => {
    await choose("nbfc");
    field("owner").value = "Another team";
    field("outcome_meaning").value = "other";
    await ownFile(own);
    expect(typed()).toEqual({ ...Object.fromEntries(Object.keys(typed()).map((k) => [k, ""])), owner: "Another team" });
    await choose("nbfc");
    field("outcome_column").value = "my_outcome";
    await ownFile(own);
    expect([field("outcome_column").value, field("outcome_meaning").value]).toEqual(["my_outcome", "converted"]);
  });

  it("a cancelled file picker changes nothing", async () => {
    await choose("nbfc");
    await ownFile(null);
    expect(typed()).toEqual(sampleFields(NBFC));
    expect(radio("nbfc").checked).toBe(true);
  });

  it("a sample after an own file takes the file out", async () => {
    await ownFile(own);
    await choose("psb");
    await press();
    expect(uploadAndInspect.mock.calls[0]![0].has("file")).toBe(false);
  });
});
