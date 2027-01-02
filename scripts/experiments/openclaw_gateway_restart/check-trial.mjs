// Compare the client-side ordering with the scripted sample's independent outcome.
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

const earlyMethod = new Map([
  ["main", "tools/call"],
  ["notification", "tools/call"],
  ["early", "tools/list"],
  ["both", "tools/list"],
  ["ping", "ping"],
]);

function exchange(method, status, session) {
  return [
    `POST sent - ${method} ${method === "initialize" ? 0 : session}`,
    `POST headers ${status} ${method} ${session}`,
  ];
}

const discovery = [...exchange("initialize", 200, 2), ...exchange("tools/list", 200, 2)];
const call = exchange("tools/call", 200, 2);

function postSteps(lines) {
  return lines.filter((line) => /^POST (sent|headers) /.test(line)
    && !/ (server\/discover|notifications\/initialized) \d+$/.test(line));
}

export function checkWire(variant, timing, wire, gateLog) {
  assert(earlyMethod.has(variant), "unknown build");
  assert(["immediate", "earlyrepeat", "expiry"].includes(timing), "unknown retry timing");
  const lines = wire.trimEnd().split("\n").map((line) => line.replace(/^\d+ /, ""));
  const failed = lines.findIndex((line) => line.startsWith("POST error "));
  assert.match(lines[failed], /^POST error - (-|tools\/call) 1$/);
  assert.doesNotMatch(lines.slice(0, failed).join("\n"), /POST headers \d+ tools\/call /);
  const retry = lines.indexOf("scripted retry selected");
  assert.ok(retry > failed && lines.lastIndexOf("scripted retry selected") === retry);
  const late = timing === "expiry";
  const faults = lines.filter((line) => /^POST error |^GET headers 404 /.test(line));
  const expired = "GET headers 404 - 1";
  const expiry = lines.indexOf(expired);
  const before = lines.slice(failed + 1, retry);
  const after = lines.slice(retry + 1);
  if (late) {
    assert.equal(gateLog, undefined, "late control must bypass the gate");
    assert.deepEqual(faults, [lines[failed], expired]);
    assert.ok(failed < expiry && expiry < retry, "wrong notification ordering");
    assert.deepEqual(postSteps(lines.slice(failed + 1, expiry)), []);
    // Discovery may straddle selection, but both tool sends must follow both.
    assert.equal(postSteps(before).some((step) => step.includes(" tools/call ")), false);
    const steps = postSteps(lines.slice(expiry + 1));
    const recovered = ["notification", "both"].includes(variant);
    assert.deepEqual(steps, recovered ? [...discovery, ...call, ...call] : discovery.slice(0, steps.length));
    return recovered;
  }

  assert.doesNotMatch(gateLog, /notification timeout/);
  assert.deepEqual(postSteps(before), []);
  const method = earlyMethod.get(variant);
  const stale = exchange(method, 404, 1);
  const response = lines.indexOf(stale[1]);
  assert.ok(response > retry);
  assert.deepEqual(faults, expiry < 0 ? [lines[failed]] : [lines[failed], expired]);
  if (expiry >= 0) assert.ok(expiry > response, "premature notification expiry");
  if (timing === "earlyrepeat") {
    assert.match(gateLog, /notification held/);
    const held = lines.indexOf("notification held");
    assert.ok(failed < held && held < retry);
    assert.deepEqual(lines.filter((line) => line === "notification held"), ["notification held"]);
    assert.ok(!lines.slice(held + 1, response).some((line) =>
      /^(notification (closed|released|timeout)|GET error )/.test(line)), "hold ended before POST 404");
  }
  const recovered = method !== "tools/call";
  assert.deepEqual(postSteps(after), recovered ? [...stale, ...discovery, ...call, ...call] : stale);
  return recovered;
}

export function checkReport(report, recovered, status) {
  assert.equal(status, recovered ? "0" : "1", "unexpected agent exit status");
  assert.ok(!Object.hasOwn(report, "event_capture_error_type"), "Docker event capture failed");
  const recovery = report.recovery ?? report.recovery_diagnostic;
  assert.equal(report.passed, recovered);
  assert.equal(recovery.attempts, recovered ? 3 : 2);
  if (recovered) {
    assert.deepEqual(recovery.containers, { created: 2, destroyed: 2 });
  } else {
    assert.equal(report.error_code, "tool-error");
  }
}

// Docker and the sample use integer nanoseconds beyond Number's exact range.
export function parseEvidence(text) {
  return JSON.parse(text, (key, value, context) =>
    key === "timeNano" || key === "time_ns" ? BigInt(context.source) : value);
}

export function checkContainers(events, owner, ready, recovered) {
  assert.ok(/^[a-f0-9]{32}$/.test(owner), "invalid owner");
  assert.ok(typeof ready === "bigint" && ready > 0n, "invalid readiness");
  const created = new Map();
  const destroyed = new Map();
  for (const { Type, Action, Actor, timeNano } of events) {
    assert.ok(Type === "container" && Actor.Attributes["maf-sandbox.scope"] === "openclaw-bicep-" + owner,
      "unexpected Docker scope");
    assert.ok(/^[a-f0-9]{64}$/.test(Actor.ID), "invalid container identity");
    assert.ok(typeof timeNano === "bigint" && timeNano > ready, "execution before readiness");
    if (Action !== "create" && Action !== "destroy") continue;
    const times = Action === "create" ? created : destroyed;
    assert.ok(!times.has(Actor.ID), "duplicate lifecycle event");
    times.set(Actor.ID, timeNano);
  }
  assert.equal(created.size, recovered ? 2 : 0);
  assert.equal(destroyed.size, created.size);
  for (const { Actor, timeNano } of events) {
    const start = created.get(Actor.ID);
    const end = destroyed.get(Actor.ID);
    assert.ok(start < end && start <= timeNano && timeNano <= end, "incomplete compiler lifetime");
  }
}

const failureSignals = [
  "delivery_not_sent", "delivery_unknown",
  "dispatch_error", "direct_error", "only_status_tool_error", "external_api", "exact_fetch_failed",
  "fetch_failed", "refused", "not_connected", "result_present", "retry_field",
  "retry_text", "ready_text",
];

export function checkScripted(report, variant, timing) {
  assert.equal(report.mode, "scripted");
  assert.equal(report.actual_model, false);
  assert.equal(report.provider.forwarded_responses, 0);
  assert.equal(report.provider.error_count, 0);
  assert.equal(report.processes_stopped, true);
  assert.equal(report.owned_empty, true);
  assert.equal(report.owner_lock_released, true);
  assert.deepEqual(report.cleanup_errors, []);
  const recovery = report.recovery;
  const ready = timing === "ready";
  const comparison = timing === "directory" || timing === "direct";
  if (comparison) {
    assert.equal(variant, "both");
    assert.equal(report.retry_surface, timing);
    assert.equal(recovery.profile, `scripted-${timing}-restart-v1`);
    const [decision] = recovery.decisions;
    assert.equal(recovery.decisions.length, 1);
    assert.equal(decision.bicep, timing === "direct");
    assert.equal(decision.dispatcher, timing === "directory");
    assert.ok(["auto", "default"].includes(decision.tool_choice));
    assert.equal(decision.finish_reason, "tool_calls");
    assert.equal(decision.selection, "bicep");
  } else {
    assert.equal(recovery.profile, ready ? "scripted-worker-readiness-v1" : "scripted-worker-restart-v1");
  }
  assert.equal(recovery.policy_check.prompt_sha256,
    "63bdcc4b56459548376b30c7c672c95d13fc8893329ae81314d00fe11ecb95c3");
  assert.deepEqual(recovery.events.slice(0, 4).map((event) => event.event),
    ["worker_stopped", "failure_observed", "worker_ready", "retry_selected"]);
  const signal = recovery.events[1].signal;
  assert.ok(failureSignals.every((key) => typeof signal[key] === "boolean"), "missing failure signal");
  const refusal = timing === "expiry" || ready || comparison;
  assert.equal(signal.delivery_not_sent, variant === "both" && refusal);
  assert.equal(signal.delivery_unknown, variant === "both" && !refusal);
  const observation = recovery.events[2];
  if (ready) {
    assert.equal(variant, "both");
    assert.equal(observation.readiness_attached, true);
    assert.match(observation.message_sha256, /^[a-f0-9]{64}$/);
    assert.match(recovery.events[1].message_sha256, /^[a-f0-9]{64}$/);
    assert.notEqual(observation.message_sha256, recovery.events[1].message_sha256);
  } else {
    assert.equal(observation.readiness_attached, undefined);
    assert.equal(observation.message_sha256, undefined);
  }
  if (variant === "both") {
    assert.equal(signal.dispatch_error, timing !== "direct");
    if (comparison) assert.equal(signal.direct_error, timing === "direct");
    assert.ok(signal.external_api && !signal.result_present);
  }
  return failureSignals.filter((key) => signal[key]);
}

if (import.meta.main) {
  const [variant, timing, root, status] = process.argv.slice(2);
  const gate = join(root, "notification-gate.log");
  const report = parseEvidence(readFileSync(join(root, "report.json"), "utf8"));
  if (timing === "direct") {
    const offered = report.provider?.direct_offered;
    const failures = ["missing-direct-tool", "wrong-tool-exposure", "wrong-direct-call",
      "wrong-failure-identity", "missing-fork-result", "invalid-direct-result", "wrong-direct-projection", "other"]
      .filter(code => report.provider?.error_codes?.[code] > 0);
    console.log("direct Bicep offered", offered?.bicep === true, "dispatcher offered",
      offered?.dispatcher === true, "relay failures", failures.join(",") || "none");
  }
  const observed = checkScripted(report, variant, timing);
  console.log(variant, timing, "interrupted message indicators", observed.join(",") || "none");
  const recovered = checkWire(
    variant, ["ready", "directory", "direct"].includes(timing) ? "expiry" : timing,
    readFileSync(join(root, "wire.log"), "utf8"),
    existsSync(gate) ? readFileSync(gate, "utf8") : undefined,
  );
  checkReport(report, recovered, status);
  const owner = readFileSync(join(root, "owner", "owner"), "utf8").trim();
  const finalEvents = readFileSync(join(root, "docker-events.jsonl"), "utf8").trim();
  checkContainers(finalEvents ? finalEvents.split("\n").map(parseEvidence) : [],
    owner, report.recovery.events[2].time_ns, recovered);
  console.log(variant, timing, recovered ? "recovered" : "expected tool failure", "cleanup confirmed");
}
