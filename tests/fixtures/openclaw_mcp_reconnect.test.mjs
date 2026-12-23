// Characterize the published runtime directly, without a Gateway, worker or model.
import assert from "node:assert/strict";
import { once } from "node:events";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { pathToFileURL } from "node:url";

const root = process.env.OPENCLAW_PACKAGE;
assert.ok(root, "Set OPENCLAW_PACKAGE to the installed openclaw package directory");
const manifest = JSON.parse(await readFile(join(root, "package.json"), "utf8"));
assert.equal(manifest.name, "openclaw");
assert.ok(["2026.11.10", "2026.12.18"].includes(manifest.version), "Unverified OpenClaw version");
console.log("OpenClaw", manifest.version);

const home = await mkdtemp(join(tmpdir(), "openclaw-reconnect-"));
after(() => rm(home, { recursive: true, force: true }));
process.env.OPENCLAW_HOME = home;
process.env.OPENCLAW_STATE_DIR = join(home, "state");
process.env.OPENCLAW_CONFIG_PATH = join(home, "unused-config");
const { createSessionMcpRuntime } = await import(
  pathToFileURL(join(root, "dist/agents/agent-bundle-mcp-runtime.js")).href
);

async function listen(server, port) {
  server.listen(port, "127.0.0.1");
  await once(server, "listening");
  return server.address().port;
}

async function stop(server) {
  if (!server.listening) return;
  const closed = once(server, "close");
  server.close();
  server.closeAllConnections();
  await closed;
}

function fixture() {
  const calls = [];
  const lists = [];
  const notifications = [];
  const release = Promise.withResolvers();
  let generation = 0;
  let restarted = false;
  let released = false;
  const server = createServer(async (req, res) => {
    assert.equal(req.url, "/mcp");
    let session = req.headers["mcp-session-id"];
    if (req.method === "DELETE") {
      res.writeHead(204).end();
      return;
    }
    if (req.method === "GET") {
      notifications.push(session);
      if (restarted && session === "s1") {
        res.writeHead(404).end("Session not found");
      } else {
        res.writeHead(200, { "content-type": "text/event-stream" });
        res.write(": ready\n\n");
      }
      return;
    }
    assert.equal(req.method, "POST");
    let body = "";
    for await (const chunk of req) body += chunk;
    const { id, method, params } = JSON.parse(body);
    const reply = (result) => {
      res.writeHead(200, { "content-type": "application/json", "mcp-session-id": session });
      res.end(JSON.stringify({ jsonrpc: "2.0", id, result }));
    };
    if (method === "server/discover") {
      // Newer clients probe for modern MCP before initializing a stateful 2025-11-25 peer.
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ jsonrpc: "2.0", id, error: { code: -32601, message: "Method not found" } }));
    } else if (method === "initialize") {
      assert.equal(session, undefined);
      session = "s" + ++generation;
      reply({
        protocolVersion: "2025-11-25",
        capabilities: { tools: {} },
        serverInfo: { name: "loopback", version: "1.0.0" },
      });
    } else if (method === "notifications/initialized") {
      res.writeHead(202).end();
    } else if (method === "tools/list") {
      lists.push(session);
      if (session === "s2") await release.promise;
      reply({ tools: [{ name: "probe", description: session, inputSchema: { type: "object" } }] });
    } else {
      assert.equal(method, "tools/call");
      assert.equal(params.name, "probe");
      if (session === "s2") assert.ok(released, "Call reached the server before list release");
      calls.push([session, params.arguments.attempt]);
      if (session === "s1") res.writeHead(404).end("Session not found");
      else reply({ content: [{ type: "text", text: params.arguments.attempt }] });
    }
  });
  return {
    server,
    calls,
    lists,
    notifications,
    release() {
      released = true;
      release.resolve();
    },
    assertSessions() {
      assert.equal(generation, 2);
      assert.deepEqual(notifications, restarted ? ["s1", "s1", "s2"] : ["s1", "s2"]);
    },
    async restart(port) {
      restarted = true;
      await listen(server, port);
    },
  };
}

for (const scenario of ["dispatch starts refresh", "dispatch during refresh", "POST 404 control"]) {
  test(scenario, { timeout: 30_000 }, async (t) => {
    const peer = fixture();
    const port = await listen(peer.server, 0);
    const url = "http://127.0.0.1:" + port + "/mcp";
    t.after(() => stop(peer.server));
    const runtime = createSessionMcpRuntime({
      sessionId: "reconnect-" + port,
      workspaceDir: home,
      cfg: { mcp: { servers: { lab: { transport: "streamable-http", url } } } },
    });
    const issued = [];
    const call = (attempt) => {
      issued.push(attempt);
      return runtime.callTool("lab", "probe", { attempt });
    };
    const control = scenario === "POST 404 control";
    const expected = control ? [["s1", "interrupted"]] : [];
    const listed = () => assert.deepEqual(peer.lists, ["s1", "s2"]);
    const wait = (check) => t.waitFor(check, { timeout: 8_000, interval: 10 });
    try {
      assert.equal((await runtime.getCatalog()).tools.length, 1);
      await wait(() => assert.deepEqual(peer.notifications, ["s1"]));
      if (control) {
        await assert.rejects(call("interrupted"), /Session not found/);
      } else {
        await stop(peer.server);
        await assert.rejects(call("interrupted"), /fetch failed/);
        await peer.restart(port);
        await wait(() => assert.deepEqual(peer.notifications, ["s1", "s1"]));
        await wait(() => assert.ok(runtime.peekCatalog()?.diagnostics?.length));
      }

      if (scenario === "dispatch during refresh") {
        await runtime.getCatalog();
        await wait(listed);
      }
      // A call must never be replayed by the runtime. Only the test initiates new calls.
      const next = call("next");
      if (control) {
        await wait(listed);
        assert.deepEqual(peer.calls, expected);
        peer.release();
        assert.equal((await next).content[0].text, "next");
        expected.push(["s2", "next"]);
      } else {
        await assert.rejects(next, { message: 'bundle-mcp server "lab" is not connected' });
        await wait(listed);
        assert.deepEqual(peer.calls, []);
        peer.release();
      }

      await wait(() => {
        const catalog = runtime.peekCatalog();
        assert.equal(catalog?.tools.length, 1);
        assert.ok(!catalog.diagnostics?.length);
      });
      assert.equal((await call("after")).content[0].text, "after");
      await wait(peer.assertSessions);
    } finally {
      peer.release();
      await runtime.dispose();
    }
    peer.assertSessions();
    listed();
    assert.deepEqual(issued, ["interrupted", "next", "after"]);
    assert.deepEqual(peer.calls, [...expected, ["s2", "after"]]);
    const received = peer.calls.map((pair) => pair.join("/")).join(", ");
    t.diagnostic("Issued " + issued.length + ", received " + received);
  });
}
