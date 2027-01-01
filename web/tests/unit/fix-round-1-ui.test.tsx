// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { checkElement } from "../helpers/axe";

// Slice 2b-2 fix round 1, B1 and the screen items: each behaviour has a test that fails if it goes.

const refresh = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh }), unstable_rethrow: () => {} }));
const uploadAndInspect = vi.fn(async (data: FormData) => ({ sent: data.has("file"), kind: "refused" as const, reason: "engine_down" as const, message: "The engine is not running, so nothing was stored. Start it, then upload again." }));
vi.mock("@/app/upload/actions", () => ({ uploadAndInspect: (data: FormData) => uploadAndInspect(data) }));
const startInspect = vi.fn(async () => ({ what: "x", next: "y" }));
const cancelJob = vi.fn(async () => ({ what: "x", next: "y" }));
vi.mock("@/app/runs/[runId]/actions", () => ({ startInspect: (...a: unknown[]) => startInspect(...(a as [])), cancelJob: (...a: unknown[]) => cancelJob(...(a as [])), deleteRun: vi.fn() }));
// Slice 6: the page asks for the sample files, which are read per request. Here there are none.
vi.mock("@/lib/server/home", () => ({ loadSamples: async () => [] }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// jsdom has <dialog> but not its modal methods. The stand-ins only toggle `open`.
if (!HTMLDialogElement.prototype.showModal) {
  HTMLDialogElement.prototype.showModal = function () {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function () {
    this.removeAttribute("open");
  };
}

let container: HTMLDivElement;
let root: Root;
beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  refresh.mockClear();
  uploadAndInspect.mockClear();
  startInspect.mockClear();
  cancelJob.mockClear();
});
// D77: whatever state a test ends in, axe-core finds nothing wrong with it.
afterEach(async () => {
  vi.useRealTimers();
  const found = await checkElement(container);
  act(() => root.unmount());
  container.remove();
  expect(found).toEqual([]);
});

const show = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
};
// A PendingButton holds both its labels; its name is the visible one.
const nameOf = (b: HTMLButtonElement) => (b.querySelector("[data-slot='label-visible']")?.textContent ?? b.textContent ?? "").trim();
const buttonNamed = (name: string) => [...container.querySelectorAll("button")].find((b) => nameOf(b) === name)!;
const click = async (el: HTMLElement) => {
  await act(async () => el.click());
};

describe("B1: Still working appears after 8 s of running, not before", () => {
  it("is hidden at 7.9 s and shown at 8 s", async () => {
    vi.useFakeTimers({ now: new Date("2026-12-11T10:00:00Z"), toFake: ["setTimeout", "clearTimeout", "Date"] });
    const { StillWorking, STILL_WORKING } = await import("@/components/still-working");
    await show(<StillWorking startedAt="2026-12-11T10:00:00+00:00" />);
    const line = () => container.querySelector("[data-testid='still-working']")!;
    await act(async () => vi.advanceTimersByTime(7_900));
    expect(line().textContent).not.toContain(STILL_WORKING);
    expect(line().className).toContain("invisible");
    await act(async () => vi.advanceTimersByTime(100));
    expect(line().textContent).toBe(STILL_WORKING);
  });
});

describe("B1: live refresh reads the page again only while a job runs", () => {
  it("calls router.refresh every interval while running, and never after", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    const { LiveRefresh } = await import("@/components/live-refresh");
    await show(<LiveRefresh active everyMs={1500} />);
    await act(async () => vi.advanceTimersByTime(4_600));
    expect(refresh).toHaveBeenCalledTimes(3);
    await show(<LiveRefresh active={false} everyMs={1500} />);
    await act(async () => vi.advanceTimersByTime(15_000));
    expect(refresh).toHaveBeenCalledTimes(3);
  });

  it("makes no call when no job runs", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    const { LiveRefresh } = await import("@/components/live-refresh");
    await show(<LiveRefresh active={false} />);
    await act(async () => vi.advanceTimersByTime(15_000));
    expect(refresh).not.toHaveBeenCalled();
  });
});

describe("B1 and N2: the cancel dialog", () => {
  it("says cancelling deletes the uploaded file; Keep running makes no call; confirm makes exactly one", async () => {
    const { CancelJob } = await import("@/app/runs/[runId]/run-controls");
    await show(<CancelJob runId="9a8b7c6d5e4f30211203f4e5d6c7b8a9" job="inspect" />);
    const dialog = container.querySelector("dialog")!;
    await click(buttonNamed("Cancel Inspect"));
    expect(dialog.open).toBe(true);
    expect(dialog.textContent).toContain("Cancelling deletes the uploaded file.");
    await click(buttonNamed("Keep running"));
    expect(cancelJob).not.toHaveBeenCalled();

    const confirm = [...dialog.querySelectorAll("button")].find((b) => nameOf(b) === "Cancel Inspect")!;
    await act(async () => {
      confirm.click();
      confirm.click();
    });
    expect(cancelJob).toHaveBeenCalledTimes(1);
  });
});

describe("B1 and N6: Pick a sheet first", () => {
  it("blocks Start Inspect with no call, is announced, and moves focus to the sheet choice", async () => {
    const { PickSheet } = await import("@/app/runs/[runId]/run-controls");
    await show(<PickSheet runId="9a8b7c6d5e4f30211203f4e5d6c7b8a9" sheets={[{ index: 1, name: "Summary", hidden: false }, { index: 2, name: "Loans", hidden: false }]} />);
    await click(buttonNamed("Inspect this sheet"));
    expect(startInspect).not.toHaveBeenCalled();
    const alert = container.querySelector("[role='alert']");
    expect(alert?.textContent).toContain("Pick a sheet first.");
    expect(document.activeElement).toBe(container.querySelector("input[type='radio']"));
  });

  it("marks a hidden sheet, and still offers it", async () => {
    const { PickSheet } = await import("@/app/runs/[runId]/run-controls");
    await show(<PickSheet runId="9a8b7c6d5e4f30211203f4e5d6c7b8a9" sheets={[{ index: 1, name: "Loans", hidden: false }, { index: 2, name: "Workings", hidden: true }]} />);
    const labels = [...container.querySelectorAll("label")].map((l) => l.textContent);
    expect(labels).toEqual(["Sheet 1Loans", "Sheet 2Workings(hidden in Excel)"]);
    expect(container.querySelectorAll("input[type='radio']:not([disabled])")).toHaveLength(2);
  });

  it("fix round 2: a sheet already chosen is preselected and named as this run's, the others not offered", async () => {
    const { PickSheet } = await import("@/app/runs/[runId]/run-controls");
    const runId = "9a8b7c6d5e4f30211203f4e5d6c7b8a9";
    await show(<PickSheet runId={runId} chosen={2} sheets={[{ index: 1, name: "Summary", hidden: false }, { index: 2, name: "Loans", hidden: false }, { index: 3, name: "Notes", hidden: false }]} />);
    const radios = [...container.querySelectorAll<HTMLInputElement>("input[type='radio']")];
    expect(radios.map((r) => r.checked)).toEqual([false, true, false]);
    expect(radios.map((r) => r.disabled)).toEqual([true, false, true]);
    expect(container.textContent).toContain("Sheet 2 is the sheet chosen for this run.");
    await click(buttonNamed("Inspect this sheet"));
    expect(container.textContent).not.toContain("Pick a sheet first.");
    expect(startInspect).toHaveBeenCalledTimes(1);
    expect(startInspect).toHaveBeenCalledWith(runId, 2);
  });

  it("D54: a sheet name from the file shows in mono, as the file has it", async () => {
    const { PickSheet } = await import("@/app/runs/[runId]/run-controls");
    await show(<PickSheet runId="9a8b7c6d5e4f30211203f4e5d6c7b8a9" sheets={[{ index: 1, name: "Loans Oct", hidden: false }, { index: 2, name: "Notes", hidden: false }]} />);
    const name = [...container.querySelectorAll("span")].find((s) => s.textContent === "Loans Oct")!;
    expect(name.className).toContain("font-mono");
  });
});

const FILE_NAME = "Ravi_Kumar_PAN_list.csv";

async function chooseFile(file: File) {
  const input = container.querySelector<HTMLInputElement>("input[type='file']")!;
  Object.defineProperty(input, "files", { value: [file], configurable: true });
  await act(async () => input.dispatchEvent(new Event("change", { bubbles: true })));
}

async function fillForm() {
  const set = (name: string, value: string) => {
    const el = container.querySelector<HTMLInputElement>(`[name='${name}']`)!;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    setter.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  };
  await act(async () => {
    set("dataset_name", "Synthetic book");
    set("source_system", "Synthetic LOS");
    set("owner", "Demo owner");
    set("as_of", "2026-10-31");
  });
}

describe("the upload form", () => {
  it("B1: refuses a file over 50 MB before sending anything", async () => {
    const { UploadForm } = await import("@/app/upload/upload-form");
    await show(<UploadForm />);
    await fillForm();
    const big = new File(["x"], "big.csv");
    Object.defineProperty(big, "size", { value: 52_428_801 });
    await chooseFile(big);
    await click(buttonNamed("Upload and inspect"));
    expect(uploadAndInspect).not.toHaveBeenCalled();
    expect(container.textContent).toContain("This file is 50.1 MB. The limit is 50 MB. Nothing was stored.");
  });

  it("S4: the chosen file's name is nowhere in the form, its size is", async () => {
    const { UploadForm } = await import("@/app/upload/upload-form");
    await show(<UploadForm />);
    await chooseFile(new File(["loan_id\nSYN1\n"], FILE_NAME));
    expect(container.innerHTML).not.toContain("Ravi");
    const input = container.querySelector<HTMLInputElement>("input[type='file']")!;
    expect(input.className).toContain("sr-only");
    expect(input.tabIndex).toBe(-1);
    const chooser = buttonNamed("Choose a file");
    expect(chooser).toBeTruthy();
    expect(container.querySelector("[data-testid='file-size']")!.textContent).toBe("1 file chosen, 13 bytes.");
  });

  it("D51, D53: synthetic is ticked by default; purpose and retention are there; the file goes in the post", async () => {
    const { UploadForm } = await import("@/app/upload/upload-form");
    await show(<UploadForm />);
    const synthetic = container.querySelector<HTMLInputElement>("input[name='synthetic']")!;
    expect(synthetic.type).toBe("checkbox");
    expect(synthetic.checked).toBe(true);
    expect(container.querySelector("input[name='purpose']")).not.toBeNull();
    expect(container.querySelector("input[name='retention']")).not.toBeNull();
    await fillForm();
    const file = new File(["loan_id\nSYN1\n"], FILE_NAME);
    await chooseFile(file);
    await click(buttonNamed("Upload and inspect"));
    expect(uploadAndInspect).toHaveBeenCalledTimes(1);
    const sent = uploadAndInspect.mock.calls[0]![0];
    expect(sent.get("synthetic")).toBe("yes");
    expect(sent.get("file")).toBe(file);
  });

  it("N7: a submit, as Enter in a field would make, sends nothing", async () => {
    const { UploadForm } = await import("@/app/upload/upload-form");
    await show(<UploadForm />);
    await fillForm();
    await chooseFile(new File(["loan_id\nSYN1\n"], FILE_NAME));
    const form = container.querySelector("form")!;
    const event = new Event("submit", { bubbles: true, cancelable: true });
    await act(async () => form.dispatchEvent(event));
    expect(event.defaultPrevented).toBe(true);
    expect(uploadAndInspect).not.toHaveBeenCalled();
  });
});

describe("D50: the form rules the maintainer chose", () => {
  it("all three use cases start ticked, and the as-of date has no default", async () => {
    const { UploadForm } = await import("@/app/upload/upload-form");
    await show(<UploadForm />);
    const useCases = [...container.querySelectorAll<HTMLInputElement>("input[name='use_cases']")];
    expect(useCases.map((u) => [u.value, u.checked])).toEqual([
      ["credit_model", true],
      ["rag_llm", true],
      ["collections_bot", true],
    ]);
    expect(container.querySelector<HTMLInputElement>("input[name='as_of']")!.value).toBe("");
  });
});

describe("the upload page", () => {
  it("D55 and S7: states the size limit in rows, and says upload is a desktop task on small screens", async () => {
    const { default: UploadPage } = await import("@/app/upload/page");
    await show(await UploadPage());
    expect(container.textContent).toContain("Up to 50 MB. A 42-column file reaches that near 1,30,000 rows.");
    const note = container.querySelector("[data-testid='desktop-task']")!;
    expect(note.textContent).toBe("Uploading a file is a desktop task. Use a laptop or a wider window.");
    expect(note.className).toContain("min-[1024px]:hidden");
    expect(note.className).toContain("max-[701px]:hidden");
  });
});
