// @vitest-environment jsdom
import { act, cloneElement, isValidElement, type ReactElement, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import RunPage from "@/app/runs/[runId]/page";
import { deriveStage, type Job } from "@/lib/stage";
import { checkElement } from "../helpers/axe";

// Fix round 2, item 16: the run page changes in place as a job ends. A screen reader says an alert when
// it comes onto the page. An element that was there and is only now called an alert may not be said.

const RUN = "8a9b0c1d2e3f405162738495a6b7c8d9";
const now = vi.hoisted(() => ({ state: {} as Record<string, unknown> }));
vi.mock("@/lib/server/home", () => ({ loadRunState: async () => ({ kind: "found", state: now.state }), loadRawFile: async () => null, loadDownloads: vi.fn(), loadInspect: vi.fn(), loadScores: vi.fn() }));
vi.mock("@/app/runs/[runId]/actions", () => ({ cancelJob: vi.fn(), deleteRun: vi.fn(), startInspect: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: () => {} }), notFound: () => {}, unstable_rethrow: () => {} }));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLElement;
let root: Root;
beforeEach(() => {
  container = document.body.appendChild(document.createElement("main"));
  root = createRoot(container);
});
afterEach(async () => {
  const found = await checkElement(container);
  act(() => root.unmount());
  container.remove();
  expect(found).toEqual([]);
});

/** The browser gets the page's own parts already drawn: what a part returns stands in its place, with its
 * key. So two parts that both draw a `<section>` are one element to it. (every-page.test.ts reads the
 * same key in what the real server sends.) */
function asSent(node: ReactNode): ReactNode {
  if (Array.isArray(node)) return node.map(asSent) as ReactNode;
  if (!isValidElement(node)) return node;
  const { type, props, key } = node as ReactElement<{ children?: ReactNode }>;
  if (typeof type === "function" && ["Panel", "Stopped"].includes(type.name)) {
    const drawn = asSent((type as (props: object) => ReactNode)(props));
    return isValidElement(drawn) && drawn.key === null && key !== null ? cloneElement(drawn, { key }) : drawn;
  }
  return props.children === undefined ? node : cloneElement(node as ReactElement<{ children?: ReactNode }>, undefined, ...[asSent(props.children)].flat());
}

const at = "2026-12-28T10:00:00+00:00";
const job = (partial: Partial<Job>): Job => ({ schema: 1, job: "apply", state: "running", error_code: null, started_at: at, finished_at: null, step: null, rows: null, ...partial });
async function page(records: Record<string, unknown>) {
  const files = { job: null, bundleFiles: [], expired: null, ...records } as unknown as Parameters<typeof deriveStage>[0];
  now.state = { run: { runId: RUN, datasetName: "Synthetic book", createdAt: at, asOf: "2026-10-31", sourceSystem: "", owner: "", stage: deriveStage(files) }, job: null, expired: null, sheets: null, chosenSheet: null, hasRawFile: true, bundleFiles: [], ...records };
  const drawn = await RunPage({ params: Promise.resolve({ runId: RUN }), searchParams: Promise.resolve({}) });
  await act(async () => root.render(asSent(drawn)));
}
const alert = () => container.querySelector("[role='alert']");

it.each([
  ["cancelled", { job: job({ state: "cancelled" }) }, "Apply was cancelled"],
  ["failed", { job: job({ state: "failed", error_code: "INTERRUPTED" }) }, "Apply failed"],
  ["unreadable", { jobUnreadable: true }, "This run's state could not be read"],
])("a job that is %s comes onto the page as a new alert", async (_, records, words) => {
  await page({ job: job({}) });
  const running = container.querySelector("[data-testid='running']")!;
  expect(alert()).toBeNull();
  await page(records);
  expect(alert()!.textContent).toContain(words);
  expect(alert()).not.toBe(running);
  expect(running.isConnected).toBe(false);
});

it("the panel of a job that still runs stays the same one, so nothing is said again", async () => {
  await page({ job: job({}) });
  const running = container.querySelector("[data-testid='running']")!;
  await page({ job: job({ step: "ingest", rows: 5 }) });
  expect(container.querySelector("[data-testid='running']")).toBe(running);
});
