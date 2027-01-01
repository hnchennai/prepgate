import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

// next/font/local is a Next.js compiler transform; under Vitest the font classes are stand-ins.
vi.mock("@/app/fonts", () => ({ inter: { variable: "font-inter" }, plexMono: { variable: "font-plex-mono" } }));

const { default: GlobalError } = await import("@/app/global-error");

const markup = (error: unknown) => renderToStaticMarkup(<GlobalError error={error} retry={() => {}} reset={() => {}} />);

// Fix round 2, item 3: the boundary for errors in the root layout itself.
describe("app/global-error.tsx", () => {
  it("draws its own document, since it replaces the root layout", () => {
    const html = markup(new Error("boom"));
    expect(html).toMatch(/^<html lang="en-IN"[^>]*>(<head>.*<\/head>)?<body/);
    expect(html).toContain("font-inter");
  });

  it("says what failed, what was not changed and what to do next", () => {
    const html = markup(new Error("boom"));
    expect(html).toContain("This page could not be shown.");
    expect(html).toContain("Nothing was changed.");
    expect(html).toContain("Try again. If it fails again, restart the web app.");
  });

  it("offers Try again through the shared pending button", () => {
    const html = markup(new Error("boom"));
    expect(html).toMatch(/<button[^>]*aria-busy="false"[^>]*>[\s\S]*Try again/);
  });

  it("never shows the error's message or digest", () => {
    const error = Object.assign(new Error("ENOENT /Users/someone/.local/prepgate/runs/x PAN ABCDE1234F"), { digest: "123456" });
    const html = markup(error);
    expect(html).not.toContain("ENOENT");
    expect(html).not.toContain("ABCDE1234F");
    expect(html).not.toContain("123456");
    expect(html).not.toContain("boom");
  });
});
