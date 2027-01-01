import { existsSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { read, REPO } from "../helpers/source";

// Slice 6, part G: a stranger follows the README from a fresh clone. What it says is held to the
// files that make it true. The Python suite reads the same files for the banned words.

const text = (file: string) => read(path.join(REPO, file));
const README = text("README.md");
const pkg = JSON.parse(text("web/package.json")) as { packageManager: string; engines: { node: string } };

describe("README.md", () => {
  it("says what PrepGate is in three lines, right under its name", () => {
    const [title, , first, second, third, blank] = README.split("\n");
    expect(title).toBe("# PrepGate");
    for (const line of [first, second, third]) expect(line).toMatch(/^[A-Z].{20,}\.$/);
    expect(blank).toBe("");
  });

  it("gives the one command alone in a block, how to stop it, and where the walk is", () => {
    const blocks = [...README.matchAll(/```\n([\s\S]*?)```/g)].map((m) => m[1]!.trim());
    expect(blocks[1]).toBe("./prepgate");
    expect(README).toContain("Ctrl-C");
    expect(README).toContain("(docs/try-it.md)");
    expect(README).toContain("http://127.0.0.1:3000");
  });

  it("asks for the versions the start command asks for, and for the system library by its names", () => {
    expect(README).toContain(`Node.js ${/\d+\.\d+/.exec(pkg.engines.node)![0]} or later`);
    expect(README).toContain(`pnpm ${/@(.+)$/.exec(pkg.packageManager)![1]}`);
    const uv = /\buv (\d+\.\d+\.\d+)\b/.exec(README)![1]!;
    expect(text("engine/Dockerfile")).toContain(`uv:${uv}`);
    const packages = /libpango[\w. -]+?subset0/.exec(text("engine/Dockerfile"))![0];
    expect(README).toContain(`sudo apt install ${packages}`);
    expect(text("tools/prepare.mjs")).toContain(packages);
    expect(README).toContain("brew install pango");
  });

  it("says the data is synthetic, that the RBI guidance is a draft, and what PrepGate is not", () => {
    expect(README).toContain("Synthetic data only.");
    expect(README).toMatch(/RBI[^.]*July 2026[^.]*\. [^.]*draft/);
    expect(README).toContain("not a certification");
  });
});

it("every file the three READMEs and the walk link to is there", () => {
  for (const file of ["README.md", "web/README.md", "engine/README.md", "docs/try-it.md"]) {
    for (const [, link] of text(file).matchAll(/\]\((?!https?:)([^)#]+)/g)) expect(existsSync(path.join(REPO, path.dirname(file), link!)), `${file}: ${link}`).toBe(true);
  }
});

it.each(["web/README.md", "engine/README.md"])("%s points to the one command first, and keeps the way with two terminals", (file) => {
  const words = text(file);
  const command = words.indexOf("./prepgate");
  expect(command).toBeGreaterThan(-1);
  expect(command).toBeLessThan(words.indexOf("uv run prepgate-engine serve"));
  for (const part of ["uv run prepgate-engine serve", "pnpm start"]) expect(words).toContain(part);
});

it.each(["README.md", "docs/try-it.md"])("%s has no em dash", (file) => expect(text(file)).not.toContain("\u2014"));
