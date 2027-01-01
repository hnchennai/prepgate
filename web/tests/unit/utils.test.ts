import { describe, expect, it } from "vitest";
import { cn } from "@/lib/utils";

describe("cn keeps the design's text sizes apart from text colours", () => {
  it.each(["caption", "body", "mono", "lead", "section", "title"])("text-%s is a size, not a colour", (size) => {
    expect(cn("text-white", `text-${size}`)).toBe(`text-white text-${size}`);
    expect(cn(`text-${size}`, "text-ink-muted")).toBe(`text-${size} text-ink-muted`);
  });

  it("keeps text-ink beside text-body, as the secondary button has", () => {
    expect(cn("text-body text-ink", "h-8 px-3 text-caption")).toBe("text-ink h-8 px-3 text-caption");
  });

  it("still lets a later size replace an earlier one", () => {
    expect(cn("text-body", "text-caption")).toBe("text-caption");
  });

  it("still lets a later colour replace an earlier one", () => {
    expect(cn("text-ink", "text-fail")).toBe("text-fail");
  });
});
