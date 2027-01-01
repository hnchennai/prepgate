// @vitest-environment jsdom
import { act } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EngineStatusView } from "@/components/shell/engine-status-view";
import type { EngineStatus } from "@/lib/engine-status";
import { checkElement } from "../helpers/axe";
import { render, type Rendered } from "../helpers/render";

let view: Rendered | undefined;
// D77: whatever state a test ends in, axe-core finds nothing wrong with it.
afterEach(async () => {
  const found = view ? await checkElement(view.container) : [];
  view?.unmount();
  view = undefined;
  expect(found).toEqual([]);
});

const text = () => view!.container.textContent ?? "";

describe("EngineStatusView", () => {
  it("says the engine is running and names its version", async () => {
    view = await render(<EngineStatusView initial={{ running: true, version: "0.1.0" }} check={async () => ({ running: true, version: "0.1.0" })} />);
    expect(text()).toContain("Engine running, version 0.1.0");
    expect(text()).not.toContain("not running");
  });

  it("says the engine is not running and gives the start command", async () => {
    view = await render(<EngineStatusView initial={{ running: false }} check={async () => ({ running: false })} />);
    expect(text()).toContain("Engine not running");
    expect(view.container.querySelector("code")?.textContent).toBe("./prepgate");
  });

  it("checks again through the shared pending button and shows the new state", async () => {
    let resolve!: (s: EngineStatus) => void;
    const check = vi.fn(() => new Promise<EngineStatus>((r) => (resolve = r)));
    view = await render(<EngineStatusView initial={{ running: false }} check={check} />);
    const button = view.container.querySelector("button")!;
    expect(button.textContent).toContain("Check again");

    await act(async () => {
      button.click();
      button.click();
    });
    expect(check).toHaveBeenCalledTimes(1);
    expect(button.getAttribute("aria-busy")).toBe("true");
    // Still pending: the old state stays until the new one is on screen.
    expect(text()).toContain("Engine not running");

    await act(async () => {
      resolve({ running: true, version: "0.1.0" });
    });
    expect(text()).toContain("Engine running, version 0.1.0");
  });

  it("carries its state in words and an icon, not colour alone", async () => {
    view = await render(<EngineStatusView initial={{ running: false }} check={async () => ({ running: false })} />);
    expect(view.container.querySelector("svg")).not.toBeNull();
  });

  it("says the check failed when the action itself fails, and keeps the last state", async () => {
    const check = vi.fn(() => Promise.reject(new Error("fetch failed at /Users/someone/secret")));
    view = await render(<EngineStatusView initial={{ running: true, version: "0.1.0" }} check={check} />);
    const button = view.container.querySelector("button")!;
    await act(async () => {
      button.click();
    });
    expect(text()).toContain("Could not reach the web app. Nothing changed. Reload the page.");
    expect(text()).not.toContain("secret");
    expect(text()).toContain("Engine running, version 0.1.0");
    expect(button.disabled).toBe(false);
    expect(view.container.querySelector("[role='alert']")).not.toBeNull();
  });

  it("clears the failure note after a check that works", async () => {
    const check = vi.fn().mockRejectedValueOnce(new Error("x")).mockResolvedValueOnce({ running: false });
    view = await render(<EngineStatusView initial={{ running: true, version: "0.1.0" }} check={check} />);
    const button = view.container.querySelector("button")!;
    await act(async () => {
      button.click();
    });
    await act(async () => {
      button.click();
    });
    expect(text()).not.toContain("Could not reach the web app.");
    expect(text()).toContain("Engine not running.");
  });
});
