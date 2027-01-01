import http from "node:http";

export interface RawResponse {
  status: number;
  headers: http.IncomingHttpHeaders;
  body: string;
  /** When each marker first appeared in the body, in ms since the epoch. */
  markersAt: Record<string, number>;
}

/** A request with any Host header (fetch does not let a caller set Host). */
export function rawRequest(
  port: number,
  method: string,
  path: string,
  headers: Record<string, string>,
  body?: string,
  markers: string[] = [],
): Promise<RawResponse> {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: "127.0.0.1", port, method, path, headers, timeout: 15_000 }, (res) => {
      let text = "";
      const markersAt: Record<string, number> = {};
      res.setEncoding("utf8");
      res.on("data", (chunk: string) => {
        text += chunk;
        for (const m of markers) if (markersAt[m] === undefined && text.includes(m)) markersAt[m] = Date.now();
      });
      res.on("end", () => resolve({ status: res.statusCode ?? 0, headers: res.headers, body: text, markersAt }));
    });
    req.on("error", reject);
    req.on("timeout", () => req.destroy(new Error("timed out")));
    if (body !== undefined) req.write(body);
    req.end();
  });
}

export function rawGet(port: number, path: string, headers: Record<string, string>, markers: string[] = []) {
  return rawRequest(port, "GET", path, headers, undefined, markers);
}
