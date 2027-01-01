// @vitest-environment jsdom
import { readFileSync } from "node:fs";
import path from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { parseReview, RAW_FILE_DELETED, WITHHELD_WORDS, type Review } from "@/lib/review-view";
import { checkElement } from "../helpers/axe";
import { reviewBody, reviewColumn, TYPED_CANARY } from "../helpers/review";

// Slice 3b-2: the review screen in the browser. The server actions are stand-ins: each test says
// what the save and Apply answer, and when.

type Outcome = Record<string, unknown>;
const saveReviewDraft = vi.fn<(runId: string, draft: unknown) => Promise<Outcome>>();
const applyReview = vi.fn<(runId: string) => Promise<Outcome>>();
const checkReviewAgain = vi.fn<(runId: string) => Promise<Outcome>>();
vi.mock("@/app/runs/[runId]/review/actions", () => ({
  saveReviewDraft: (runId: string, draft: unknown) => saveReviewDraft(runId, draft),
  applyReview: (runId: string) => applyReview(runId),
  checkReviewAgain: (runId: string) => checkReviewAgain(runId),
}));
vi.mock("next/navigation", () => ({ unstable_rethrow: () => {} }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
if (!HTMLDialogElement.prototype.showModal) {
  HTMLDialogElement.prototype.showModal = function () {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function () {
    this.removeAttribute("open");
  };
}

const RUN = "8a9b0c1d2e3f405162738495a6b7c8d9";
const NAMES: Record<number, string> = { 1: "column_001", 2: "PAN", 3: "Disbursed Amt", 4: "Sanction Date", 5: "Date of Birth", 6: "collector_remarks", 7: "converted_flag" };
const ROLES = [
  { id: "loan_id", label: "Loan id", multiple: false },
  { id: "disbursed_amount", label: "Disbursed amount", multiple: false },
  { id: "sanction_date", label: "Sanction date", multiple: false },
  { id: "income", label: "Income", multiple: true },
];

let container: HTMLDivElement;
let root: Root;
beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  saveReviewDraft.mockReset();
  applyReview.mockReset();
  checkReviewAgain.mockReset();
});
// D77: whatever state a test ends in, axe-core finds nothing wrong with it.
afterEach(async () => {
  const found = await checkElement(container);
  act(() => root.unmount());
  container.remove();
  expect(found).toEqual([]);
});

const review = (overrides: Record<string, unknown> = {}, columns?: ReturnType<typeof reviewColumn>[]): Review => parseReview(reviewBody(overrides, columns))!;

async function show(initial: Review = review(), extra: { outcomeProtected?: boolean | null; expiredLine?: string | null; roles?: typeof ROLES } = {}) {
  const { ReviewScreen } = await import("@/app/runs/[runId]/review/review-screen");
  await act(async () =>
    root.render(
      <ReviewScreen head={<h1>Review</h1>} runId={RUN} initial={initial} names={NAMES} roles={extra.roles ?? ROLES} outcomeLabel="Outcome" outcomeProtected={extra.outcomeProtected ?? null} expiredLine={extra.expiredLine ?? null} />,
    ),
  );
}

const row = (position: number) => container.querySelector<HTMLElement>(`[data-testid='review-row-${position}']`)!;
const control = <T extends HTMLElement>(position: number, field: string) => row(position).querySelector<T>(`[data-field='${field}']`);
const text = () => container.textContent ?? "";
const nameOf = (b: HTMLButtonElement) => (b.querySelector("[data-slot='label-visible']")?.textContent ?? b.textContent ?? "").trim();
const buttonNamed = (name: string) => [...container.querySelectorAll("button")].find((b) => nameOf(b) === name);

async function pick(position: number, field: string, value: string) {
  const select = control<HTMLSelectElement>(position, field)!;
  await act(async () => {
    select.value = value;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
async function type(position: number, field: string, value: string) {
  const input = control<HTMLInputElement>(position, field)!;
  await act(async () => {
    setValue.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  return input;
}
async function blur(input: HTMLElement) {
  await act(async () => {
    input.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
  });
}

/** A promise the test resolves itself, to hold a save in flight. */
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}

/** The review the engine would answer after a draft: the roles in it shown as chosen. */
function savedWith(draft: unknown, base: Review = review()): Outcome {
  const entries = new Map((draft as { columns: { position: number; role: string | null; description: string | null }[] }).columns.map((e) => [e.position, e]));
  const body = reviewBody({}, reviewBody().columns.map((c) => ({ ...c, role: c.position === 7 ? "outcome" : (entries.get(c.position)?.role ?? null), description: entries.get(c.position)?.description ?? null })));
  return { kind: "saved", review: parseReview(body) ?? base };
}
const lastDraft = () => saveReviewDraft.mock.calls.at(-1)![1] as { columns: Record<string, unknown>[] };

describe("the link to Apply (slice 6, fix round 2, item 4)", () => {
  const link = () => [...container.querySelectorAll("a")].find((a) => a.textContent === "Go to Apply");

  it("stands by the title, before every other control, and leads to a part that can take the focus", async () => {
    await show();
    expect(container.querySelector("a[href], button, input, select, textarea")).toBe(link());
    expect(link()!.closest("div")!.contains(container.querySelector("h1"))).toBe(true);
    const target = container.querySelector(link()!.getAttribute("href")!)!;
    expect(target.getAttribute("tabindex")).toBe("-1");
    expect(target.querySelector("h2")!.textContent).toBe("Apply");
    expect([...target.querySelectorAll("button")].map(nameOf)).toContain("Apply");
  });

  it("is there while something blocks Apply, as that part says what to do", async () => {
    await show(review({ blocking: [{ position: 2, code: "KEEP_NEEDS_REASON", field: "keep_reason" }] }));
    expect(link()).toBeDefined();
  });

  it.each(["expired", "busy", "job_running"])("is not shown on a read-only review (%s)", async (why) => {
    await show(review({ editable: false, not_editable_because: why }));
    expect(link()).toBeUndefined();
    expect(container.querySelector("h1")).not.toBeNull();
  });
});

describe("two groups and their tags (D56, criteria 2 and 3)", () => {
  it("shows Needs a decision first, then every other column", async () => {
    await show();
    const groups = [...container.querySelectorAll("[data-testid^='group-']")].map((g) => g.getAttribute("data-testid"));
    expect(groups).toEqual(["group-decision", "group-other"]);
    const positions = (group: string) => [...container.querySelectorAll(`[data-testid='${group}'] [data-testid^='review-row-']`)].map((r) => r.getAttribute("data-testid"));
    expect(positions("group-decision")).toEqual(["review-row-2", "review-row-5", "review-row-6"]);
    expect(positions("group-other")).toEqual(["review-row-1", "review-row-3", "review-row-4", "review-row-7"]);
    expect(text()).toContain("Needs a decision");
  });

  it("names each column by its position, in mono, exactly as the safe name", async () => {
    await show();
    for (const [position, name] of Object.entries(NAMES)) {
      const cell = row(Number(position)).querySelector("[data-testid='column-name']")!;
      expect(cell.textContent).toBe(name);
      expect(cell.className).toContain("font-mono");
    }
  });

  it("shows each decision column's why tags in the contract's order", async () => {
    await show(review({}, [reviewColumn(1, { group: "decision", why: ["residual", "needs_review", "pii", "protected"], pii_class: "pan", detected_class: "pan", class_source: "detected", residual: { cells: 3, whole_column: false } })]));
    const tags = [...row(1).querySelectorAll("[data-testid='why-tag']")].map((t) => t.getAttribute("data-why"));
    expect(tags).toEqual(["pii", "needs_review", "protected", "residual"]);
    expect(row(1).querySelector("[data-testid='pii-tag']")?.textContent).toBe("PAN");
  });

  it("criterion 14: after Apply, the outcome column's protected tag is what Apply wrote", async () => {
    const stale = review({ editable: false, not_editable_because: "applied" }, [reviewColumn(1), reviewColumn(7, { role: "outcome", group: "decision", why: ["protected"] })]);
    await show(stale, { outcomeProtected: false });
    expect(row(7).querySelector("[data-why='protected']")).toBeNull();
    await show(stale, { outcomeProtected: true });
    expect(row(7).querySelector("[data-why='protected']")).not.toBeNull();
  });
});

describe("the outcome column (D61 as amended, criterion 4)", () => {
  it("shows its role as Outcome, fixed, with no role, class or masking picker, and a description field", async () => {
    await show();
    expect(control(7, "role")).toBeNull();
    expect(control(7, "pii_class")).toBeNull();
    expect(control(7, "masking_action")).toBeNull();
    expect(row(7).textContent).toContain("Outcome");
    expect(control(7, "description")).not.toBeNull();
  });

  it("no other column offers the outcome role", async () => {
    await show();
    for (const position of [1, 2, 3, 4, 5, 6]) {
      const values = [...control<HTMLSelectElement>(position, "role")!.options].map((o) => o.value);
      expect(values).not.toContain("outcome");
    }
  });

  it("saves its description and no other choice", async () => {
    saveReviewDraft.mockImplementation(async (_r, d) => savedWith(d));
    await show();
    await blur(await type(7, "description", "Converted within 90 days"));
    expect(lastDraft().columns).toEqual([{ position: 7, role: null, pii_class: null, masking_action: null, keep_reason: null, description: "Converted within 90 days", pii_cleared: null }]);
  });
});

describe("the pickers (criteria 5 and 7)", () => {
  it("offers the dictionary's roles plus none, and marks the suggestion", async () => {
    await show();
    const options = [...control<HTMLSelectElement>(1, "role")!.options];
    expect(options.map((o) => o.value)).toEqual(["", "none", "loan_id", "disbursed_amount", "sanction_date", "income"]);
    expect(options.find((o) => o.value === "loan_id")?.textContent).toContain("suggested");
  });

  it("offers the eight masking classes on any column, and none twice", async () => {
    await show();
    for (const position of [1, 2, 3]) {
      const values = [...control<HTMLSelectElement>(position, "pii_class")!.options].map((o) => o.value).filter(Boolean);
      expect(new Set(values).size).toBe(values.length);
      expect(values.every((v) => ["pan", "aadhaar", "mobile", "email", "bank_account", "ifsc", "name", "address"].includes(v))).toBe(true);
    }
    // Item 2: "No class chosen" first, then the detected class as a choice of its own.
    const options = [...control<HTMLSelectElement>(2, "pii_class")!.options];
    expect(options.slice(0, 2).map((o) => [o.value, o.textContent])).toEqual([
      ["", "No class chosen"],
      ["pan", "PAN (detected), confirm"],
    ]);
    expect(control<HTMLSelectElement>(2, "pii_class")!.value).toBe("");
    expect([...control<HTMLSelectElement>(1, "pii_class")!.options].filter((o) => o.value)).toHaveLength(8);
  });

  it("D56 and D58: every other column asks for the role and offers a class, with no masking picker", async () => {
    await show();
    for (const position of [1, 3, 4]) {
      expect(control(position, "role")).not.toBeNull();
      expect(control(position, "pii_class")).not.toBeNull();
      expect(control(position, "masking_action")).toBeNull();
    }
    for (const position of [2, 5, 6]) expect(control(position, "masking_action")).not.toBeNull();
  });

  it("item 1: shows every why tag the GET sends, in order, free_text included", async () => {
    await show();
    expect(row(6).querySelector("[data-testid='pii-tag']")?.textContent).toBe("Free text");
    expect([...row(6).querySelectorAll("[data-testid='why-tag']")].map((t) => t.getAttribute("data-why"))).toEqual(["pii", "free_text", "residual"]);
  });

  it("offers the masking actions the GET gives, with the default first", async () => {
    await show();
    const options = [...control<HTMLSelectElement>(2, "masking_action")!.options];
    expect(options.map((o) => o.value)).toEqual(["", "token", "redact", "drop", "keep"]);
    expect(options[0]!.textContent).toBe("Default (Token)");
  });

  it("shows the reason field when Keep needs a reason, and a description field on every column", async () => {
    await show(review({}, [reviewColumn(1), reviewColumn(2, { group: "decision", why: ["pii"], pii_class: "pan", detected_class: "pan", class_source: "detected", masking_action: "keep", action_source: "user", needs_reason: true })]));
    expect(control(1, "keep_reason")).toBeNull();
    expect(control(2, "keep_reason")).not.toBeNull();
    for (const position of [1, 2]) expect(control(position, "description")).not.toBeNull();
  });
});

describe("Confirm high-confidence roles (D57, criterion 6)", () => {
  it("confirms every high band suggestion still unset, in one save", async () => {
    saveReviewDraft.mockImplementation(async (_r, d) => savedWith(d));
    await show();
    await act(async () => buttonNamed("Confirm high-confidence roles (2)")!.click());
    expect(saveReviewDraft).toHaveBeenCalledTimes(1);
    expect(lastDraft().columns.map((c) => [c.position, c.role])).toEqual([
      [1, "loan_id"],
      [3, "disbursed_amount"],
    ]);
    expect(control<HTMLSelectElement>(1, "role")!.value).toBe("loan_id");
    expect(control<HTMLSelectElement>(4, "role")!.value).toBe("");
  });

  it("is not offered when no column has one", async () => {
    await show(review({}, [reviewColumn(1, { role_suggestion: { role: "loan_id", band: "medium" } }), reviewColumn(2, { role: "income", role_suggestion: { role: "income", band: "high" } })]));
    expect(text()).not.toContain("Confirm high-confidence roles");
  });
});

describe("save on every change (D59, criterion 8)", () => {
  it("saves a pick at once, the whole draft, and shows saving then saved", async () => {
    const held = deferred<Outcome>();
    saveReviewDraft.mockImplementation(() => held.promise);
    await show();
    await pick(4, "role", "sanction_date");
    expect(saveReviewDraft).toHaveBeenCalledTimes(1);
    expect(saveReviewDraft.mock.calls[0]![0]).toBe(RUN);
    expect(lastDraft()).toEqual({ schema: 1, columns: [{ position: 4, role: "sanction_date", pii_class: null, masking_action: null, keep_reason: null, description: null, pii_cleared: null }] });
    expect(container.querySelector("[data-testid='save-status']")!.textContent).toBe("Saving…");
    await act(async () => held.resolve(savedWith(lastDraft())));
    expect(container.querySelector("[data-testid='save-status']")!.textContent).toBe("All changes saved.");
  });

  it("saves typed text when the field loses focus, or on Enter, not on each key", async () => {
    saveReviewDraft.mockImplementation(async (_r, d) => savedWith(d));
    await show();
    const input = await type(3, "description", "Amount paid out");
    expect(saveReviewDraft).not.toHaveBeenCalled();
    await blur(input);
    expect(saveReviewDraft).toHaveBeenCalledTimes(1);
    await type(1, "description", "Internal number");
    await act(async () => {
      control(1, "description")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    expect(saveReviewDraft).toHaveBeenCalledTimes(2);
    // The same text again, nothing changed: no save.
    await blur(control(1, "description")!);
    expect(saveReviewDraft).toHaveBeenCalledTimes(2);
  });

  it("runs one save at a time, and the newest draft wins over a slow earlier answer", async () => {
    const first = deferred<Outcome>();
    const second = deferred<Outcome>();
    saveReviewDraft.mockImplementationOnce(() => first.promise).mockImplementationOnce(() => second.promise);
    await show();
    await pick(4, "role", "income");
    await pick(4, "role", "sanction_date");
    // The second waits for the first.
    expect(saveReviewDraft).toHaveBeenCalledTimes(1);
    // The first answers late, with the older choice.
    await act(async () => first.resolve(savedWith(saveReviewDraft.mock.calls[0]![1])));
    expect(control<HTMLSelectElement>(4, "role")!.value).toBe("sanction_date");
    expect(saveReviewDraft).toHaveBeenCalledTimes(2);
    expect((saveReviewDraft.mock.calls[1]![1] as { columns: { role: string }[] }).columns[0]!.role).toBe("sanction_date");
    expect(container.querySelector("[data-testid='save-status']")!.textContent).toBe("Saving…");
    await act(async () => second.resolve(savedWith(saveReviewDraft.mock.calls[1]![1])));
    expect(control<HTMLSelectElement>(4, "role")!.value).toBe("sanction_date");
    expect(container.querySelector("[data-testid='save-status']")!.textContent).toBe("All changes saved.");
  });

  it("shows a failed save, keeps the choice, and saves again from one press", async () => {
    saveReviewDraft.mockResolvedValueOnce({ kind: "failed", words: { what: "The engine is not running. Nothing was saved.", next: "Start the engine, then press Save again." } });
    await show();
    await pick(4, "role", "sanction_date");
    expect(text()).toContain("The engine is not running. Nothing was saved.");
    expect(control<HTMLSelectElement>(4, "role")!.value).toBe("sanction_date");
    saveReviewDraft.mockImplementation(async (_r, d) => savedWith(d));
    await act(async () => buttonNamed("Save again")!.click());
    expect(saveReviewDraft).toHaveBeenCalledTimes(2);
    expect(container.querySelector("[data-testid='save-status']")!.textContent).toBe("All changes saved.");
  });

  it("treats a thrown action as a failed save", async () => {
    saveReviewDraft.mockRejectedValueOnce(new Error("network"));
    await show();
    await pick(4, "role", "sanction_date");
    expect(container.querySelector("[data-testid='save-status']")!.textContent).toContain("Not saved");
  });
});

describe("a refused save (criterion 9)", () => {
  it("shows each problem against its column and field, and whole-review problems once at the top", async () => {
    saveReviewDraft.mockResolvedValueOnce({
      kind: "refused",
      problems: [
        { position: 3, field: "description", code: "DESCRIPTION_HAS_PII" },
        { position: 4, field: "role", code: "REVIEW_INVALID" },
        { position: null, field: null, code: "REVIEW_INVALID" },
        { position: 99, field: "role", code: "REVIEW_INVALID" },
      ],
    });
    await show();
    await blur(await type(3, "description", TYPED_CANARY));
    const at = (position: number, field: string) => row(position).querySelector(`[data-problem='${field}']`)?.textContent ?? "";
    expect(at(3, "description")).toBe("The description holds something that looks like an ID. Type it without one.");
    expect(at(4, "role")).toContain("This role was refused.");
    const whole = container.querySelectorAll("[data-testid='whole-review-problem']");
    expect(whole).toHaveLength(1);
    // The typed text stays in its field for the person to fix, and is in no message.
    expect(control<HTMLInputElement>(3, "description")!.value).toBe(TYPED_CANARY);
    for (const message of container.querySelectorAll("[data-problem], [data-testid='whole-review-problem'], [data-testid='save-status']")) {
      expect(message.textContent).not.toContain(TYPED_CANARY);
    }
    expect(container.querySelector("[data-testid='save-status']")!.textContent).toContain("Not saved");
  });

  it("shows a withheld saved text as an empty field that says it was refused", async () => {
    await show(review({ blocking: [{ position: 2, code: "KEEP_REASON_HAS_PII", field: "keep_reason" }] }, [
      reviewColumn(2, { group: "decision", why: ["pii"], pii_class: "pan", detected_class: "pan", class_source: "detected", masking_action: "keep", action_source: "user", needs_reason: true, keep_reason_withheld: true }),
      reviewColumn(3, { description_withheld: true }),
    ]));
    expect(control<HTMLInputElement>(2, "keep_reason")!.value).toBe("");
    expect(control<HTMLInputElement>(3, "description")!.value).toBe("");
    expect(row(2).textContent).toContain(WITHHELD_WORDS);
    expect(row(3).textContent).toContain(WITHHELD_WORDS);
  });
});

describe("what Apply will do (D63, criterion 10)", () => {
  it("shows the consequence lines and no verdict, score or gate", async () => {
    await show();
    expect(row(6).textContent).toContain("The residual scan also redacts 312 cells.");
    expect(row(2).textContent).toContain("Apply replaces each value with a token.");
    expect(text()).not.toMatch(/\b(verdict|score|gate|Ready with fixes|Not ready)\b/i);
  });
});

describe("read-only (D59, criterion 11)", () => {
  it.each([
    ["expired", "This run has expired."],
    ["applied", "Apply has started."],
    ["job_running", "A job is running on this run"],
    ["busy", "The engine is working on this run."],
  ] as const)("disables every control when %s, says why, and offers no Apply", async (because, words) => {
    await show(review({ editable: false, not_editable_because: because }), { expiredLine: because === "expired" ? "Expired, raw file deleted" : null });
    const controls = [...container.querySelectorAll<HTMLInputElement | HTMLSelectElement>("select, input")];
    expect(controls.length).toBeGreaterThan(0);
    expect(controls.every((c) => c.disabled)).toBe(true);
    expect(container.querySelector("[data-testid='read-only']")!.textContent).toContain(words);
    expect(buttonNamed("Apply")).toBeUndefined();
    expect(text()).not.toContain("Confirm high-confidence roles");
    if (because === "applied") expect(text()).not.toMatch(/finished/i);
  });

  it("a save answered 409 turns the page read-only from the fresh review, without a reload", async () => {
    saveReviewDraft.mockResolvedValueOnce({ kind: "read_only", review: review({ editable: false, not_editable_because: "expired" }) });
    await show();
    await pick(4, "role", "sanction_date");
    expect(container.querySelector("[data-testid='read-only']")!.textContent).toContain("This run has expired.");
    expect(control<HTMLSelectElement>(4, "role")!.disabled).toBe(true);
    // The fresh review is shown, not the choice that was refused.
    expect(control<HTMLSelectElement>(4, "role")!.value).toBe("");
    expect(buttonNamed("Apply")).toBeUndefined();
  });
});

describe("Apply with the summary (D62, criterion 12)", () => {
  it("opens a dialog with the four counts and the raw file line; confirming starts Apply once", async () => {
    applyReview.mockResolvedValue({ kind: "incomplete", review: null });
    await show(review({ summary: { columns: 7, masked: 3, kept_with_reason: 1, dropped: 2, roles_confirmed: 5 } }));
    const dialog = container.querySelector("dialog")!;
    expect(dialog.textContent).toContain("Columns masked");
    expect(dialog.textContent).toContain("Kept with a reason");
    expect(dialog.textContent).toContain("Dropped");
    expect(dialog.textContent).toContain("5 of 7 columns");
    expect(dialog.textContent).toContain(RAW_FILE_DELETED);
    await act(async () => buttonNamed("Apply")!.click());
    expect(dialog.hasAttribute("open")).toBe(true);
    expect(applyReview).not.toHaveBeenCalled();
    const start = buttonNamed("Start Apply")!;
    await act(async () => {
      start.click();
      start.click();
    });
    expect(applyReview).toHaveBeenCalledTimes(1);
    expect(applyReview).toHaveBeenCalledWith(RUN);
  });

  it("opens no dialog while something blocks: the press shows what blocks, by column and field", async () => {
    await show(review({ blocking: [{ position: 2, code: "KEEP_NEEDS_REASON", field: "keep_reason" }] }));
    const blocks = container.querySelector<HTMLElement>("[data-testid='blocking']")!;
    expect(blocks.textContent).toContain("PAN");
    expect(blocks.textContent).toContain("Keep reason");
    expect(blocks.textContent).toContain("Keep needs a reason.");
    // Item 8: the opener stays enabled.
    expect(buttonNamed("Apply")!.disabled).toBe(false);
    await act(async () => buttonNamed("Apply")!.click());
    expect(container.querySelector("dialog")!.hasAttribute("open")).toBe(false);
    expect(document.activeElement).toBe(blocks);
    expect(container.querySelector("[data-testid='apply-problem']")!.textContent).toContain("Apply did not open.");
  });

  it("a 409 REVIEW_INCOMPLETE shows the blocks of the review read again", async () => {
    applyReview.mockResolvedValue({ kind: "incomplete", review: review({ blocking: [{ position: 6, code: "DESCRIPTION_WORDING", field: "description" }] }) });
    await show();
    await act(async () => buttonNamed("Start Apply")!.click());
    const blocks = container.querySelector("[data-testid='blocking']")!;
    expect(blocks.textContent).toContain("collector_remarks");
    expect(blocks.textContent).toContain("Description");
    expect(text()).toContain("Apply did not start.");
  });

  it("item 8: a press while a save is in flight waits for it, then opens the dialog", async () => {
    const held = deferred<Outcome>();
    saveReviewDraft.mockImplementation(() => held.promise);
    await show();
    // Typed text, then straight to Apply: the field's blur starts the save.
    await blur(await type(3, "description", "Amount paid out"));
    const apply = buttonNamed("Apply")!;
    expect(apply.disabled).toBe(false);
    await act(async () => apply.click());
    const dialog = container.querySelector("dialog")!;
    expect(dialog.hasAttribute("open")).toBe(false);
    await act(async () => held.resolve(savedWith(lastDraft())));
    expect(dialog.hasAttribute("open")).toBe(true);
  });

  it("item 8: a press after a failed save opens no dialog and says why", async () => {
    saveReviewDraft.mockResolvedValueOnce({ kind: "failed", words: { what: "The engine is not running. Nothing was saved.", next: "Start the engine, then press Save again." } });
    await show();
    await pick(4, "role", "sanction_date");
    await act(async () => buttonNamed("Apply")!.click());
    expect(container.querySelector("dialog")!.hasAttribute("open")).toBe(false);
    expect(container.querySelector("[data-testid='apply-problem']")!.textContent).toContain("The last change is not saved.");
  });

  it("item 18: a 409 REVIEW_INCOMPLETE with nothing blocking on the second read says the review changed", async () => {
    applyReview.mockResolvedValue({ kind: "incomplete", review: review() });
    await show();
    await act(async () => buttonNamed("Start Apply")!.click());
    expect(container.querySelector("[data-testid='apply-problem']")!.textContent).toBe("The review changed while Apply was starting.Press Apply again.");
  });

  it("item 20: an Apply 409 other than REVIEW_INCOMPLETE shows its own words", async () => {
    applyReview.mockResolvedValue({ kind: "refused", words: { what: "Apply did not start. The engine cannot run it on this run now.", next: "Reload the page to see where the run is." }, review: null });
    await show();
    await act(async () => buttonNamed("Start Apply")!.click());
    expect(container.querySelector("[data-testid='apply-problem']")!.textContent).toContain("The engine cannot run it on this run now.");
  });
});

// ---------------------------------------------------------------- fix round 1

/** A saved review built from the default body, with each column changed as given. */
function savedAs(changes: Record<number, Record<string, unknown>>, overrides: Record<string, unknown> = {}): Outcome {
  const body = reviewBody(overrides, reviewBody().columns.map((c) => ({ ...c, ...(changes[c.position] ?? {}) })));
  return { kind: "saved", review: parseReview(body)! };
}
const groupOf = (position: number) => row(position).closest("[data-testid^='group-']")!.getAttribute("data-testid");

describe("fix round 1, item 1: a choice never takes a column out of Needs a decision", () => {
  it("keeps a settled column's masking picker, and shows one for a class given in the other group", async () => {
    // The answer to a Drop on column 6: no why code left, the group still decision (engine item 1).
    saveReviewDraft.mockResolvedValueOnce(savedAs({ 6: { why: [], masking_action: "drop", action_source: "user", residual: null } }));
    await show();
    await pick(6, "masking_action", "drop");
    expect(control(6, "masking_action")).not.toBeNull();
    expect(groupOf(6)).toBe("group-decision");
    // A class given to column 1 shows its masking picker at once; the row stays where it is (item 9).
    saveReviewDraft.mockImplementation(() => new Promise(() => {}));
    await pick(1, "pii_class", "name");
    expect(control(1, "masking_action")).not.toBeNull();
    expect(groupOf(1)).toBe("group-other");
  });

  it("shows the masking picker for a column outside the group that the engine answers with a class", async () => {
    await show(review({}, [reviewColumn(1, { group: "other", why: [], pii_class: "name", class_source: "confirmed", class_choice: "name", default_action: "token", masking_action: "token", action_source: "default", offered_actions: ["token", "redact", "drop", "keep"] })]));
    expect(control(1, "masking_action")).not.toBeNull();
  });
});

describe("fix round 1, item 2: the class saved is the class shown", () => {
  it("rebuilds the draft's class from class_choice, and confirming the detected class sends it", async () => {
    saveReviewDraft.mockImplementation(async (_r, d) => savedWith(d));
    await show(review({}, [reviewColumn(2, { group: "decision", why: ["pii"], detected_class: "pan", pii_class: "pan", class_source: "detected", class_choice: "pan" }), reviewColumn(3)]));
    expect(control<HTMLSelectElement>(2, "pii_class")!.value).toBe("pan");
    await pick(3, "role", "income");
    expect(lastDraft().columns.find((c) => c.position === 2)?.pii_class).toBe("pan");
  });
});

describe("fix round 1, item 5: Confirm high-confidence roles skips the clashing columns (D66)", () => {
  it("confirms the rest in one save and says how many were left, and why", async () => {
    saveReviewDraft.mockImplementation(async (_r, d) => savedWith(d));
    await show(review({ outcome_position: null }, [reviewColumn(1, { role_suggestion: { role: "loan_id", band: "high" } }), reviewColumn(2, { role_suggestion: { role: "loan_id", band: "high" } }), reviewColumn(3, { role_suggestion: { role: "disbursed_amount", band: "high" } }), reviewColumn(4, { role_suggestion: { role: "income", band: "high" } }), reviewColumn(5, { role_suggestion: { role: "income", band: "high" } })]));
    await act(async () => buttonNamed("Confirm high-confidence roles (3)")!.click());
    expect(saveReviewDraft).toHaveBeenCalledTimes(1);
    expect(lastDraft().columns.map((c) => [c.position, c.role])).toEqual([
      [3, "disbursed_amount"],
      [4, "income"],
      [5, "income"],
    ]);
    expect(container.querySelector("[data-testid='skipped']")!.textContent).toBe("2 columns were left for you: their suggested role can be held by one column only.");
  });

  it("says each column with a high suggestion and no role chosen takes it (item 21)", async () => {
    await show();
    expect(text()).toContain("Each column with a high-confidence suggestion and no role chosen takes the suggested role.");
  });
});

describe("fix round 1, items 7 and 16: the status bar and the lists at the top", () => {
  it("is sticky, counts a refused save's problems, and lists each with its column and field, linked by position", async () => {
    saveReviewDraft.mockResolvedValueOnce({
      kind: "refused",
      problems: [
        { position: 3, field: "description", code: "DESCRIPTION_HAS_PII" },
        { position: 7, field: "role", code: "REVIEW_INVALID" },
        { position: 4, field: null, code: "REVIEW_INVALID" },
        { position: 99, field: "role", code: "REVIEW_INVALID" },
        { position: 2, field: "pii_cleared", code: "REVIEW_INVALID" },
      ],
    });
    await show();
    await blur(await type(3, "description", TYPED_CANARY));
    const bar = container.querySelector("[data-testid='status-bar']")!;
    expect(bar.className).toContain("sticky");
    // An opaque background from the stylesheet's own tokens, so rows do not show through.
    const css = readFileSync(path.join(process.cwd(), "app", "globals.css"), "utf8");
    const bg = bar.className.match(/\bbg-([a-z-]+)\b/)![1]!;
    expect(css).toContain(`--color-${bg}:`);
    expect(bar.querySelector("[data-testid='save-status']")!.textContent).toBe("Not saved. 5 problems, listed below.");
    const top = [...container.querySelectorAll("[data-testid='top-problem']")].map((li) => li.textContent);
    expect(top).toHaveLength(5);
    expect(top[1]).toContain("converted_flag, Role");
    expect(top[2]).toContain("Sanction Date, the column");
    expect(top[3]).toContain("Column 99, Role");
    expect(top[4]).toContain("PAN, Cleared");
    const links = [...container.querySelectorAll<HTMLAnchorElement>("[data-testid='refused-list'] a")].map((a) => a.getAttribute("href"));
    expect(links).toEqual(["#col-3", "#col-7", "#col-4", "#col-2"]);
    for (const href of links) expect(container.querySelector(href!)).not.toBeNull();
    expect(container.textContent).not.toContain("Each problem is shown on this page");
  });

  it("links each entry of the blocking list to its row", async () => {
    await show(review({ blocking: [{ position: 6, code: "DESCRIPTION_WORDING", field: "description" }] }));
    expect(container.querySelector("[data-testid='blocking'] a")!.getAttribute("href")).toBe("#col-6");
  });
});

describe("fix round 1, item 9: rows keep their place, and focus has somewhere to go", () => {
  it("keeps the order the page loaded with after the engine moves a column", async () => {
    saveReviewDraft.mockResolvedValueOnce(savedAs({ 1: { group: "decision", why: ["pii"], pii_class: "name", class_choice: "name" } }));
    await show();
    await pick(1, "pii_class", "name");
    const positions = (group: string) => [...container.querySelectorAll(`[data-testid='${group}'] [data-testid^='review-row-']`)].map((r) => r.getAttribute("data-testid"));
    expect(positions("group-decision")).toEqual(["review-row-2", "review-row-5", "review-row-6"]);
    expect(positions("group-other")).toEqual(["review-row-1", "review-row-3", "review-row-4", "review-row-7"]);
  });

  it("moves focus to the status bar when Confirm high-confidence roles goes away", async () => {
    saveReviewDraft.mockImplementation(async (_r, d) => savedWith(d));
    await show();
    const button = buttonNamed("Confirm high-confidence roles (2)")!;
    button.focus();
    await act(async () => button.click());
    expect(buttonNamed("Confirm high-confidence roles (2)")).toBeUndefined();
    expect(document.activeElement).toBe(container.querySelector("[data-testid='status-bar']"));
  });

  it("moves focus to the status bar when Save again goes away", async () => {
    saveReviewDraft.mockResolvedValueOnce({ kind: "failed", words: { what: "The engine is not running. Nothing was saved.", next: "Start the engine, then press Save again." } });
    await show();
    await pick(4, "role", "sanction_date");
    saveReviewDraft.mockImplementation(async (_r, d) => savedWith(d));
    const again = buttonNamed("Save again")!;
    again.focus();
    await act(async () => again.click());
    expect(buttonNamed("Save again")).toBeUndefined();
    expect(document.activeElement).toBe(container.querySelector("[data-testid='status-bar']"));
  });
});

describe("fix round 1, item 10: each control is named with its column", () => {
  it("labels every control by the column name's id and its label's id, both made from the position", async () => {
    await show();
    for (const field of ["role", "pii_class", "masking_action", "description"]) {
      const c = control(2, field)!;
      const ids = c.getAttribute("aria-labelledby")!.split(" ");
      expect(ids).toEqual(["col-2-name", `col-2-${field}-label`]);
      expect(ids.map((id) => document.getElementById(id)!.textContent).join(" ")).toMatch(/^PAN /);
    }
    for (const el of container.querySelectorAll("[id]")) expect(el.id).not.toMatch(/PAN|Disbursed|Sanction|collector|converted/);
  });
});

describe("fix round 1, item 11: leaving the page asks first while something is not saved", () => {
  const leave = () => {
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  };

  it("asks while a field is typed but not saved, a save is in flight, or the last save failed", async () => {
    const held = deferred<Outcome>();
    saveReviewDraft.mockImplementationOnce(() => held.promise);
    await show();
    expect(leave()).toBe(false);
    const input = await type(3, "description", "Amount paid out");
    expect(leave()).toBe(true);
    await blur(input);
    expect(leave()).toBe(true);
    await act(async () => held.resolve(savedWith(lastDraft())));
    expect(leave()).toBe(false);
    saveReviewDraft.mockResolvedValueOnce({ kind: "failed", words: { what: "x.", next: "y." } });
    await pick(4, "role", "income");
    expect(leave()).toBe(true);
  });
});

describe("fix round 1, item 12: the keep reason waits in the row", () => {
  const keepColumn = () =>
    review({}, [reviewColumn(2, { group: "decision", why: ["pii"], detected_class: "pan", pii_class: "pan", class_source: "detected", default_action: "token", masking_action: "token", action_source: "default", offered_actions: ["token", "redact", "drop", "keep"] })]);

  it("sends keep_reason with Keep only, and restores it when Keep is picked again", async () => {
    // Each save is answered with the review as it was: the draft on screen is the person's.
    saveReviewDraft.mockImplementation(async () => ({ kind: "saved", review: keepColumn() }));
    await show(keepColumn());
    await pick(2, "masking_action", "keep");
    await blur(await type(2, "keep_reason", "Firm PANs, not customers"));
    expect(lastDraft().columns[0]).toMatchObject({ masking_action: "keep", keep_reason: "Firm PANs, not customers" });
    await pick(2, "masking_action", "token");
    expect(lastDraft().columns[0]).toMatchObject({ masking_action: "token", keep_reason: null });
    await pick(2, "masking_action", "keep");
    expect(lastDraft().columns[0]).toMatchObject({ masking_action: "keep", keep_reason: "Firm PANs, not customers" });
    expect(control<HTMLInputElement>(2, "keep_reason")!.value).toBe("Firm PANs, not customers");
  });

  it("says the masking choice was reset when the class changes", async () => {
    // Each save is answered with the review as it was: the draft on screen is the person's.
    saveReviewDraft.mockImplementation(async () => ({ kind: "saved", review: keepColumn() }));
    await show(keepColumn());
    await pick(2, "masking_action", "redact");
    expect(row(2).querySelector("[data-testid='reset-note']")).toBeNull();
    await pick(2, "pii_class", "aadhaar");
    expect(lastDraft().columns[0]).toMatchObject({ pii_class: "aadhaar", masking_action: null });
    expect(row(2).querySelector("[data-testid='reset-note']")!.textContent).toBe("The masking choice was reset because the class changed.");
  });

  it("item 20: Enter on the keep reason field saves", async () => {
    saveReviewDraft.mockImplementation(async (_r, d) => savedWith(d));
    await show(review({}, [reviewColumn(2, { group: "decision", why: ["pii"], pii_class: "pan", detected_class: "pan", class_source: "detected", masking_action: "keep", action_source: "user", needs_reason: true })]));
    await type(2, "keep_reason", "Firm PANs, not customers");
    expect(saveReviewDraft).not.toHaveBeenCalled();
    await act(async () => {
      control(2, "keep_reason")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    expect(saveReviewDraft).toHaveBeenCalledTimes(1);
    expect(lastDraft().columns[0]).toMatchObject({ keep_reason: "Firm PANs, not customers" });
  });
});

describe("fix round 1, item 3: the reason line goes once a reason is saved", () => {
  it("shows Keep needs a typed reason only while blocking lists it", async () => {
    const keep = { group: "decision", why: ["pii"], pii_class: "pan", detected_class: "pan", class_source: "detected", masking_action: "keep", action_source: "user", needs_reason: true };
    saveReviewDraft.mockResolvedValueOnce({ kind: "saved", review: parseReview(reviewBody({ blocking: [] }, [reviewColumn(2, { ...keep, keep_reason: "Firm PANs, not customers" })]))! });
    await show(review({ blocking: [{ position: 2, code: "KEEP_NEEDS_REASON", field: "keep_reason" }] }, [reviewColumn(2, keep)]));
    expect(row(2).textContent).toContain("Keep needs a typed reason before Apply can start.");
    await blur(await type(2, "keep_reason", "Firm PANs, not customers"));
    expect(row(2).textContent).not.toContain("Keep needs a typed reason before Apply can start.");
  });
});

describe("fix round 1, item 17: a withheld notice goes after a save that sent the field", () => {
  it("stays while typing, and goes once the field is saved", async () => {
    saveReviewDraft.mockImplementation(async (_r, d) => savedWith(d));
    await show(review({}, [reviewColumn(3, { description_withheld: true }), reviewColumn(4, { description_withheld: true })]));
    const input = await type(3, "description", "Amount paid out");
    expect(row(3).textContent).toContain(WITHHELD_WORDS);
    await blur(input);
    expect(row(3).textContent).not.toContain(WITHHELD_WORDS);
    // Column 4's field was not sent: its notice stays.
    expect(row(4).textContent).toContain(WITHHELD_WORDS);
  });
});

describe("fix round 1, item 21: a flagged column says how to settle it", () => {
  it("shows the hint under a row flagged needs review, and not under others", async () => {
    await show();
    expect(row(2).querySelector("[data-testid='settle-hint']")!.textContent).toBe("Pick a class or an action to settle this column.");
    expect(row(3).querySelector("[data-testid='settle-hint']")).toBeNull();
  });
});

describe("fix round 1, item 22: Check again", () => {
  it("reads the review again on a busy page, and the page can change once the engine is free", async () => {
    checkReviewAgain.mockResolvedValueOnce({ kind: "read", review: review({ editable: false, not_editable_because: "busy" }) }).mockResolvedValueOnce({ kind: "read", review: review() });
    await show(review({ editable: false, not_editable_because: "busy" }));
    expect(control<HTMLSelectElement>(4, "role")!.disabled).toBe(true);
    await act(async () => buttonNamed("Check again")!.click());
    expect(checkReviewAgain).toHaveBeenCalledWith(RUN);
    expect(control<HTMLSelectElement>(4, "role")!.disabled).toBe(true);
    await act(async () => buttonNamed("Check again")!.click());
    expect(control<HTMLSelectElement>(4, "role")!.disabled).toBe(false);
    expect(buttonNamed("Apply")).not.toBeUndefined();
  });

  it("is not offered once the review can never change", async () => {
    for (const because of ["expired", "applied"] as const) {
      await show(review({ editable: false, not_editable_because: because }));
      expect(buttonNamed("Check again")).toBeUndefined();
    }
  });

  it("shows why a check failed", async () => {
    checkReviewAgain.mockResolvedValueOnce({ kind: "failed", words: { what: "The engine is not running, so the review could not be read again.", next: "Start the engine, then press Check again." } });
    await show(review({ editable: false, not_editable_because: "job_running" }));
    await act(async () => buttonNamed("Check again")!.click());
    expect(container.querySelector("[data-testid='check-problem']")!.textContent).toContain("could not be read again");
  });
});
