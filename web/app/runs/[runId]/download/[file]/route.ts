import { DOWNLOAD_REFUSALS, isDownloadWord, type DownloadRefusal } from "@/lib/downloads";
import { isRunId, shortRunId } from "@/lib/run-id";
import { NONCE_HEADER } from "@/lib/server/content-policy";
import { openDownload } from "@/lib/server/downloads";
import { resolveHome } from "@/lib/server/run-store";

// The evidence pack and the masked file of a finished Apply (slice 5b, D72). The address names one
// of two fixed words. proxy.ts has already checked the Host and sets the frame headers and
// the Content-Security-Policy, whose nonce the refusal page's own style needs.
// There is no Content-Length: Next.js (16.5.1, server/send-response.js) removes it from every route
// handler. The body goes in chunks, and one that ends early is a broken transfer to the browser.

const COMMON = { "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store" };
const STATUS: Record<DownloadRefusal, number> = { missing: 404, not_matching: 500, other_site: 403 };

/**
 * A refusal as a small page of its own: a download is a plain link, so the browser shows it. Fixed
 * words, and the run's own address when the id is one. The colours, fonts and sizes are DESIGN.md's.
 */
function refusal(why: DownloadRefusal, runId: string, nonce: string): Response {
  const words = DOWNLOAD_REFUSALS[why];
  const [href, back] = isRunId(runId) ? [`/runs/${runId}`, "Back to the run"] : ["/", "Back to runs"];
  const html = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>File not sent. PrepGate</title>
<style nonce="${nonce}">body{margin:0;padding:48px 24px;background:#FAFAF7;color:#14213D;font:14px/1.5 Inter,system-ui,sans-serif}main{max-width:640px;margin:0 auto}h1{font-size:28px;line-height:1.2;font-weight:600}a{color:#0F5C6E}</style>
</head>
<body>
<main>
<h1>${words.title}</h1>
<p>${words.what}</p>
<p>${words.next}</p>
<p><a href="${href}">${back}</a></p>
</main>
</body>
</html>
`;
  return new Response(html, { status: STATUS[why], headers: { ...COMMON, "Content-Type": "text/html; charset=utf-8" } });
}

export async function GET(request: Request, { params }: { params: Promise<{ runId: string; file: string }> }): Promise<Response> {
  const { runId, file } = await params;
  const nonce = request.headers.get(NONCE_HEADER) ?? "";
  // As the engine does: a request another site started is refused. A browser says so itself.
  const site = request.headers.get("sec-fetch-site");
  if (site !== null && site !== "same-origin" && site !== "none") return refusal("other_site", runId, nonce);
  if (!isRunId(runId) || !isDownloadWord(file)) return refusal("missing", runId, nonce);
  const opened = await openDownload(resolveHome(), runId, file);
  if (opened.kind !== "ok") return refusal(opened.kind, runId, nonce);
  const headers = {
    ...COMMON,
    // no-transform: the server would gzip a CSV on its way out. The bytes checked are the bytes sent.
    "Cache-Control": "no-store, no-transform",
    "Content-Type": opened.type,
    // Fixed words and the short run id: no dataset name and no upload name (D54).
    "Content-Disposition": `attachment; filename="${opened.saveAs}-${shortRunId(runId)}.${opened.extension}"`,
  };
  if (request.method === "HEAD") {
    await opened.close();
    return new Response(null, { headers });
  }
  // A visitor who leaves before the body is read would leave the file open: nothing cancels a
  // body that never started.
  if (request.signal.aborted) await opened.close();
  else request.signal.addEventListener("abort", () => void opened.close(), { once: true });
  return new Response(opened.body(), { headers });
}
