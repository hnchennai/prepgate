// @vitest-environment jsdom
import { act } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PendingButton } from "@/components/pending-button";
import { checkElement } from "../helpers/axe";
import { render, type Rendered } from "../helpers/render";

function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

let view: Rendered | undefined;
// D77: whatever state a test ends in, axe-core finds nothing wrong with it.
afterEach(async () => {
  const found = view ? await checkElement(view.container) : [];
  view?.unmount();
  view = undefined;
  expect(found).toEqual([]);
});

const button = () => view!.container.querySelector("button")!;
const visibleLabel = () => button().querySelector("[data-slot='label-visible']")!.textContent;

describe("PendingButton", () => {
  it("shows its verb and is enabled at rest", async () => {
    view = await render(<PendingButton action={async () => {}} label="Check again" pendingLabel="Checking…" />);
    expect(button().disabled).toBe(false);
    expect(button().getAttribute("aria-busy")).toBe("false");
    expect(visibleLabel()).toBe("Check again");
    expect(button().type).toBe("button");
  });

  it("makes exactly one call on a double click", async () => {
    const gate = deferred();
    const action = vi.fn(() => gate.promise);
    view = await render(<PendingButton action={action} label="Check again" pendingLabel="Checking…" />);

    await act(async () => {
      button().click();
      button().click();
    });
    expect(action).toHaveBeenCalledTimes(1);

    // A third click while still pending is refused as well.
    await act(async () => {
      button().click();
    });
    expect(action).toHaveBeenCalledTimes(1);

    await act(async () => {
      gate.resolve();
      await gate.promise;
    });
    expect(button().disabled).toBe(false);

    await act(async () => {
      button().click();
    });
    expect(action).toHaveBeenCalledTimes(2);
  });

  it("is disabled, busy and shows its -ing verb while pending", async () => {
    const gate = deferred();
    view = await render(<PendingButton action={() => gate.promise} label="Check again" pendingLabel="Checking…" />);

    await act(async () => {
      button().click();
    });
    expect(button().disabled).toBe(true);
    expect(button().getAttribute("aria-busy")).toBe("true");
    expect(visibleLabel()).toBe("Checking…");

    await act(async () => {
      gate.resolve();
      await gate.promise;
    });
    expect(button().getAttribute("aria-busy")).toBe("false");
    expect(visibleLabel()).toBe("Check again");
  });

  it("keeps its width: both labels share one cell, the idle one hidden", async () => {
    const gate = deferred();
    view = await render(<PendingButton action={() => gate.promise} label="Check again" pendingLabel="Checking…" />);
    const sizer = button().querySelector("[data-slot='label-sizer']")!;
    expect(sizer.textContent).toContain("Check again");
    expect(sizer.textContent).toContain("Checking…");

    await act(async () => {
      button().click();
    });
    // The same two labels stay in the button, so its width cannot change.
    expect(button().querySelector("[data-slot='label-sizer']")!.textContent).toBe(sizer.textContent);
    await act(async () => {
      gate.resolve();
      await gate.promise;
    });
  });

  it("names the button by the visible label only", async () => {
    view = await render(<PendingButton action={async () => {}} label="Check again" pendingLabel="Checking…" />);
    const hidden = button().querySelector("[data-slot='label-hidden']")!;
    expect(hidden.getAttribute("aria-hidden")).toBe("true");
    expect(hidden.className).toContain("invisible");
  });

  it("can be the primary action", async () => {
    view = await render(
      <PendingButton action={async () => {}} label="Start profiling" pendingLabel="Profiling…" variant="primary" />,
    );
    expect(button().className).toContain("bg-accent");
  });

  // D77: a browser takes the focus from a button that is turned off, and leaves it on nothing.
  it("takes the focus back when the work ends and the browser left it on nothing", async () => {
    const work = deferred();
    view = await render(<PendingButton action={() => work.promise} label="Check again" pendingLabel="Checking…" />);
    button().focus();
    await act(async () => button().click());
    button().blur(); // What Chrome does to a disabled button.
    expect(document.activeElement).toBe(document.body);
    await act(async () => work.resolve());
    expect(document.activeElement).toBe(button());
  });

  it("never takes it from where the person, or the page, put it meanwhile; nor when it did not have it", async () => {
    const work = deferred();
    view = await render(
      <>
        <PendingButton action={() => work.promise} label="Check again" pendingLabel="Checking…" />
        <a href="#runs">Runs</a>
      </>,
    );
    button().focus();
    await act(async () => button().click());
    view.container.querySelector("a")!.focus();
    await act(async () => work.resolve());
    expect(document.activeElement!.tagName).toBe("A");
    (document.activeElement as HTMLElement).blur();
    await act(async () => button().click());
    expect(document.activeElement).toBe(document.body);
  });
});
