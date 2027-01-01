/** Hosts the browser may load from: this laptop only. */
const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);

const ANY_URL = /\bhttps?:\/\/[^\s"'`<>)\\]+/gi;
// "//host/x" goes to another host too: the browser adds the scheme. As a whole string only, since
// two slashes alone also begin a comment.
const NO_SCHEME = /(?<=["'`])\/\/[a-z0-9[][^\s"'`<>)\\]*/gi;

export function isLocalUrl(url: string): boolean {
  try {
    return LOCAL_HOSTS.has(new URL(url, "http://127.0.0.1").hostname);
  } catch {
    return false;
  }
}

/** Every URL in the text, with http(s) or with none, whose host is not this laptop. */
export function externalUrls(text: string): string[] {
  return [...text.matchAll(ANY_URL), ...text.matchAll(NO_SCHEME)].map((m) => m[0]).filter((u) => !isLocalUrl(u));
}

// Places where a browser loads a URL: attributes, CSS url() and @import, and calls in scripts.
const LOAD_PATTERNS = [
  /\b(?:src|href|srcset|poster|action|data|formaction)\s*=\s*["']?\s*((?:https?:)?\/\/[^\s"'>]+)/gi,
  // CSS url(). Case sensitive, so a script's `new URL("https://x")` feature test is not read as a load.
  /(?<![\w$.])url\(\s*["']?((?:https?:)?\/\/[^\s"')]+)/g,
  /@import\s+(?:url\()?\s*["']?((?:https?:)?\/\/[^\s"')]+)/gi,
  /\b(?:src|href|srcSet|url)\s*:\s*["'`]((?:https?:)?\/\/[^"'`]+)/g,
  /\b(?:fetch|import|importScripts|sendBeacon|EventSource|WebSocket)\s*\(\s*["'`]((?:https?:)?\/\/[^"'`]+)/g,
  /\bnew\s+(?:EventSource|WebSocket|Worker)\s*\(\s*["'`]((?:(?:https?|wss?):)?\/\/[^"'`]+)/g,
];

/** URLs the browser would load, whose host is not this laptop. */
export function externalLoads(text: string): string[] {
  const found: string[] = [];
  for (const pattern of LOAD_PATTERNS) {
    for (const match of text.matchAll(pattern)) {
      const url = match[1]!;
      if (!isLocalUrl(url.replace(/^ws/, "http"))) found.push(url);
    }
  }
  return found;
}

const TAG = /<[a-z][^>]*>/gi;
const ATTRIBUTE = /\s(src|href|srcset|imagesrcset|poster|data|action|formaction)\s*=\s*(?:"([^"]*)"|'([^']*)')/gi;

/** Every address a page names for loading or opening: its attributes, and its Link header. */
export function loadsOf(html: string, linkHeader: string | null): string[] {
  const found: string[] = [];
  const markup = html.replace(/(<script[^>]*>)[\s\S]*?<\/script>/gi, "$1");
  for (const [tag] of markup.matchAll(TAG)) {
    for (const [, name, a, b] of tag.matchAll(ATTRIBUTE)) {
      const value = (a ?? b ?? "").replaceAll("&amp;", "&").trim();
      if (/srcset$/i.test(name!)) found.push(...value.split(",").map((part) => part.trim().split(/\s+/)[0]!));
      else found.push(value);
    }
  }
  for (const [, url] of (linkHeader ?? "").matchAll(/<([^>]*)>/g)) found.push(url!);
  return found.filter((url) => url !== "");
}

/** Those that are not on the page's own address: another host, another port, or another scheme. */
export function offOrigin(html: string, linkHeader: string | null, base: string): string[] {
  return loadsOf(html, linkHeader).filter((url) => {
    try {
      return new URL(url, base).origin !== new URL(base).origin;
    } catch {
      return true;
    }
  });
}
