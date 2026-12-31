// The session numbers are local to this Gateway. Never log arguments or session headers.
import { channel } from "node:diagnostics_channel";
import { appendFileSync } from "node:fs";
import { join } from "node:path";

const wire = join(process.env.OPENCLAW_STATE_DIR, "..", "wire.log");
const methods = new WeakMap();
const sessions = new Map();
function sessionNumber(headers) {
  for (let i = 0; i < headers.length; i += 2) {
    if (String(headers[i]).toLowerCase() !== "mcp-session-id") continue;
    const id = String(headers[i + 1]);
    if (!id) return 0;
    if (!sessions.has(id)) sessions.set(id, sessions.size + 1);
    return sessions.get(id);
  }
  return 0;
}

function record(event, request, response) {
  const method = methods.get(request) ?? "-";
  const headers = method === "initialize" && response ? response.headers : request.headers;
  const fields = [Date.now(), request.method, event, response?.statusCode ?? "-", method, sessionNumber(headers)];
  appendFileSync(wire, fields.join(" ") + "\n");
}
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
  record("sent", request);
});
for (const event of ["create", "headers", "error"]) {
  channel("undici:request:" + event).subscribe(({ request, response }) => {
    if (request.path !== "/mcp" || !["POST", "GET", "DELETE"].includes(request.method)) return;
    record(event, request, response);
  });
}
