import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import test from "node:test";
import { notificationGate, sawRetryResponse } from "./notification-gate.mjs";

async function listen(t, server) {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => {
    server.close();
    server.closeAllConnections();
  });
  return server.address().port;
}

async function fixture(t, timeout) {
  let expired = false;
  let wire = "";
  const held = Promise.withResolvers();
  const events = [];
  const worker = await listen(t, createServer((req, res) => {
    assert.equal(req.headers.host, "127.0.0.1:" + worker);
    assert.equal(req.headers.authorization, "Bearer fixture");
    if (req.url === "/ready") return res.writeHead(200).end();
    if (req.headers["mcp-session-id"] === "down") return req.socket.destroy();
    if (expired) return res.writeHead(404, { "content-length": 0 }).end();
    res.writeHead(200, { "content-type": "text/event-stream" }).end(": open\n\n");
  }));
  const gate = await listen(t, notificationGate(worker, () => sawRetryResponse(wire), (event) => {
    events.push(event);
    if (event === "notification held") held.resolve();
  }, timeout));
  const send = (method, session = "old", port = gate, path = "/mcp", signal = AbortSignal.timeout(3000)) =>
    fetch("http://127.0.0.1:" + port + path, {
      method,
      headers: { authorization: "Bearer fixture", "mcp-session-id": session },
      signal,
    });
  assert.equal((await send("GET", "old", gate, "/ready")).status, 200);
  assert.equal(await (await send("GET")).text(), ": open\n\n");
  expired = true;
  return { send, worker, events, held: held.promise, trace: (line) => { wire += line + "\n"; } };
}

test("only complete stale responses after selection can release the notification", () => {
  const selected = "1 POST headers 404 ping 1\n2 scripted retry selected\n";
  for (const other of [
    "GET headers 404 ping 1\n",
    "POST headers 404 ping 2\n",
    "POST headers 200 ping\n",
    "POST headers 404 ping",
    "POST headers 404 ping/other\n",
    "POST error - ping\n",
    "POST headers 404 server/discover\n",
  ]) {
    assert.equal(sawRetryResponse(selected + "3 " + other), false);
  }
  assert.equal(sawRetryResponse("1 POST headers 404 ping 1\n"), false);
  assert.equal(sawRetryResponse(selected + "3 POST headers 404 ping 1\n"), true);
});

for (const method of ["tools/list", "tools/call", "ping"]) {
  test("holds the old GET through the " + method + " response", { timeout: 5000 }, async (t) => {
    const { send, events, held, trace } = await fixture(t, 1000);
    await assert.rejects(send("POST", "down"), /fetch failed/);
    trace("1 POST headers 404 tools/list");
    const get = send("GET");
    await held;
    trace("2 scripted retry selected");
    trace("3 POST headers 404 server/discover");
    assert.equal((await send("GET", "other")).status, 404);
    assert.equal((await send("POST")).status, 404);
    assert.deepEqual(events, ["notification held"]);
    trace("4 POST headers 404 " + method + " 1");
    assert.equal((await get).status, 404);
    assert.deepEqual(events, ["notification held", "notification released"]);
  });
}

test("the proxy relays MCP headers and bodies without forwarding unrelated headers", async (t) => {
  const worker = await listen(t, createServer(async (req, res) => {
    assert.equal(req.headers["x-client-only"], undefined);
    assert.equal(req.headers["mcp-protocol-version"], "2025-06-18");
    assert.equal(req.headers["content-type"], "application/json");
    let body = "";
    for await (const chunk of req) body += chunk;
    res.writeHead(200, {
      "mcp-session-id": "replacement",
      "content-type": "application/json",
      "set-cookie": "worker=private",
      "x-worker-only": "private",
    }).end(body);
  }));
  const gate = await listen(t, notificationGate(worker, () => false, () => {}));
  const response = await fetch("http://127.0.0.1:" + gate + "/mcp", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "mcp-protocol-version": "2025-06-18",
      "x-client-only": "private",
    },
    body: "{}",
    signal: AbortSignal.timeout(3000),
  });
  assert.equal(response.headers.get("mcp-session-id"), "replacement");
  assert.equal(response.headers.get("content-type"), "application/json");
  assert.equal(response.headers.get("x-worker-only"), null);
  assert.equal(response.headers.get("set-cookie"), null);
  assert.equal(await response.text(), "{}");
});

test("closing the client during a hold leaves a close marker", async (t) => {
  const { send, events, held } = await fixture(t, 1000);
  const controller = new AbortController();
  const response = send("GET", "old", undefined, undefined, controller.signal);
  await held;
  controller.abort();
  await assert.rejects(response);
  await t.waitFor(() => assert.ok(events.includes("notification closed")), { timeout: 1000 });
  assert.deepEqual(events, ["notification held", "notification closed"]);
});

test("a missing retry fails closed", async (t) => {
  const { send, events } = await fixture(t, 30);
  await assert.rejects(send("GET"), /fetch failed/);
  assert.deepEqual(events, ["notification held", "notification timeout"]);
});

test("late control goes directly to the worker", async (t) => {
  const { worker, send, events } = await fixture(t);
  assert.equal((await send("GET", "old", worker)).status, 404);
  assert.deepEqual(events, []);
});

test("a worker restart cannot expose expiry before the stale POST", { timeout: 5000 }, async (t) => {
  const worker = createServer((req, res) => {
    res.writeHead(200, { "content-type": "text/event-stream" });
    res.write(": open\n\n");
  });
  const port = await listen(t, worker);
  const held = Promise.withResolvers();
  let wire = "";
  const gate = await listen(t, notificationGate(port, () => sawRetryResponse(wire), (event) => {
    if (event === "notification held") held.resolve();
  }));
  const send = (method, session = "old") => fetch("http://127.0.0.1:" + gate + "/mcp", {
    method,
    headers: { "mcp-session-id": session },
    signal: AbortSignal.timeout(3000),
  });
  const stream = await send("GET");
  const closed = once(worker, "close");
  worker.close();
  worker.closeAllConnections();
  await closed;
  await assert.rejects(stream.text());
  await assert.rejects(send("POST"), /fetch failed/);

  const replacement = createServer((req, res) => {
    res.writeHead(req.headers["mcp-session-id"] === "old" ? 404 : 200).end();
  });
  replacement.listen(port, "127.0.0.1");
  await once(replacement, "listening");
  t.after(() => replacement.close());
  const get = send("GET").then((response) => {
    wire += " GET headers " + response.status + "\n";
    return response;
  });
  await held.promise;
  wire += "1 scripted retry selected\n";
  const post = await send("POST");
  assert.equal(post.status, 404);
  assert.doesNotMatch(wire, /GET headers/);
  wire += "2 POST headers 404 tools/list 1\n";
  assert.equal((await get).status, 404);
  assert.equal((await send("POST", "new")).status, 200);
});
