import { describe, expect, it } from "vitest";
import { formatDate, formatDateTimeIst, formatIndianNumber, formatIsoDate } from "@/lib/format";

describe("formatIndianNumber", () => {
  it.each([
    [0, "0"],
    [7, "7"],
    [999, "999"],
    [1000, "1,000"],
    [12418, "12,418"],
    [100000, "1,00,000"],
    [1234567, "12,34,567"],
    [10000000, "1,00,00,000"],
    [26810900000, "26,81,09,00,000"],
    [-100000, "-1,00,000"],
  ])("groups %d as %s", (value, expected) => {
    expect(formatIndianNumber(value)).toBe(expected);
  });

  it("keeps a fraction as given", () => {
    expect(formatIndianNumber(123456.75)).toBe("1,23,456.75");
  });

  it("refuses a value that is not a finite number", () => {
    expect(() => formatIndianNumber(Number.NaN)).toThrow();
    expect(() => formatIndianNumber(Number.POSITIVE_INFINITY)).toThrow();
  });
});

describe("dates and times in IST", () => {
  it("writes a UTC instant as its IST date", () => {
    expect(formatDate("2026-10-31T08:52:00Z")).toBe("31 Oct 2026");
  });

  it("moves to the next day when IST has crossed midnight", () => {
    // 20:00 UTC is 01:30 IST the next day.
    expect(formatDate("2026-11-26T20:00:00Z")).toBe("27 Nov 2026");
  });

  it("writes the time in IST with the zone named", () => {
    expect(formatDateTimeIst("2026-10-31T08:52:00Z")).toBe("31 Oct 2026, 14:22 IST");
  });

  it("pads hours and minutes and uses the 24 hour clock", () => {
    expect(formatDateTimeIst("2026-01-04T18:35:00Z")).toBe("5 Jan 2026, 00:05 IST");
  });

  it("reads an offset other than UTC", () => {
    expect(formatDateTimeIst("2026-10-31T14:22:00+05:30")).toBe("31 Oct 2026, 14:22 IST");
  });

  it("does not depend on the machine's time zone", () => {
    const before = process.env.TZ;
    process.env.TZ = "America/Los_Angeles";
    try {
      expect(formatDateTimeIst("2026-10-31T08:52:00Z")).toBe("31 Oct 2026, 14:22 IST");
    } finally {
      process.env.TZ = before;
    }
  });

  it("writes a calendar date without a zone shift", () => {
    expect(formatIsoDate("2026-10-31")).toBe("31 Oct 2026");
    expect(formatIsoDate("2026-02-01")).toBe("1 Feb 2026");
  });

  it("refuses text that is not a date", () => {
    expect(() => formatDateTimeIst("yesterday")).toThrow();
    expect(() => formatIsoDate("2026-13-01")).toThrow();
    expect(() => formatIsoDate("2026-02-30")).toThrow();
  });
});

describe("formatMonth and formatShare (2b)", () => {
  it("writes a month as Dec 2023", async () => {
    const { formatMonth } = await import("@/lib/format");
    expect(formatMonth("2023-12")).toBe("Dec 2023");
    expect(() => formatMonth("2023-13")).toThrow();
  });

  it("writes a share with one decimal, never 100% short of 1 and never 0% above 0", async () => {
    const { formatShare } = await import("@/lib/format");
    expect(formatShare(0.985007)).toBe("98.5%");
    expect(formatShare(0.9995)).toBe("99.9%");
    expect(formatShare(0.99999)).toBe("99.9%");
    expect(formatShare(1)).toBe("100%");
    expect(formatShare(0)).toBe("0%");
    expect(formatShare(0.00001)).toBe("0.1%");
    expect(formatShare(0.8)).toBe("80.0%");
  });
});
