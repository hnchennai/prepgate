import path from "node:path";
import { describe, expect, it } from "vitest";
import { parseCatalogue, readCatalogue } from "@/lib/server/catalogue";
import { read, REPO, WEB } from "../helpers/source";

// The checks page says what each check counts, from config/checks/checks.yaml (AC 5).

const yaml = read(path.join(REPO, "config", "checks", "checks.yaml"));
const ids = [...yaml.matchAll(/^ {2}- id: (\S+)$/gm)].map((m) => m[1]!);

describe("the check catalogue", () => {
  it("has 42 checks, each with a one-line measures", async () => {
    expect(ids).toHaveLength(42);
    const catalogue = await readCatalogue(WEB);
    expect([...catalogue.keys()]).toEqual(ids);
    for (const id of ids) expect(catalogue.get(id)?.measures, id).toMatch(/\.$/);
  });

  it("skips a quoted or block scalar instead of showing it half-read", () => {
    const text = ["checks:", "  - id: ABC-001", "    measures: >", "      Folded text.", "  - id: ABC-002", "    measures: Plain text."].join("\n");
    expect([...parseCatalogue(text)]).toEqual([
      ["ABC-001", {}],
      ["ABC-002", { measures: "Plain text." }],
    ]);
  });

  it("reads nothing when the file is not there", async () => {
    expect((await readCatalogue("/nonexistent/web")).size).toBe(0);
  });
});
