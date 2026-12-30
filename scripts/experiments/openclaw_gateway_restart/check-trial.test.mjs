import assert from "node:assert/strict";
import test from "node:test";
import { checkReport, checkScripted, checkWire } from "./check-trial.mjs";

const failed = "1 POST error - -\n";
const retry = "2 scripted retry selected\n";
const expired = "3 GET headers 404 -\n";
const ping = "4 POST headers 404 ping\n";
const listing = "4 POST headers 404 tools/list\n";
const staleCall = "4 POST headers 404 tools/call\n";
const setup = "5 POST headers 200 initialize\n6 POST headers 200 tools/list\n";
const calls = "7 POST headers 200 tools/call\n8 POST headers 200 tools/call\n";

test("scripted traces require local provider, fault order and clean shutdown", () => {
  const events = ["worker_stopped", "failure_observed", "worker_ready", "retry_selected"];
  const report = {
    mode: "scripted", actual_model: false, provider: { forwarded_responses: 0, error_count: 0 },
    processes_stopped: true, owned_empty: true, owner_lock_released: true, cleanup_errors: [],
    recovery: { policy_check: { turn: "a" }, events: events.map((event) => ({ event })) },
  };
  checkScripted(report);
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
  const held = "notification held before retry\n";
  const post = retry + ping + setup + calls;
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

test("the sample must corroborate recovery and both compiler lifecycles", () => {
  const recovery = { attempts: 3, containers: { created: 2, destroyed: 2 } };
  const success = { passed: true, recovery };
  const failure = { passed: false, error_code: "tool-error", recovery_diagnostic: { attempts: 2 } };
  checkReport(success, true);
  checkReport(failure, false);
  assert.throws(() => checkReport(failure, true));
  assert.throws(() => checkReport({ ...failure, error_code: "timeout" }, false));
  assert.throws(() => checkReport({ ...success, recovery: { ...recovery, attempts: 4 } }, true));
  recovery.containers.destroyed = 1;
  assert.throws(() => checkReport(success, true));
});
