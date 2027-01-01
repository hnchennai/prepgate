// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ReviewScreen } from "@/app/runs/[runId]/review/review-screen";
import { parseReview, type Review } from "@/lib/review-view";
import { reviewBody, reviewColumn } from "../helpers/review";

// Fix round 1, item 6: at 1000 columns, a keystroke renders its own row only. Each row works out
// its consequence lines once per render, so the calls count the rows that rendered.

const counted = vi.hoisted(() => ({ rows: 0 }));
vi.mock("@/lib/review-view", async (load) => {
  const real = await load<typeof import("@/lib/review-view")>();
  return {
    ...real,
    consequenceLines: (...args: Parameters<typeof real.consequenceLines>) => {
      counted.rows += 1;
      return real.consequenceLines(...args);
    },
  };
});
const saveReviewDraft = vi.fn();
vi.mock("@/app/runs/[runId]/review/actions", () => ({
  saveReviewDraft: (...a: unknown[]) => saveReviewDraft(...a),
  applyReview: vi.fn(),
  checkReviewAgain: vi.fn(),
}));
vi.mock("next/navigation", () => ({ unstable_rethrow: () => {} }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
if (!HTMLDialogElement.prototype.showModal) HTMLDialogElement.prototype.showModal = function () {};

const RUN = "8a9b0c1d2e3f405162738495a6b7c8d9";
const ROLES = [
  { id: "loan_id", label: "Loan id", multiple: false },
  { id: "income", label: "Income", multiple: true },
];
const COLUMNS = 1000;
const wide: Review = parseReview(
  reviewBody(
    { outcome_position: null, summary: { columns: COLUMNS, masked: 0, kept_with_reason: 0, dropped: 0, roles_confirmed: 0 } },
    Array.from({ length: COLUMNS }, (_, i) =>
      i % 4 === 0
        ? reviewColumn(i + 1, { group: "decision", why: ["pii"], detected_class: "pan", pii_class: "pan", class_source: "detected", default_action: "token", masking_action: "token", action_source: "default", offered_actions: ["token", "redact", "drop", "keep"] })
        : reviewColumn(i + 1),
    ),
  ),
)!;
const names = Object.fromEntries(Array.from({ length: COLUMNS }, (_, i) => [i + 1, `column_${String(i + 1).padStart(4, "0")}`]));

let container: HTMLDivElement;
let root: Root;
beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  counted.rows = 0;
  saveReviewDraft.mockReset();
  saveReviewDraft.mockImplementation(() => new Promise(() => {}));
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
const control = <T extends HTMLElement>(position: number, field: string) => container.querySelector<T>(`[data-testid='review-row-${position}'] [data-field='${field}']`)!;

async function show() {
  await act(async () => root.render(<ReviewScreen head={<h1>Review</h1>} runId={RUN} initial={wide} names={names} roles={ROLES} outcomeLabel="Outcome" outcomeProtected={null} expiredLine={null} />));
}

async function keystroke(input: HTMLInputElement, value: string) {
  await act(async () => {
    setValue.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

async function choose(select: HTMLSelectElement, value: string) {
  await act(async () => {
    select.value = value;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

// A thousand rows take jsdom half a second on a quiet Mac, and ten times that on a busy one: over the
// usual 5 seconds a test gets. What is held here is how many rows render, and that does not change
// with the load. (Slice 6, fix round 2: one test here failed now and then in a full run.)
describe("1000 columns (item 6)", { timeout: 60_000 }, () => {
  it("renders every row once to start", async () => {
    await show();
    expect(counted.rows).toBe(COLUMNS);
  });

  it("a keystroke renders its own row only, and no other", async () => {
    await show();
    counted.rows = 0;
    const input = control<HTMLInputElement>(500, "description");
    await keystroke(input, "A");
    await keystroke(input, "Am");
    expect(counted.rows).toBe(2);
    expect(input.value).toBe("Am");
  });

  it("a select change renders the row it changed only", async () => {
    await show();
    counted.rows = 0;
    await choose(control<HTMLSelectElement>(10, "role"), "income");
    expect(counted.rows).toBe(1);
  });

  it("reports the time a keystroke and a select change take", async () => {
    await show();
    const input = control<HTMLInputElement>(500, "description");
    const keys: number[] = [];
    for (let i = 1; i <= 20; i += 1) {
      const t = performance.now();
      await keystroke(input, "x".repeat(i));
      keys.push(performance.now() - t);
    }
    const picks: number[] = [];
    for (let i = 0; i < 10; i += 1) {
      const t = performance.now();
      await choose(control<HTMLSelectElement>(10 + i, "role"), "income");
      picks.push(performance.now() - t);
    }
    const median = (xs: number[]) => [...xs].sort((a, b) => a - b)[Math.floor(xs.length / 2)]!;
    process.stdout.write(`[item 6] 1000 columns, jsdom: keystroke median ${median(keys).toFixed(1)} ms, select change median ${median(picks).toFixed(1)} ms\n`);
    expect(median(keys)).toBeLessThan(100);
  });
});
