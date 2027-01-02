import assert from "node:assert/strict";
import test from "node:test";
import { checkContainers, checkReport, checkScripted, checkWire, parseEvidence } from "./check-trial.mjs";

const failed = "1 POST error - - 1\n";
const retry = "2 scripted retry selected\n";
const expired = "3 GET headers 404 - 1\n";
const exchange = (method, status, session) =>
  `4 POST sent - ${method} ${method === "initialize" ? 0 : session}\n` +
  `5 POST headers ${status} ${method} ${session}\n`;
const ping = exchange("ping", 404, 1);
const listing = exchange("tools/list", 404, 1);
const staleCall = exchange("tools/call", 404, 1);
const init = exchange("initialize", 200, 2);
const list = exchange("tools/list", 200, 2);
const setup = init + list;
const calls = exchange("tools/call", 200, 2).repeat(2);
const held = "2 notification held\n";
const closed = "3 notification closed\n";

test("scripted traces require local provider, fault order and clean shutdown", () => {
  const events = ["worker_stopped", "failure_observed", "worker_ready", "retry_selected"];
  const report = {
    mode: "scripted", actual_model: false, provider: { forwarded_responses: 0, error_count: 0 },
    processes_stopped: true, owned_empty: true, owner_lock_released: true, cleanup_errors: [],
    recovery: {
      profile: "scripted-worker-restart-v1",
      policy_check: { prompt_sha256: "63bdcc4b56459548376b30c7c672c95d13fc8893329ae81314d00fe11ecb95c3" },
      events: events.map((event) => ({ event })),
    },
  };
  const signal = {
    delivery_not_sent: false, delivery_unknown: false,
    dispatch_error: true, direct_error: false, only_status_tool_error: true, external_api: false, exact_fetch_failed: false,
    fetch_failed: false, refused: false, not_connected: false, result_present: false,
    retry_field: false, retry_text: false, ready_text: false, private: "private",
  };
  report.recovery.events[1].signal = signal;
  assert.deepEqual(checkScripted(report), ["dispatch_error", "only_status_tool_error"]);
  assert.throws(() => checkScripted(report, "both", "expiry"));
  signal.external_api = true;
  signal.only_status_tool_error = false;
  signal.delivery_not_sent = true;
  checkScripted(report, "both", "expiry");
  for (const surface of ["directory", "direct"]) {
    const trial = structuredClone(report);
    trial.retry_surface = surface;
    trial.recovery.profile = `scripted-${surface}-restart-v1`;
    trial.recovery.events[1].signal.dispatch_error = surface === "directory";
    trial.recovery.events[1].signal.direct_error = surface === "direct";
    const decision = { bicep: surface === "direct", dispatcher: surface === "directory",
      tool_choice: "default", finish_reason: "tool_calls", selection: "bicep" };
    trial.recovery.decisions = [decision];
    assert.ok(checkScripted(trial, "both", surface).includes(surface === "direct" ? "direct_error" : "dispatch_error"));
    assert.throws(() => checkScripted(trial, "main", surface));
    decision.finish_reason = "stop";
    assert.throws(() => checkScripted(trial, "both", surface));
    decision.finish_reason = "tool_calls";
    decision.bicep = !decision.bicep;
    assert.throws(() => checkScripted(trial, "both", surface));
  }
  const ready = structuredClone(report);
  ready.recovery.profile = "scripted-worker-readiness-v1";
  assert.throws(() => checkScripted(ready, "both", "ready"));
  ready.recovery.events[1].message_sha256 = "a".repeat(64);
  Object.assign(ready.recovery.events[2], { readiness_attached: true, message_sha256: "b".repeat(64) });
  checkScripted(ready, "both", "ready");
  assert.throws(() => checkScripted(ready, "both", "expiry"));
  ready.recovery.events[2].message_sha256 = ready.recovery.events[1].message_sha256;
  assert.throws(() => checkScripted(ready, "both", "ready"));
  assert.throws(() => checkScripted(report, "both", "immediate"));
  signal.delivery_not_sent = false;
  signal.delivery_unknown = true;
  checkScripted(report, "both", "immediate");
  assert.throws(() => checkScripted(report, "both", "expiry"));
  signal.delivery_unknown = false;
  assert.throws(() => checkScripted({ ...report, recovery: { ...report.recovery, policy_check: {} } }));
  signal.refused = "private";
  assert.throws(() => checkScripted(report));
  signal.refused = false;
  assert.throws(() => checkScripted({ ...report, actual_model: true }));
  assert.throws(() => checkScripted({ ...report, owned_empty: false }));
  assert.throws(() => checkScripted({ ...report, provider: { ...report.provider, forwarded_responses: 1 } }));
  report.recovery.events.reverse();
  assert.throws(() => checkScripted(report));
});

test("each build must prove expiry on the expected request", () => {
  const check = (variant, post) => checkWire(variant, "immediate", failed + retry + post, "");
  assert.equal(check("main", staleCall), false);
  assert.equal(check("early", listing + setup + calls), true);
  assert.equal(check("ping", ping + setup + calls), true);
  assert.equal(check("ping", ping + expired + setup + calls), true);
  assert.throws(() => check("early", ping + setup + calls));
  assert.throws(() => check("main", ping + staleCall));
  assert.throws(() => check("ping", listing + setup + calls));
});

test("a timeout, a stale tool POST or a replay cannot count as ping recovery", () => {
  for (const trace of [
    staleCall, "3 POST error - ping\n" + staleCall, expired + ping, ping + ping,
    ping + staleCall, ping + calls, ping + setup + calls, retry + ping,
  ]) {
    assert.throws(() => checkWire("ping", "immediate", failed + retry + trace + setup + calls, ""));
  }
});

test("the held control requires evidence before retry selection", () => {
  const post = retry + ping + closed + setup + calls;
  const check = (prefix, log) => checkWire("ping", "earlyrepeat", failed + prefix + post, log);
  assert.equal(check(held, "notification held"), true);
  assert.throws(() => check("", "notification held"));
  assert.throws(() => check(held, ""));
  assert.throws(() => check(held, "notification held\nnotification timeout"));
});

test("late recovery depends on the notification fix and bypasses the gate", () => {
  const late = failed + expired + retry;
  assert.equal(checkWire("ping", "expiry", late), false);
  assert.equal(checkWire("both", "expiry", late + setup + calls), true);
  assert.throws(() => checkWire("ping", "expiry", late + ping));
  assert.throws(() => checkWire("both", "expiry", late + setup + calls, ""));
  assert.throws(() => checkWire("ping", "expiry", failed + retry + expired));
});

test("notification expiry must follow the interrupted request", () => {
  for (const trace of [expired + failed, expired + failed + expired, failed + expired + failed]) {
    assert.throws(() => checkWire("main", "expiry", trace + retry));
  }
});

test("the replacement catalog must precede late tool responses", () => {
  const check = (trace) => checkWire("both", "expiry", failed + expired + trace);
  assert.equal(check(setup + retry + calls), true);
  assert.equal(check(init + retry + list + calls), true);
  for (const trace of [calls, init + calls, list + calls, list + init + calls, calls + setup]) {
    assert.throws(() => check(retry + trace));
  }
  assert.throws(() => checkWire("both", "expiry", setup + failed + expired + retry + calls));
});

test("the stale request and notification must use the interrupted session", () => {
  const full = failed + expired + retry + setup + calls;
  for (const [from, to] of [
    ["404 - 1", "404 - 3"], ["error - - 1", "error - - 2"],
    ["initialize 2", "initialize 1"], ["tools/list 2", "tools/list 1"],
    ["tools/call 2", "tools/call 3"], ["tools/call 2", "tools/call 0"],
  ]) assert.throws(() => checkWire("both", "expiry", full.replace(from, to)));
  const other = exchange("ping", 404, 3);
  assert.throws(() => checkWire("ping", "immediate", failed + retry + other + setup + calls, ""));
});

test("tool sends must wait for listing and retry selection in either ordering", () => {
  const earlySend = list.replace("5 POST", "4 POST sent - tools/call 2\n5 POST");
  const delayed = calls.slice(calls.indexOf("\n") + 1);
  const trace = init + earlySend + delayed;
  assert.throws(() => checkWire("both", "expiry", failed + expired + retry + trace));
  assert.throws(() => checkWire("ping", "immediate", failed + retry + ping + trace, ""));
  assert.throws(() => checkWire("both", "expiry",
    failed + expired + setup + "4 POST sent - tools/call 2\n" + retry + delayed));
});

test("a held GET must survive until the stale POST response", () => {
  for (const part of [held + closed + retry + ping, held + retry + closed + ping]) {
    assert.throws(() => checkWire("ping", "earlyrepeat", failed + part + setup + calls, "notification held"));
  }
});

test("an early trial cannot refresh before selection", () => {
  for (const extra of [init, list, ping, setup, "2 POST sent - initialize 0\n"]) {
    assert.throws(() => checkWire("ping", "immediate", failed + extra + retry + ping + setup + calls, ""));
    assert.throws(() => checkWire("ping", "earlyrepeat",
      failed + held + extra + retry + ping + closed + setup + calls, "notification held"));
  }
});

const success = { passed: true, recovery: { attempts: 3, containers: { created: 2, destroyed: 2 } } };
const failure = { passed: false, error_code: "tool-error", recovery: { attempts: 2 } };

test("final capture must account for exactly the expected compiler lifetimes", () => {
  const parsed = parseEvidence('{"time_ns":1798667501101000000,"timeNano":1798667501101000001}');
  assert.equal(parsed.timeNano - parsed.time_ns, 1n);
  const owner = "a".repeat(32);
  const event = (id, action, time) => ({
    Type: "container", Action: action, timeNano: BigInt(time),
    Actor: { ID: id.repeat(64), Attributes: { "maf-sandbox.scope": "openclaw-bicep-" + owner } },
  });
  const events = [event("b", "create", 2), event("b", "destroy", 3),
    event("c", "create", 4), event("c", "destroy", 5)];
  const check = (entries, ok = true) => checkContainers(entries, owner, 1n, ok);
  check(events);
  check([], false);
  assert.throws(() => check(events.slice(0, 2), false));
  assert.throws(() => check(events.slice(0, 3)));
  assert.throws(() => check([...events, event("d", "create", 6), event("d", "destroy", 7)]));
  assert.throws(() => check([...events, events[0]]));
  assert.throws(() => check([event("b", "create", 1), ...events.slice(1)]));
  assert.throws(() => check([event("b", "create", 3), ...events.slice(1)]));
  assert.throws(() => check([...events.slice(0, 3), event("d", "destroy", 5)]));
  assert.throws(() => checkContainers(events, "f".repeat(32), 1n, true));
});

test("a report cannot override an unexpected agent exit", () => {
  for (const status of [undefined, "", "2", "137", "143"]) {
    assert.throws(() => checkReport(success, true, status));
    assert.throws(() => checkReport(failure, false, status));
  }
  assert.throws(() => checkReport(success, true, "1"));
  assert.throws(() => checkReport(failure, false, "0"));
});

test("both outcomes require working Docker event capture", () => {
  const error = { event_capture_error_type: "TimeoutExpired" };
  assert.throws(() => checkReport({ ...success, ...error }, true, "0"));
  assert.throws(() => checkReport({ ...failure, ...error }, false, "1"));
});

test("the sample must corroborate recovery and both compiler lifecycles", () => {
  checkReport(success, true, "0");
  checkReport(failure, false, "1");
  assert.throws(() => checkReport(failure, true, "0"));
  assert.throws(() => checkReport({ ...failure, error_code: "timeout" }, false, "1"));
  const recovery = success.recovery;
  assert.throws(() => checkReport({ ...success, recovery: { ...recovery, attempts: 4 } }, true, "0"));
  const incomplete = { ...recovery, containers: { created: 2, destroyed: 1 } };
  assert.throws(() => checkReport({ ...success, recovery: incomplete }, true, "0"));
});
