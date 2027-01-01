// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CancelJob } from "@/app/runs/[runId]/run-controls";
import { PageFocus } from "@/components/shell/page-focus";
import { jobWords, type RunPanel } from "@/lib/run-view";

// Slice 6, part F (D77), found by walking the app with the keyboard: a page change took the pressed
// control away and left the focus on nothing, and a job ended without a word to a screen reader.

const at = vi.hoisted(() => ({ pathname: "/upload" }));
vi.mock("next/navigation", () => ({ usePathname: () => at.pathname, unstable_rethrow: () => {} }));
const cancelJob = vi.hoisted(() => vi.fn());
vi.mock("@/app/runs/[runId]/actions", () => ({ cancelJob, startInspect: vi.fn(), deleteRun: vi.fn() }));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root;
let container: HTMLElement;
beforeEach(() => {
  at.pathname = "/upload";
  window.history.replaceState(null, "", "/upload");
  container = document.body.appendChild(document.createElement("div"));
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const draw = (pathname: string, main: React.ReactNode) => {
  at.pathname = pathname;
  // Next.js changes the address before it draws the page.
  if (window.location.pathname !== pathname) window.history.pushState(null, "", pathname + window.location.hash);
  return act(async () =>
    root.render(
      <>
        <a href="/upload" id="nav">New run</a>
        <PageFocus />
        <main>{main}</main>
      </>,
    ),
  );
};
const focused = () => document.activeElement;
const pressed = () => {
  container.querySelector("button")!.focus();
  expect(focused()!.tagName).toBe("BUTTON");
};

describe("the focus after a page change", () => {
  it("a first load leaves it where it is", async () => {
    await draw("/upload", <h1>New run</h1>);
    expect(focused()).toBe(document.body);
  });

  it("goes to the new page's title, once its loading state is over", async () => {
    await draw("/upload", <button key="b">Upload and inspect</button>);
    pressed();
    await draw("/runs/x", <p key="l">Loading</p>);
    expect(focused()).toBe(document.body);
    await draw("/runs/x", <h1 key="t">Retail loan book</h1>);
    expect(focused()!.tagName).toBe("H1");
    // It takes the focus, and stays out of the Tab order.
    expect(focused()!.getAttribute("tabindex")).toBe("-1");
  });

  it("stays on a control that is still there, and is never taken from one the person moved to", async () => {
    await draw("/upload", <h1 key="u">New run</h1>);
    container.querySelector<HTMLElement>("#nav")!.focus();
    await draw("/", <h1 key="r">Runs</h1>);
    expect(focused()!.id).toBe("nav");
    await draw("/runs/x", <button key="b">Open</button>);
    pressed();
    await draw("/runs/y", <p key="l">Loading</p>);
    container.querySelector<HTMLElement>("#nav")!.focus();
    await draw("/runs/y", <h1 key="t">Loan book</h1>);
    expect(focused()!.id).toBe("nav");
  });

  it("leaves a link to one check to the row it names", async () => {
    await draw("/runs/x/readiness", <button key="b">Open</button>);
    pressed();
    window.location.hash = "check-CMP-001";
    await draw("/runs/x/checks", <h1 key="t">Checks</h1>);
    expect(focused()).toBe(document.body);
  });

  // Fix round 1, item 14: "Cancel Inspect" goes with its panel, and the page stays.
  const settled = () => act(async () => new Promise((r) => setTimeout(r, 80)));
  const title = <h1 key="t">Loan book</h1>;

  it("goes to the title when the pressed control goes away on the same page", async () => {
    await draw("/runs/x", [title, <button key="b">Cancel Inspect</button>]);
    pressed();
    await draw("/runs/x", [title, <p key="p">Inspect was cancelled</p>]);
    await settled();
    expect(focused()!.tagName).toBe("H1");
  });

  it("also when the press turned the control off before it went", async () => {
    await draw("/runs/x", [title, <button key="b">Start Inspect</button>]);
    pressed();
    await draw("/runs/x", [title, <button key="b" disabled>Starting Inspect…</button>]);
    // A browser takes the focus from a button that is turned off. jsdom does not.
    act(() => (document.activeElement as HTMLElement).blur());
    await settled();
    expect(focused()).toBe(document.body);
    await draw("/runs/x", [title, <p key="p">Inspect is running</p>]);
    await settled();
    expect(focused()!.tagName).toBe("H1");
  });

  it("a page read again while a job runs moves nothing: the control is still there", async () => {
    await draw("/runs/x", [title, <p key="p">Step 1</p>, <button key="b">Cancel Inspect</button>]);
    pressed();
    await draw("/runs/x", [title, <p key="q">Step 2</p>, <button key="b">Cancel Inspect</button>]);
    await settled();
    expect(focused()!.tagName).toBe("BUTTON");
  });

  it("never takes the focus from a field being typed in", async () => {
    await draw("/runs/x", [title, <input key="i" />, <button key="b">Start Inspect</button>]);
    pressed();
    container.querySelector("input")!.focus();
    await draw("/runs/x", [title, <input key="i" />]);
    await settled();
    expect(focused()!.tagName).toBe("INPUT");
    // Nor in the moment between.
    await draw("/runs/x", [title, <input key="i" />, <button key="b">Start Inspect</button>]);
    pressed();
    await draw("/runs/x", [title, <input key="i" />]);
    container.querySelector("input")!.focus();
    await settled();
    expect(focused()!.tagName).toBe("INPUT");
  });

  it("a person who left the control by hand is left alone when it goes later", async () => {
    await draw("/runs/x", [title, <button key="b">Cancel Inspect</button>]);
    pressed();
    act(() => (document.activeElement as HTMLElement).blur());
    await settled();
    await draw("/runs/x", [title, <p key="p">Inspect is done</p>]);
    await settled();
    expect(focused()).toBe(document.body);
  });

  it("a place the page chose itself is kept", async () => {
    await draw("/runs/x", [title, <a key="a" href="#x">Runs</a>, <button key="b">Apply</button>]);
    pressed();
    await draw("/runs/x", [title, <a key="a" href="#x">Runs</a>]);
    // A moment later, as the review screen does: only when the focus is on nothing.
    await act(async () => new Promise((r) => setTimeout(r, 10)));
    if (focused() === document.body) container.querySelector<HTMLElement>("main a")!.focus();
    await settled();
    expect(focused()!.tagName).toBe("A");
  });
});

// Fix round 3, item 5: with the real dialog, in both orders a browser showed. The dialog closes, gives the
// focus back to its opener, and then the panel goes; or the panel goes with the dialog still open.
describe("Cancel in the dialog ends the job: the focus lands on the title", () => {
  const modal = { showModal: HTMLDialogElement.prototype.showModal, close: HTMLDialogElement.prototype.close };
  let gaveBack = 0;
  beforeEach(() => {
    gaveBack = 0;
    // As a browser does: it opens on the first control, and gives the focus back when it closes.
    let from: HTMLElement | null = null;
    HTMLDialogElement.prototype.showModal = function () {
      from = document.activeElement as HTMLElement;
      this.setAttribute("open", "");
      this.querySelector("button")!.focus();
    };
    HTMLDialogElement.prototype.close = function () {
      this.removeAttribute("open");
      gaveBack++;
      from?.focus();
    };
  });
  afterEach(() => void Object.assign(HTMLDialogElement.prototype, modal));
  const settled = () => act(async () => new Promise((r) => setTimeout(r, 80)));

  it.each([
    ["inspect", "closed first"],
    ["inspect", "still open"],
    ["apply", "closed first"],
    ["apply", "still open"],
  ] as const)("%s, with the dialog %s", async (job, order) => {
    let answer!: (problem: { what: string; next: string }) => void;
    cancelJob.mockReturnValue(new Promise((r) => (answer = r)));
    const title = <h1 key="t">Loan book</h1>;
    await draw("/runs/x", [title, <CancelJob key="c" runId="x" job={job} />]);
    pressed();
    await act(async () => container.querySelector("button")!.click());
    const confirm = [...container.querySelectorAll<HTMLElement>("dialog button")].at(-1)!;
    confirm.focus();
    await act(async () => confirm.click());
    // A browser takes the focus from a button that is turned off. jsdom does not.
    act(() => confirm.blur());
    await settled();
    expect([cancelJob.mock.lastCall, focused()]).toEqual([["x"], document.body]);
    if (order === "closed first") {
      await act(async () => answer({ what: "x", next: "y" }));
      expect([gaveBack, focused()!.tagName]).toEqual([1, "BUTTON"]);
    }
    await draw("/runs/x", [title, <p key="p">It was cancelled</p>]);
    await settled();
    expect(focused()!.tagName).toBe("H1");
  });
});

it("says when a job runs and when it is done; a stopped job is an alert already", () => {
  const running = (job: "inspect" | "apply") => ({ kind: "running", job, step: null, rows: null, startedAt: "" }) as RunPanel;
  expect([running("inspect"), { kind: "inspected" } as RunPanel, running("apply"), { kind: "applied" } as RunPanel].map(jobWords)).toEqual([
    "Inspect is running.",
    "Inspect is done.",
    "Apply is running.",
    "Apply is done.",
  ]);
  expect([null, { kind: "no_file" } as RunPanel, { kind: "job_unreadable" } as RunPanel].map(jobWords)).toEqual(["", "", ""]);
});
