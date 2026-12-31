// Diagnostic fixture for one worker restart. The worker and Gateway stay unmodified.
import { appendFileSync, readFileSync } from "node:fs";
import { createServer, request } from "node:http";
import { setTimeout as delay } from "node:timers/promises";

export function staleResponses(trace) {
  return [...trace.matchAll(/^\d+ POST headers 404 (ping|tools\/call|tools\/list) 1\n/gm)]
    .map((match) => match[1]);
}

export function sawRetryResponse(wire) {
  const parts = wire.split(" scripted retry selected\n");
  return parts.length === 2 && staleResponses(parts[1]).length > 0;
}

export function notificationGate(workerPort, observed, report, timeoutMs = 30_000) {
  let originalSession;
  return createServer((incoming, downstream) => {
    const { method, url, headers } = incoming;
    const host = "127.0.0.1";
    if (
      headers.host !== host + ":" + incoming.socket.localPort ||
      headers.origin !== undefined ||
      !(url === "/mcp" && ["GET", "POST", "DELETE"].includes(method) ||
        url === "/ready" && method === "GET")
    ) {
      downstream.writeHead(403).end();
      return;
    }
    const session = headers["mcp-session-id"];
    const upstream = request({
      host, port: workerPort, method, path: url, agent: false,
      headers: { host: host + ":" + workerPort, connection: "close" },
    });
    // Let each HTTP connection frame its own stream. Only relay the MCP exchange.
    for (const name of ["accept", "authorization", "content-type", "last-event-id",
      "mcp-protocol-version", "mcp-session-id"]) {
      if (headers[name] !== undefined) upstream.setHeader(name, headers[name]);
    }
    // Preserve the failed tool request as a transport failure during the outage.
    upstream.on("error", () => downstream.destroy());
    incoming.on("error", () => upstream.destroy());
    downstream.on("close", () => upstream.destroy());
    upstream.on("response", async (response) => {
      response.on("error", () => downstream.destroy());
      if (url === "/mcp" && method === "GET" && session && response.statusCode === 200) {
        originalSession ??= session;
      }
      if (method === "GET" && session && session === originalSession && response.statusCode === 404) {
        // A server-side write can finish before the client sees the POST response.
        const deadline = performance.now() + timeoutMs;
        const closed = () => report("notification closed");
        downstream.once("close", closed);
        report("notification held");
        while (!downstream.destroyed && !observed()) {
          if (performance.now() >= deadline) {
            report("notification timeout");
            downstream.off("close", closed);
            downstream.destroy();
            return;
          }
          await delay(10);
        }
        if (downstream.destroyed) return;
        downstream.off("close", closed);
        report("notification released");
      }
      for (const name of ["content-type", "mcp-protocol-version", "mcp-session-id"]) {
        const value = response.headers[name];
        if (value !== undefined) downstream.setHeader(name, value);
      }
      downstream.statusCode = response.statusCode;
      downstream.flushHeaders();
      response.pipe(downstream);
    });
    incoming.pipe(upstream);
  });
}

if (import.meta.main) {
  const [port, worker, wire] = process.argv.slice(2);
  notificationGate(
    Number(worker),
    () => sawRetryResponse(readFileSync(wire, "utf8")),
    (event) => {
      appendFileSync(wire, Date.now() + " " + event + "\n");
      console.log(event);
    },
  ).listen(Number(port), "127.0.0.1");
}
