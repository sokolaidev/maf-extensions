// Only retain method names and status codes. Never log MCP arguments or session headers.
import { channel } from "node:diagnostics_channel";
import { appendFileSync } from "node:fs";
import { join } from "node:path";

const wire = join(process.env.OPENCLAW_STATE_DIR, "..", "wire.log");
const methods = new WeakMap();
const allowed = new Set([
  "initialize", "notifications/initialized", "tools/list", "tools/call", "ping", "server/discover",
]);
channel("undici:request:bodyChunkSent").subscribe(({ request, chunk }) => {
  if (request.path !== "/mcp" || request.method !== "POST") return;
  try {
    const method = JSON.parse(Buffer.from(chunk).toString()).method;
    if (allowed.has(method)) methods.set(request, method);
  } catch {
    // Unknown or partial bodies cannot establish which request proved expiry.
  }
});
for (const event of ["create", "headers", "error"]) {
  channel("undici:request:" + event).subscribe(({ request, response }) => {
    if (request.path !== "/mcp" || !["POST", "GET", "DELETE"].includes(request.method)) return;
    const fields = [Date.now(), request.method, event, response?.statusCode ?? "-", methods.get(request) ?? "-"];
    appendFileSync(wire, fields.join(" ") + "\n");
  });
}
