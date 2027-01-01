import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import axe from "axe-core";
import { beforeAll, describe, expect, it } from "vitest";
import { assertBuilt } from "../helpers/next-server";
import { serverMarkersIn } from "../helpers/markers";
import { WEB } from "../helpers/source";
import { externalLoads, externalUrls } from "../helpers/urls";

const STATIC = path.join(WEB, ".next", "static");

function files(dir: string, pattern: RegExp): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = path.join(dir, name);
    return statSync(full).isDirectory() ? files(full, pattern) : pattern.test(name) ? [full] : [];
  });
}

let clientFiles: string[];

beforeAll(() => {
  assertBuilt();
  clientFiles = files(STATIC, /\.(js|css|html|json|txt)$/);
});

describe("the built client bundle", () => {
  it("has files to scan", () => {
    expect(clientFiles.filter((f) => f.endsWith(".js")).length).toBeGreaterThan(3);
    expect(clientFiles.filter((f) => f.endsWith(".css")).length).toBeGreaterThan(0);
  });

  it("loads nothing from a host off this laptop (AC 2)", () => {
    const hits = clientFiles.flatMap((f) => externalLoads(readFileSync(f, "utf8")).map((u) => `${path.relative(WEB, f)}: ${u}`));
    expect(hits).toEqual([]);
  });

  it("its stylesheets name no URL off this laptop at all", () => {
    const hits = clientFiles
      .filter((f) => f.endsWith(".css"))
      .flatMap((f) => externalUrls(readFileSync(f, "utf8")).map((u) => `${path.relative(WEB, f)}: ${u}`));
    expect(hits).toEqual([]);
  });

  it("serves its fonts from this app", () => {
    const fonts = files(path.join(STATIC, "media"), /\.(ttf|woff2?)$/).map((f) => path.basename(f));
    expect(fonts.some((f) => f.startsWith("Inter_Regular"))).toBe(true);
    expect(fonts.some((f) => f.startsWith("Inter_Medium"))).toBe(true);
    expect(fonts.some((f) => f.startsWith("Inter_SemiBold"))).toBe(true);
    expect(fonts.some((f) => f.startsWith("IBMPlexMono_Regular"))).toBe(true);
  });

  it("holds no engine address, run store path or file path (AC 10)", () => {
    const hits = clientFiles.flatMap((f) => serverMarkersIn(readFileSync(f, "utf8")).map((m) => `${path.relative(WEB, f)}: ${m}`));
    expect(hits).toEqual([]);
  });

  it("shows the desktop-task note at 700 px and below (AC 3)", () => {
    const css = clientFiles.filter((f) => f.endsWith(".css")).map((f) => readFileSync(f, "utf8")).join("\n");
    const rule = /@media ([^{]+)\{\.max-\\\[701px\\\]\\:block\{display:block\}/.exec(css);
    expect(rule?.[1]).toMatch(/^(not all and \(min-width:701px\)|\(width<701px\)|\(max-width:700\.98px\))$/);
  });

  it("holds no part of axe-core, a test tool that never ships (D77)", () => {
    const { version, helpUrlBase } = { version: axe.version, helpUrlBase: "dequeuniversity.com" };
    // Both are in the package itself, so finding neither in the bundle means something.
    expect(axe.source).toContain(helpUrlBase);
    expect(axe.source).toContain(`axe.version = '${version}'`);
    const shipped = [...clientFiles, ...files(path.join(WEB, ".next", "server"), /\.js$/)];
    expect(shipped.filter((f) => /dequeuniversity|axe-core|axe\.version/.test(readFileSync(f, "utf8")))).toEqual([]);
  });

  it("control: the marker scan catches a planted engine address", () => {
    expect(serverMarkersIn('fetch("http://127.0.0.1:8787/health")')).toEqual(["127.0.0.1:8787", ":8787"]);
  });
});
