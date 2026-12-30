// Compare the client-side ordering with the scripted sample's independent outcome.
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { staleResponses } from "./notification-gate.mjs";

const earlyMethod = new Map([
  ["main", "tools/call"],
  ["notification", "tools/call"],
  ["early", "tools/list"],
  ["both", "tools/list"],
  ["ping", "ping"],
]);

export function checkWire(variant, timing, wire, gateLog) {
  assert(earlyMethod.has(variant), "unknown build");
  assert(["immediate", "earlyrepeat", "expiry"].includes(timing), "unknown retry timing");
  const parts = wire.split(" scripted retry selected\n");
  assert.equal(parts.length, 2, "expected exactly one retry selection");
  const [before, after] = parts;
  assert.match(before, / POST error /);
  assert.doesNotMatch(before, / POST headers \d+ tools\/call\n/);
  assert.doesNotMatch(after, / POST error /);
  const late = timing === "expiry";
  assert.equal(before.includes(" GET headers 404 "), late, "wrong notification ordering");
  const method = earlyMethod.get(variant);
  if (late) {
    assert.equal(gateLog, undefined, "late control must bypass the gate");
    assert.deepEqual(staleResponses(after), []);
  } else {
    assert.doesNotMatch(gateLog, /notification timeout/);
    if (timing === "earlyrepeat") {
      assert.match(before, /^notification held before retry$/m);
      assert.match(gateLog, /notification held/);
    }
    // The client may close the held GET as soon as the POST proves expiry.
    assert.deepEqual(staleResponses(after.split(" GET headers 404 ")[0]), [method]);
    const steps = [...after.matchAll(/^\d+ POST headers (\d+ (?:ping|initialize|tools\/list|tools\/call))\n/gm)]
      .map((match) => match[1]);
    const expected = ["404 " + method];
    if (method !== "tools/call") {
      expected.push("200 initialize", "200 tools/list", "200 tools/call", "200 tools/call");
    }
    assert.deepEqual(steps, expected);
    return method !== "tools/call";
  }
  assert.doesNotMatch(after, / ping\n/);
  const recovered = ["notification", "both"].includes(variant);
  const calls = [...after.matchAll(/ POST headers (\d+) tools\/call\n/g)].map((m) => m[1]);
  assert.deepEqual(calls, recovered ? ["200", "200"] : []);
  return recovered;
}

export function checkReport(report, recovered) {
  const recovery = report.recovery ?? report.recovery_diagnostic;
  assert.equal(report.passed, recovered);
  assert.equal(recovery.attempts, recovered ? 3 : 2);
  if (recovered) {
    assert.deepEqual(recovery.containers, { created: 2, destroyed: 2 });
  } else {
    assert.equal(report.error_code, "tool-error");
  }
}

export function checkScripted(report) {
  assert.equal(report.mode, "scripted");
  assert.equal(report.actual_model, false);
  assert.equal(report.provider.forwarded_responses, 0);
  assert.equal(report.provider.error_count, 0);
  assert.equal(report.processes_stopped, true);
  assert.equal(report.owned_empty, true);
  assert.equal(report.owner_lock_released, true);
  assert.deepEqual(report.cleanup_errors, []);
  const recovery = report.recovery;
  assert.ok(recovery.policy_check);
  assert.deepEqual(recovery.events.slice(0, 4).map((event) => event.event),
    ["worker_stopped", "failure_observed", "worker_ready", "retry_selected"]);
}

if (import.meta.main) {
  const [variant, timing, root] = process.argv.slice(2);
  const gate = join(root, "notification-gate.log");
  const report = JSON.parse(readFileSync(join(root, "report.json"), "utf8"));
  checkScripted(report);
  const recovered = checkWire(
    variant, timing, readFileSync(join(root, "wire.log"), "utf8"),
    existsSync(gate) ? readFileSync(gate, "utf8") : undefined,
  );
  checkReport(report, recovered);
  console.log(variant, timing, recovered ? "recovered" : "expected tool failure", "cleanup confirmed");
}
