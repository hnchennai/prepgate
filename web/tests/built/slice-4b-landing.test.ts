import { readFileSync } from "node:fs";
import { rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { JSDOM, VirtualConsole } from "jsdom";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { PathnameContext } from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { LandedRow } from "@/app/runs/[runId]/checks/landed-row";
import { writeBundle } from "../helpers/bundle";
import { startFakeEngine, type FakeEngine } from "../helpers/fake-engine";
import { makeHome, runRecord, writeRun } from "../helpers/fixtures";
import { startNextServer, type NextServer } from "../helpers/next-server";
import { WEB } from "../helpers/source";

// Slice 4b fix round 2 item 9: the landed row's wiring. The built app serves the readiness page
// and the checks page; their real HTML and real links go into a DOM, and LandedRow (the client
// component the checks page mounts) runs in it, on a hard load and on a client navigation from a
// readiness link. No browser binary is a dependency here, so the component runs from source.

const RUN = "8a9b0c1d2e3f405162738495a6b7c8d9";
const FIXTURES = path.join(WEB, "tests", "fixtures", "readiness", "defaults");

const job = {
  schema: 1,
  job: "apply",
  state: "done",
  error_code: null,
  started_at: "2026-12-24T09:00:00+00:00",
  finished_at: "2026-12-24T09:01:00+00:00",
  step: null,
  rows: 400,
  pid: null,
};

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/**
 * The checks page's HTML in a DOM at `url`, with the globals LandedRow and React read set to it.
 * The page's own inline scripts run, so Next's streamed segments move out of their hidden holders
 * as they do in a browser. No external script is fetched, and the page's own errors are dropped.
 */
function domAt(html: string, url: string): JSDOM {
  const dom = new JSDOM(html, { url, pretendToBeVisual: true, runScripts: "dangerously", virtualConsole: new VirtualConsole() });
  const g = globalThis as Record<string, unknown>;
  g.window = dom.window;
  g.document = dom.window.document;
  g.requestAnimationFrame = dom.window.requestAnimationFrame.bind(dom.window);
  g.cancelAnimationFrame = dom.window.cancelAnimationFrame.bind(dom.window);
  return dom;
}

async function mount(dom: JSDOM, pathname: string): Promise<{ root: Root; rerender: (p: string) => Promise<void> }> {
  const container = dom.window.document.createElement("div");
  dom.window.document.body.appendChild(container);
  const root = createRoot(container);
  const draw = (p: string) => root.render(createElement(PathnameContext.Provider, { value: p }, createElement(LandedRow)));
  await act(async () => draw(pathname));
  // Past the component's one-frame retry.
  await act(async () => new Promise((r) => setTimeout(r, 50)));
  return {
    root,
    rerender: async (p) => {
      await act(async () => draw(p));
      await act(async () => new Promise((r) => setTimeout(r, 50)));
    },
  };
}

describe("the checks page row a readiness link lands on (fix round 2 item 9)", () => {
  let engine: FakeEngine;
  let home: string;
  let server: NextServer;
  let links: string[];
  let checksHtml: string;
  let readinessHtml: string;

  beforeAll(async () => {
    home = await makeHome();
    engine = await startFakeEngine("0.1.0", 5_000, { home });
    const dir = await writeRun(home, RUN, runRecord(RUN, { dataset_name: "Scored synthetic book" }), { job });
    await writeBundle(dir);
    for (const file of ["columns.json", "findings.json", "scores.json"]) await writeFile(path.join(dir, "bundle", file), readFileSync(path.join(FIXTURES, file), "utf8"));
    for (const file of ["dataset.parquet", "masked.csv", "evidence_pack.pdf"]) await writeFile(path.join(dir, "bundle", file), "");
    server = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: engine.url });
    readinessHtml = (await server.get(`/runs/${RUN}/readiness`)).html;
    checksHtml = (await server.get(`/runs/${RUN}/checks`)).html;
    links = [...new Set([...readinessHtml.matchAll(new RegExp(`href="(/runs/${RUN}/checks#[^"]+)"`, "g"))].map((m) => m[1]!))];
  });

  afterAll(async () => {
    await server?.stop();
    await engine?.close();
    await rm(home, { recursive: true, force: true });
  });

  it("a hard load of every readiness link marks, opens and focuses its row, and shows the note", async () => {
    expect(links.length).toBeGreaterThan(3);
    for (const link of links) {
      const dom = domAt(checksHtml, `${server.url}${link}`);
      const id = decodeURIComponent(link.split("#")[1]!);
      const row = dom.window.document.getElementById(id) as HTMLDetailsElement | null;
      expect(row, link).not.toBeNull();
      // Before LandedRow runs, nothing marks or focuses the row.
      expect([row!.getAttribute("data-landed"), row!.open, dom.window.document.activeElement === row], link).toEqual([null, false, false]);
      const { root } = await mount(dom, `/runs/${RUN}/checks`);
      expect(row!.getAttribute("data-landed"), link).toBe("true");
      expect(row!.open, link).toBe(true);
      expect(dom.window.document.activeElement, link).toBe(row);
      expect(dom.window.document.querySelectorAll("[data-landed]").length, link).toBe(1);
      expect(row!.querySelector('[data-testid="landed-note"]'), link).not.toBeNull();
      act(() => root.unmount());
      dom.window.close();
    }
  });

  it("a client navigation from the readiness page lands on the row once the address changes", async () => {
    const link = links.find((l) => l.includes("#check-CMP-001"))!;
    const dom = domAt(checksHtml, `${server.url}/runs/${RUN}/readiness`);
    const view = await mount(dom, `/runs/${RUN}/readiness`);
    expect(dom.window.document.querySelectorAll("[data-landed]").length).toBe(0);
    dom.window.history.pushState({}, "", link);
    await view.rerender(`/runs/${RUN}/checks`);
    const row = dom.window.document.getElementById("check-CMP-001")!;
    expect(row.getAttribute("data-landed")).toBe("true");
    expect(dom.window.document.activeElement).toBe(row);
    act(() => view.root.unmount());
    dom.window.close();
  });
});
