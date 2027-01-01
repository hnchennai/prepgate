import "server-only";

// The Content-Security-Policy of every response that proxy.ts answers or passes on: each page, file and
// download (slice 6, fix round 1, item 11). With it the browser refuses to load from another host, to
// send to one by fetch or a form, and to be framed by one. It does not stop a page that sends the
// browser itself to another address, nor WebRTC: no code here does either. Two answers of Next.js come
// before the proxy and carry no policy: the 308 for an address with a slash too many, and the 500 for
// TRACE. Neither holds a page. A script or a style inside the page runs only with this response's nonce,
// which Next.js puts on its own (its guide content-security-policy.md). Every page is rendered per
// request, as the nonce asks.

export const NONCE_HEADER = "x-nonce";

export const newNonce = () => Buffer.from(crypto.randomUUID()).toString("base64");

/** `next dev` needs eval for React's error stacks, and styles it adds by itself. The built app has neither. */
export function contentPolicy(nonce: string, dev = process.env.NODE_ENV === "development"): string {
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}'${dev ? " 'unsafe-eval'" : ""}`,
    `style-src 'self' ${dev ? "'unsafe-inline'" : `'nonce-${nonce}'`}`,
    "img-src 'self'",
    "font-src 'self'",
    "connect-src 'self'",
    "media-src 'none'",
    "object-src 'none'",
    "frame-src 'none'",
    "worker-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
}
