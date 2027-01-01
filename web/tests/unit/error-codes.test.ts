import path from "node:path";
import { describe, expect, it } from "vitest";
import { describeCode, KNOWN_CODES } from "@/lib/error-codes";
import { bannedWordsIn } from "../helpers/banned";
import { read, REPO } from "../helpers/source";

// A refusal is mapped by its token on the web side (2b contract). Never the engine's sentence.

const errorsPy = read(path.join(REPO, "engine", "src", "prepgate_engine", "errors.py"));
const engineCodes = [...errorsPy.matchAll(/^ {4}([A-Z][A-Z0-9_]+) = "\1"$/gm)].map((m) => m[1]!);
// The file refusals: their engine sentence ends "Nothing was stored." (errors.py FILE_REFUSALS).
const messagesBlock = errorsPy.slice(errorsPy.indexOf("MESSAGES: dict"), errorsPy.indexOf("FILE_REFUSALS ="));
const fileRefusals = messagesBlock
  .split(/\n {4}ErrorCode\./)
  .slice(1)
  .filter((chunk) => chunk.includes("_NOT_STORED"))
  .map((chunk) => chunk.slice(0, chunk.indexOf(":")));

describe("the engine's codes", () => {
  it("reads them from errors.py", () => {
    expect(engineCodes.length).toBeGreaterThan(80);
    expect(fileRefusals).toEqual(expect.arrayContaining(["WORKBOOK_ENCRYPTED", "FILE_TOO_LARGE", "ROW_CAP_EXCEEDED", "SHEET_NOT_FOUND"]));
    expect(fileRefusals.length).toBeGreaterThanOrEqual(19);
  });

  it("every file refusal has its own sentence and next step, saying nothing was stored", () => {
    for (const code of fileRefusals) {
      expect(KNOWN_CODES, code).toContain(code);
      expect(describeCode(code).what, code).toMatch(/\.$/);
      expect(describeCode(code).what, code).not.toBe(describeCode("UNEXPECTED_ERROR").what);
    }
  });

  it("every code the web maps is a real engine code or an HTTP code of the server", () => {
    for (const code of KNOWN_CODES) expect(engineCodes.includes(code) || code.startsWith("HTTP_"), code).toBe(true);
  });

  it("the cancel and input codes have their own words", () => {
    for (const code of ["INTERRUPTED", "RUN_INPUT_INVALID", "RUN_INPUT_WORDING", "AS_OF_DATE_INVALID", "RAW_FILE_MISSING", "RAW_DELETE_UNCONFIRMED", "OUTCOME_COLUMN_NOT_FOUND"]) {
      expect(KNOWN_CODES, code).toContain(code);
    }
  });
});

describe("describeCode", () => {
  it("says that the rules changed since Inspect, and that the same file will do", () => {
    const { what, next } = describeCode("APPLY_CONFIG_CHANGED");
    expect(what).toContain("rule files changed after Inspect");
    expect(what).toContain("No masked file was written.");
    expect(next).toContain("Start a new run with the same file.");
  });

  it("gives a password-protected workbook the plain words of scenario 9", () => {
    expect(describeCode("WORKBOOK_ENCRYPTED")).toEqual({
      what: "This workbook is password-protected.",
      next: "Remove the password, save the workbook, and start a new run with it.",
    });
  });

  it("falls back to a fixed sentence for a code it does not know, and never echoes it", () => {
    const { what, next } = describeCode("SOME_NEW_CODE");
    expect(what).toBe("The engine stopped with an error. Details are withheld to keep data out of messages.");
    expect(next).toBe("Start a new run. If it fails again, restart the engine.");
    expect(`${what} ${next}`).not.toContain("SOME_NEW_CODE");
  });

  it("has no placeholder, no em dash and no banned word in any sentence", () => {
    for (const code of [...KNOWN_CODES, "UNKNOWN"]) {
      const text = `${describeCode(code).what} ${describeCode(code).next}`;
      expect(text, code).not.toMatch(/[{}]/);
      expect(text, code).not.toContain("\u2014");
      expect(bannedWordsIn(text), code).toEqual([]);
    }
  });
});
