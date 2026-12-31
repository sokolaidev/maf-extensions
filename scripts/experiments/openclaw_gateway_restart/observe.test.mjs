import assert from "node:assert/strict";
import { once } from "node:events";
import { mkdtempDisposableSync, readFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

test("the observer correlates sends with session changes without exposing values", async (t) => {
  const root = mkdtempDisposableSync(join(tmpdir(), "mcp-observe-"));
  t.after(() => root.remove());
  process.env.OPENCLAW_STATE_DIR = join(root.path, "state");
  await import("./observe.mjs");
  let session;
  const server = createServer((req, res) => {
    if (req.method === "GET") return res.writeHead(404).end();
    res.writeHead(200, { "Mcp-Session-Id": session }).end();
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => server.close());
  const url = "http://127.0.0.1:" + server.address().port + "/mcp";
  for (const id of ["private-original", "private-replacement"]) {
    session = id;
    await fetch(url, { method: "POST", body: JSON.stringify({ method: "initialize" }) });
    const headers = { "Mcp-Session-Id": session };
    await fetch(url, { method: "POST", headers, body: JSON.stringify({ method: "tools/list", secret: "private" }) });
    await fetch(url, { headers });
  }
  const wire = readFileSync(join(root.path, "wire.log"), "utf8");
  assert.doesNotMatch(wire, /private|secret/);
  for (const n of [1, 2]) {
    assert.ok(wire.includes("POST headers 200 initialize " + n + "\n"));
    assert.ok(wire.includes("POST sent - tools/list " + n + "\n"));
    assert.ok(wire.includes("GET headers 404 - " + n + "\n"));
  }
});
