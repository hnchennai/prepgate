import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { bannedWordsIn } from "../helpers/banned";
import { read, rel, REPO, sourceFiles, WEB } from "../helpers/source";
import { externalLoads, externalUrls } from "../helpers/urls";

const APP = path.join(WEB, "app");

/** Folders under app/ that hold a page, so are routes. */
function routeDirs(dir = APP): string[] {
  const out: string[] = [];
  const names = readdirSync(dir);
  if (names.some((n) => /^page\.(tsx|ts|jsx|js)$/.test(n))) out.push(dir);
  for (const name of names) {
    const full = path.join(dir, name);
    if (statSync(full).isDirectory() && name !== "fonts") out.push(...routeDirs(full));
  }
  return out;
}

describe("every route has a loading state (constitution 4, AC 8)", () => {
  it("finds the routes", () => {
    const routes = routeDirs().map((d) => path.relative(APP, d) || ".");
    expect(routes).toEqual(
      expect.arrayContaining([
        ".",
        "upload",
        path.join("runs", "[runId]"),
        path.join("runs", "[runId]", "profile"),
        path.join("runs", "[runId]", "checks"),
        path.join("runs", "[runId]", "review"),
      ]),
    );
  });

  it.each(routeDirs().map((d) => [path.relative(APP, d) || "."]))("app/%s has a loading.tsx", (route) => {
    expect(existsSync(path.join(APP, route, "loading.tsx"))).toBe(true);
  });

  it("control: a route folder without a loading state is found", () => {
    const tmp = mkdtempSync(path.join(os.tmpdir(), "prepgate-routes-"));
    try {
      mkdirSync(path.join(tmp, "runs", "[runId]"), { recursive: true });
      writeFileSync(path.join(tmp, "page.tsx"), "");
      writeFileSync(path.join(tmp, "loading.tsx"), "");
      writeFileSync(path.join(tmp, "runs", "[runId]", "page.tsx"), "");
      const missing = routeDirs(tmp).filter((d) => !existsSync(path.join(d, "loading.tsx")));
      expect(missing.map((d) => path.relative(tmp, d))).toEqual([path.join("runs", "[runId]")]);
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  });
});

describe("the browser loads nothing from outside this laptop (AC 2)", () => {
  it("scans a real set of files", () => {
    expect(sourceFiles().length).toBeGreaterThan(15);
  });

  it("no source file names a URL off this laptop", () => {
    const hits = sourceFiles().flatMap((f) => externalUrls(read(f)).map((u) => `${rel(f)}: ${u}`));
    expect(hits).toEqual([]);
  });

  it("no source file imports a Google font", () => {
    const hits = sourceFiles().filter((f) => read(f).includes("next/font/google")).map(rel);
    expect(hits).toEqual([]);
  });

  it("control: the scanners catch planted URLs", () => {
    expect(externalUrls("see https://fonts.googleapis.com/css2 and http://127.0.0.1:8787/health")).toEqual([
      "https://fonts.googleapis.com/css2",
    ]);
    expect(externalLoads('<link href="https://cdn.example.org/a.css"><img src=https://x.example/i.png>')).toHaveLength(2);
    expect(externalLoads('@font-face{src:url("https://fonts.gstatic.com/x.woff2")}')).toHaveLength(1);
    expect(externalLoads('fetch("https://analytics.example/collect")')).toHaveLength(1);
    // With no scheme the browser adds the page's own: another host all the same.
    for (const planted of ['fetch("//host/t")', "new WebSocket('//host/t')", '<img src="//host/a.png">', "a{background:url(//host/a.png)}", '@import "//host/a.css"', 'import("//host/a.js")', "navigator.sendBeacon(`//host/t`)"]) {
      expect(new Set(externalLoads(planted)).size, planted).toBe(1);
      if (!planted.includes("url(")) expect(externalUrls(planted), planted).toHaveLength(1);
    }
    expect(externalUrls('const u = "//host/t"; // a comment\n"//127.0.0.1:3000/x"')).toEqual(["//host/t"]);
    expect(externalLoads('<script src="/_next/static/a.js"></script><a href="http://localhost:3000/">')).toEqual([]);
  });
});

describe("dev and start bind 127.0.0.1:3000 only (AC 1)", () => {
  const pkg = JSON.parse(read(path.join(WEB, "package.json"))) as {
    scripts: Record<string, string>;
    dependencies: Record<string, string>;
    devDependencies: Record<string, string>;
  };

  it.each(["dev", "start"])("%s binds 127.0.0.1 on port 3000", (script) => {
    const command = pkg.scripts[script]!;
    expect(command).toMatch(/--hostname 127\.0\.0\.1(\s|$)/);
    expect(command).toMatch(/--port 3000(\s|$)/);
  });

  it.each(["dev", "build", "start"])("%s turns telemetry off", (script) => {
    expect(pkg.scripts[script]).toContain("NEXT_TELEMETRY_DISABLED=1");
  });

  it("pins every dependency to an exact version", () => {
    const loose = Object.entries({ ...pkg.dependencies, ...pkg.devDependencies }).filter(([, v]) => !/^\d+\.\d+\.\d+$/.test(v));
    expect(loose).toEqual([]);
  });

  it("commits a lockfile", () => {
    expect(existsSync(path.join(WEB, "pnpm-lock.yaml"))).toBe(true);
  });
});

describe("design tokens (DESIGN.md section 2, AC 2)", () => {
  const design = read(path.join(REPO, "DESIGN.md"));
  const section = design.slice(design.indexOf("## 2."), design.indexOf("## 3."));
  const tokens = [...section.matchAll(/^\| `([a-z-]+)` \| (#[0-9A-F]{6}) \|/gm)].map((m) => [m[1]!, m[2]!] as const);
  const css = read(path.join(APP, "globals.css"));

  it("reads all twelve tokens from DESIGN.md", () => {
    expect(tokens).toHaveLength(12);
  });

  it.each(tokens)("--color-%s is %s", (name, value) => {
    expect(css).toMatch(new RegExp(`--color-${name}:\\s*${value};`, "i"));
  });

  it("the evidence pack and the approved preview have the same values", () => {
    const pack = read(path.join(REPO, "engine", "src", "prepgate_engine", "pack", "pack.css"));
    const inPack = [...pack.matchAll(/--([a-z-]+): (#[0-9A-Fa-f]{6});/g)].map((m) => [m[1], m[2]!.toUpperCase()]);
    expect(inPack.length).toBeGreaterThan(8);
    expect(inPack.filter(([name, value]) => !tokens.some((token) => token[0] === name && token[1] === value))).toEqual([]);
    const preview = read(path.join(REPO, "docs", "design", "preview.html"));
    for (const [name, value] of tokens) expect(preview, name).toContain(`["${name}","${value}"`);
    for (const [, name, value] of preview.matchAll(/--(warn|rule|field-border):(#[0-9A-Fa-f]{6})/g)) expect(tokens).toContainEqual([name, value]);
  });

  it("puts tabular numerals where numbers line up, not on all text", () => {
    expect(read(path.join(APP, "page.tsx"))).toContain("tabular-nums");
    expect(css).not.toMatch(/font-variant-numeric/);
  });

  // One rule gives every control its ring. A control that takes it away must be one nobody tabs to.
  it("every control shows a ring when the keyboard is on it, and no control takes it away", () => {
    const rule = /\n  :focus-visible \{([^}]*)\}/.exec(read(path.join(APP, "globals.css")))?.[1] ?? "";
    expect(rule.trim().split(/;\s*/)).toEqual(["outline: 2px solid var(--color-accent)", "outline-offset: 2px", ""]);
    const without = sourceFiles().filter((file) => file.endsWith(".tsx")).flatMap((file) => read(file).split("\n")).filter((line) => /\boutline-(none|hidden|0|transparent)\b|outline:\s*(none|0)/.test(line));
    expect(without.length).toBe(2);
    expect(without.filter((line) => !line.includes("tabIndex={-1}"))).toEqual([]);
  });

  it("turns transitions off for reduced motion", () => {
    expect(css).toMatch(/prefers-reduced-motion:\s*reduce/);
  });
});

describe("server-only code stays on the server (AC 10)", () => {
  const files = sourceFiles().filter((f) => /\.(ts|tsx)$/.test(f));
  const clientFiles = files.filter((f) => /^\s*["']use client["']/.test(read(f)));

  it("finds the client components", () => {
    expect(clientFiles.length).toBeGreaterThan(0);
  });

  it("every module under lib/server imports server-only", () => {
    const serverFiles = files.filter((f) => rel(f).startsWith(path.join("lib", "server")));
    expect(serverFiles.length).toBeGreaterThan(0);
    const missing = serverFiles.filter((f) => !/^import "server-only";$/m.test(read(f))).map(rel);
    expect(missing).toEqual([]);
  });

  it("no client component imports server code, node built-ins or process.env", () => {
    const bad = clientFiles.filter((f) => {
      const text = read(f);
      return /from\s+["'](@\/lib\/server|node:|fs|path)/.test(text) || text.includes("process.env");
    });
    expect(bad.map(rel)).toEqual([]);
  });

  it("nothing is marked for the browser bundle with NEXT_PUBLIC_", () => {
    expect(sourceFiles().filter((f) => read(f).includes("NEXT_PUBLIC_")).map(rel)).toEqual([]);
  });

  it("only lib/server reads PREPGATE_ variables", () => {
    const readers = files.filter((f) => /process\.env\.PREPGATE_|PREPGATE_(HOME|ENGINE_URL)/.test(read(f))).map(rel);
    expect(readers.every((f) => f.startsWith(path.join("lib", "server")))).toBe(true);
  });
});

describe("plain words (constitution 1, AC 11)", () => {
  // D54 (constitution section 1, amended 11 Dec 2026): this scans PrepGate's own words, the web
  // app's source. A column or sheet name from an uploaded file is data, shown in mono as the file
  // has it, and is not held to this rule.
  it("no web source file uses a banned word", () => {
    expect(sourceFiles().filter((f) => bannedWordsIn(read(f)).length > 0).map(rel)).toEqual([]);
  });

  it("control: the scan finds each banned word in any case", () => {
    expect(bannedWordsIn("Fully " + "CERTI" + "FIED, non-" + "compl" + "iant, " + "Guaran" + "teed")).toHaveLength(3);
    expect(bannedWordsIn("Pre-flight check. Not a certification.")).toEqual([]);
  });

  it("no em dash in web source", () => {
    expect(sourceFiles().filter((f) => read(f).includes("\u2014")).map(rel)).toEqual([]);
  });
});

describe("the shell's breakpoints (AC 3, DESIGN.md section 9)", () => {
  const layout = read(path.join(APP, "layout.tsx"));
  const nav = read(path.join(WEB, "components", "shell", "nav.tsx"));

  it("puts a 240 px nav beside the content from 1024 px", () => {
    expect(layout).toContain("lg:grid-cols-[240px_minmax(0,1fr)]");
  });

  it("stacks the nav above the content below 1024 px, as a top bar", () => {
    expect(layout).toMatch(/\bgrid-cols-\[minmax\(0,1fr\)\]/);
    expect(layout).toContain("grid-rows-[auto_minmax(0,1fr)]");
    expect(nav).toMatch(/className="flex flex-wrap items-center[^"]*border-b[^"]*lg:block[^"]*lg:border-r/);
  });

  it("shows the desktop-task note at 700 px and below, and hides it above", () => {
    const note = /<p className="([^"]*)" data-testid="desktop-note">/.exec(layout)?.[1] ?? "";
    expect(note.split(" ")).toEqual(expect.arrayContaining(["hidden", "max-[701px]:block"]));
  });
});

/** Opening tags of <button> or <Button> in a file, with their attributes, braces and arrows allowed. */
function buttonTags(text: string): string[] {
  const tags: string[] = [];
  for (const match of text.matchAll(/<(button|Button)\b/g)) {
    let depth = 0;
    let i = match.index! + match[0].length;
    for (; i < text.length; i++) {
      const c = text[i];
      if (c === "{") depth++;
      else if (c === "}") depth--;
      else if (c === ">" && depth === 0) break;
    }
    tags.push(text.slice(match.index!, i + 1));
  }
  return tags;
}

const actsDirectly = (tag: string) => /\b(onClick|formAction)\s*=/.test(tag);

describe("every action uses the shared pending button (AC 7, constitution 4)", () => {
  const PENDING_BUTTON = path.join(WEB, "components", "pending-button.tsx");

  // One exception: the button that opens a confirm dialog. It calls nothing; the dialog's own
  // confirm button is a PendingButton.
  const CONFIRM_DIALOG = path.join(WEB, "components", "confirm-dialog.tsx");
  const opensDialog = (file: string, tag: string) => file === CONFIRM_DIALOG && /aria-haspopup="dialog"/.test(tag);
  // And one more (slice 2b-2 fix round 1, S4): the upload form's "Choose a file" button. It only
  // opens the browser's file picker, which calls nothing; the upload itself is a PendingButton.
  const UPLOAD_FORM = path.join(WEB, "app", "upload", "upload-form.tsx");
  const opensFilePicker = (file: string, tag: string) => file === UPLOAD_FORM && /onClick=\{\(\) => fileInput\.current\?\.click\(\)\}/.test(tag);

  it("no button outside PendingButton has its own onClick or formAction", () => {
    const hits = sourceFiles()
      .filter((f) => f.endsWith(".tsx") && f !== PENDING_BUTTON)
      .flatMap((f) =>
        buttonTags(read(f))
          .filter((tag) => actsDirectly(tag) && !opensDialog(f, tag) && !opensFilePicker(f, tag))
          .map((tag) => `${rel(f)}: ${tag.slice(0, 60)}`),
      );
    expect(hits).toEqual([]);
  });

  it("control: the dialog exception holds only for the dialog opener in confirm-dialog.tsx", () => {
    const opener = '<Button aria-haspopup="dialog" onClick={() => ref.current?.showModal()}>';
    expect(opensDialog(CONFIRM_DIALOG, opener)).toBe(true);
    expect(opensDialog(path.join(WEB, "app", "page.tsx"), opener)).toBe(false);
    expect(opensDialog(CONFIRM_DIALOG, "<Button onClick={() => cancel()}>")).toBe(false);
  });

  it("control: the file picker exception holds only for that button in upload-form.tsx", () => {
    const chooser = '<Button {...props} type="button" onClick={() => fileInput.current?.click()}>';
    expect(opensFilePicker(UPLOAD_FORM, chooser)).toBe(true);
    expect(opensFilePicker(CONFIRM_DIALOG, chooser)).toBe(false);
    expect(opensFilePicker(UPLOAD_FORM, '<Button onClick={() => uploadAndInspect(data)}>')).toBe(false);
  });

  it("control: the guard finds a planted button with an action", () => {
    const planted = `<div>
      <Button
        variant="primary"
        onClick={() => { if (a > b) run(); }}
      >Go</Button>
      <button type="submit" formAction={save}>Save</button>
      <Button asChild><a href="/">Runs</a></Button>
    </div>`;
    expect(buttonTags(planted)).toHaveLength(3);
    expect(buttonTags(planted).filter(actsDirectly)).toHaveLength(2);
  });

  it("control: the guard sees the real button inside PendingButton", () => {
    expect(buttonTags(read(PENDING_BUTTON)).filter(actsDirectly)).toHaveLength(1);
  });
});

/** Opening tags of <form> in a file, with their attributes. */
function formTags(text: string): string[] {
  const tags: string[] = [];
  for (const match of text.matchAll(/<form\b/g)) {
    let depth = 0;
    let i = match.index! + match[0].length;
    for (; i < text.length; i++) {
      const c = text[i];
      if (c === "{") depth++;
      else if (c === "}") depth--;
      else if (c === ">" && depth === 0) break;
    }
    tags.push(text.slice(match.index!, i + 1));
  }
  return tags;
}

// Carried into 2b: a <form action={...}> with a plain submit button posts without the pending
// button, so a double click posts twice. Every form submits through PendingButton instead.
const postsItself = (tag: string) => /\baction\s*=/.test(tag);
const SUBMIT = /\btype\s*=\s*["'{`]*submit/;

describe("no form posts around the pending button (carried into 2b)", () => {
  const tsx = () => sourceFiles().filter((f) => f.endsWith(".tsx"));

  it("no <form> has an action of its own", () => {
    const hits = tsx().flatMap((f) => formTags(read(f)).filter(postsItself).map((tag) => `${rel(f)}: ${tag.slice(0, 60)}`));
    expect(hits).toEqual([]);
  });

  it("no button is a submit button", () => {
    const hits = tsx().flatMap((f) =>
      buttonTags(read(f))
        .filter((tag) => SUBMIT.test(tag))
        .map((tag) => `${rel(f)}: ${tag.slice(0, 60)}`),
    );
    expect(hits).toEqual([]);
  });

  it("finds the forms of the app", () => {
    expect(tsx().filter((f) => formTags(read(f)).length > 0).map(rel)).toEqual(
      expect.arrayContaining([path.join("app", "upload", "upload-form.tsx")]),
    );
  });

  it("control: the guard finds a planted form that posts with a plain submit button", () => {
    const planted = `<form
        className="grid"
        action={async (data) => { await save(data); }}
      >
        <button type="submit">Save</button>
      </form>
      <form method="dialog"><Button>Keep running</Button></form>`;
    expect(formTags(planted)).toHaveLength(2);
    expect(formTags(planted).filter(postsItself)).toHaveLength(1);
    expect(buttonTags(planted).filter((tag) => SUBMIT.test(tag))).toHaveLength(1);
  });
});
