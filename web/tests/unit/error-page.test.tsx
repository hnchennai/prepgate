// @vitest-environment jsdom
import { act } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import ErrorPage from "@/app/error";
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

describe("app/error.tsx (DESIGN.md section 7)", () => {
  it("says what failed, what was not changed and what to do next", async () => {
    view = await render(<ErrorPage error={new Error("boom")} retry={() => {}} reset={() => {}} />);
    expect(text()).toContain("This page could not be shown.");
    expect(text()).toContain("Nothing was changed.");
    expect(text()).toContain("Try again. If it fails again, restart the web app.");
  });

  it("never shows the error's message or digest", async () => {
    const error = Object.assign(new Error("ENOENT /Users/someone/.local/prepgate/runs/x PAN ABCDE1234F"), { digest: "123456" });
    view = await render(<ErrorPage error={error} retry={() => {}} reset={() => {}} />);
    expect(text()).not.toContain("ENOENT");
    expect(text()).not.toContain("ABCDE1234F");
    expect(text()).not.toContain("123456");
  });

  it("offers Try again through the shared pending button", async () => {
    const retry = vi.fn();
    view = await render(<ErrorPage error={new Error("boom")} retry={retry} reset={() => {}} />);
    const button = view.container.querySelector("button")!;
    expect(button.getAttribute("aria-busy")).toBe("false");
    await act(async () => {
      button.click();
      button.click();
    });
    expect(retry).toHaveBeenCalledTimes(1);
  });
});
