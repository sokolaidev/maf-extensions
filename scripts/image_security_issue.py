"""Share one maintainer-owned issue across image security reporters."""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

STATE = re.compile(r"<!-- image-security-issue-state\n(.*?)\n-->", re.DOTALL)
RELEASE_STATE = re.compile(r"<!-- image-release-state\n(.*?)\n-->", re.DOTALL)
EARLIER_REPORT = re.compile(
    r"^Earlier report: #(\d+) \(retained evidence and maintainer discussion\)\.(?:\r?\n|$)(?:\r?\n)?",
    re.MULTILINE,
)
RETIREMENT = re.compile(r"^<!-- image-issue-retire:(\d+) -->(?:\r?\n|$)(?:\r?\n)?", re.MULTILINE)
CLOSE_REQUEST = (
    "<!-- image-issue-close-request -->\n"
    "> **Please close this issue once you have verified the recovery evidence below.** "
    "All reporters show no pending action.\n\n"
)


class TrackerIssues:
    """Refresh maintainer edits between profile writes without paging through all history again."""

    def __init__(self, repo: str, pages: Callable[[str], list[dict]]) -> None:
        self.endpoint = f"repos/{repo}/issues?state=all&sort=created&direction=asc&creator=github-actions%5Bbot%5D"
        self.pages = pages
        self.items: dict[int, dict] = {}
        self.since = ""

    def refresh(self) -> list[dict]:
        # Keep a fixed overlap so changes during pagination and same-second edits are replayed.
        query = self.endpoint + self.since
        if not self.since:
            start = datetime.now(UTC) - timedelta(hours=1)
            self.since = start.strftime("&since=%Y-%m-%dT%H:%M:%SZ")
        for issue in self.pages(query):
            if "pull_request" not in issue:
                self.items[issue["number"]] = issue
        return list(self.items.values())


def marker(profile: str) -> str:
    """Validate the stable profile identity before including it in issue metadata."""
    if not re.fullmatch(r"[a-z0-9-]+", profile):
        raise ValueError("Invalid image profile")
    return f"<!-- image-security-issue:{profile} -->"


def matches(issues: list[dict], profile: str) -> list[dict]:
    """Find bot-owned current and historical reports for one profile."""
    markers = (
        marker(profile),
        f"<!-- image-remediation-attention:{profile} -->",
        f"<!-- image-release-needed:{profile} -->",
    )
    return [
        issue
        for issue in issues
        if "pull_request" not in issue
        and issue.get("user", {}).get("login") == "github-actions[bot]"
        and any(value in (issue.get("body") or "") for value in markers)
    ]


def select(issues: list[dict], profile: str) -> dict | None:
    """Select an open tracker, preserving closed reports as historical evidence."""
    candidates = [
        issue for issue in matches(issues, profile) if issue.get("state", "open") == "open"
    ]
    return min(
        candidates,
        key=lambda issue: (
            marker(profile) not in (issue.get("body") or ""),
            f"<!-- image-remediation-attention:{profile} -->" not in (issue.get("body") or ""),
            -issue["number"],
        ),
        default=None,
    )


def findings_signals(findings: list[dict]) -> set[str]:
    """Version drift and disappearing findings are not new remediation opportunities."""
    result = set()
    for finding in findings:
        identifier = finding["id"]
        result.add(f"finding:{identifier}")
        if finding.get("severity") == "Critical":
            result.add(f"critical:{identifier}")
        for version in (finding.get("fix") or {}).get("versions") or []:
            result.add(f"fix:{identifier}:{version}")
    return result


def lanes(issue: dict | None) -> dict[str, Any]:
    """Read independent reporter state without inferring recovery from human notes."""
    if issue is None:
        return {}
    match = STATE.search(issue.get("body") or "")
    return json.loads(match[1]) if match else {}


def release_signals(state: dict) -> set[str]:
    """Identify actionable release constraints independently of explanatory prose."""
    reasons = state.get("reasons", {})
    signals = findings_signals(reasons.get("vulnerabilities", {}).get("findings", []))
    if "route" in reasons:
        signals.add(f"route:{json.dumps(reasons['route'], sort_keys=True)}")
    for entry in reasons.get("requirements", {}).get("packages", []):
        signals.add(f"requirement:{entry['package']}:{entry['minimumVersion']}")
    if (
        not state.get("resolved", False)
        and state.get("candidateEvidence")
        and not state.get("candidateFindings")
    ):
        signals.add("candidate:scan-passed")
    return signals


def notice(issue: dict | None, signals: set[str], *, lane: str = "scan") -> str | None:
    """Notify only about added findings or remediation opportunities, never refreshed evidence."""
    saved = lanes(issue)
    if not saved or issue is None or issue.get("state", "open") != "open":
        return None
    known = {signal for value in saved.values() for signal in value["signals"]}
    added = sorted(signals - known)
    if not added:
        return None
    generation = saved.get(lane, {}).get("generation", 0)
    digest = hashlib.sha256(json.dumps([lane, generation, sorted(signals)]).encode()).hexdigest()
    details = html.escape("\n".join(added)).replace("@", "&#64;")[:8000]
    return f"<!-- image-security-change:{digest} -->\nNew findings or remediation opportunities:\n\n<pre>{details}</pre>\n\nThe issue body retains the latest evidence from each reporter."


def already_notified(comments: list[dict], message: str) -> bool:
    """Recognize an acknowledged notification when a preceding write response was lost."""
    marker = message.split("\n", 1)[0]
    return any(
        comment.get("user", {}).get("login") == "github-actions[bot]"
        and marker in (comment.get("body") or "")
        for comment in comments
    )


def remember(saved: dict[str, Any], lane: str, signals: set[str], active: bool) -> None:
    """Advance receipt identity on state changes, including removals, but not evidence refreshes."""
    previous = saved.get(lane, {})
    state = {"signals": sorted(signals), "active": active}
    changed = any(previous.get(key) != value for key, value in state.items())
    saved[lane] = {**state, "generation": previous.get("generation", 0) + int(changed)}


def fit_body(body: str, saved: dict[str, Any], limit: int) -> str:
    """Compact reporter displays together, preserving state, evidence links and outside notes."""
    compact = "<!-- image-issue-compact -->"
    if len(body) <= limit and compact not in body:
        return body
    if compact not in body:
        body = compact + "\n\n" + body
    sections = re.compile(
        r"(<!-- image-issue-section:([a-z-]+) -->)(.*?)(<!-- /image-issue-section:\2 -->)",
        re.DOTALL,
    )
    rendered = {}
    previews = {}
    for match in sections.finditer(body):
        lane, content = match[2], match[3]
        metadata = "\n".join(re.findall(r"<!--.*?-->", content, re.DOTALL))
        links = "\n".join(dict.fromkeys(re.findall(r"\[[^\]\n]*\]\([^\s)]*\)", content)))
        state = saved.get(lane, {})
        status = (
            "Pending maintainer action" if state.get("active") else "No pending reporter action"
        )
        rendered[lane] = (
            f"{match[1]}\n### {lane} evidence\n\n{status}. "
            "Report shortened to fit the shared issue; linked evidence retains the full details.\n\n"
            f"{links}\n\n{metadata}\n\n<pre>"
        )
        previews[lane] = html.escape("\n".join(state.get("signals", [])[:20])).replace("@", "&#64;")
    minimal = sections.sub(lambda match: rendered[match[2]] + "</pre>\n" + match[4], body)
    allowance = max(0, min(2000, (limit - len(minimal)) // max(1, len(rendered))))
    return sections.sub(
        lambda match: rendered[match[2]] + previews[match[2]][:allowance] + "</pre>\n" + match[4],
        body,
    )


def update(
    issue: dict | None,
    profile: str,
    lane: str,
    content: str,
    signals: set[str],
    *,
    active: bool = True,
    related: list[dict] | None = None,
    observation: tuple[str, int, int] | None = None,
    images: list[dict] | None = None,
) -> dict[str, str] | None:
    """Refresh an open tracker without mutating closed reports or creating empty ones."""
    if issue is not None and issue.get("state") == "closed":
        return None
    if issue is None and not active:
        return None
    saved = lanes(issue)
    old_body = (issue or {}).get("body") or ""
    if "release" not in saved:
        candidates = sorted(
            ([issue] if issue else []) + (related or []),
            key=lambda value: value["number"],
            reverse=True,
        )
        for candidate in candidates:
            if candidate.get("state") == "closed":
                continue
            legacy_body = candidate.get("body") or ""
            legacy_release = RELEASE_STATE.search(legacy_body)
            if legacy_release and not lanes(candidate):
                state = json.loads(legacy_release[1])
                if isinstance(state, dict) and "reasons" in state:
                    remember(saved, "release", release_signals(state), not state["resolved"])
                    if "<!-- image-release-state\n" not in old_body:
                        old_body += f"\n\n<!-- image-issue-section:release -->\n{legacy_body}\n<!-- /image-issue-section:release -->"
                    break
    legacy_active = any(
        value.get("state", "open") == "open"
        and f"<!-- image-remediation-attention:{profile} -->" in (value.get("body") or "")
        and not lanes(value)
        for value in ([issue] if issue else []) + (related or [])
    )
    if legacy_active:
        remember(saved, "legacy-remediation", set(), True)
    remember(saved, lane, signals, active)
    if observation is not None:
        saved[lane]["observation"] = observation
    if images:
        saved[lane]["images"] = images
    start, end = f"<!-- image-issue-section:{lane} -->", f"<!-- /image-issue-section:{lane} -->"
    section = f"{start}\n{content}\n{end}"
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
    body = STATE.sub("", old_body).replace(CLOSE_REQUEST, "").strip()
    if "<!-- image-release-state\n" in body and "<!-- image-issue-section:release -->" not in body:
        if lanes(issue):
            raise ValueError("Shared image issue has no release section boundary")
        body = (
            f"<!-- image-issue-section:release -->\n{body}\n<!-- /image-issue-section:release -->"
        )
    if pattern.search(body):
        body = pattern.sub(lambda _: section, body)
    else:
        body = f"{body}\n\n{section}".strip()
    if marker(profile) not in body:
        body = f"{marker(profile)}\n\n{body}"
    body = EARLIER_REPORT.sub("", body).rstrip()
    if related is not None:
        body = RETIREMENT.sub("", body).rstrip()
        duplicates = sorted(
            {
                previous["number"]
                for previous in related
                if previous.get("state", "open") == "open"
                and (issue is None or previous["number"] != issue["number"])
            }
        )
        for number in duplicates:
            body += f"\n\n<!-- image-issue-retire:{number} -->"
    encoded = json.dumps(saved, sort_keys=True).replace("<", "\\u003c").replace(">", "\\u003e")
    state_block = f"\n\n<!-- image-security-issue-state\n{encoded}\n-->"
    pending = any(value["active"] for value in saved.values())
    header = CLOSE_REQUEST if not pending and lane != "release" else ""
    body = header + fit_body(body, saved, 60_000 - len(header) - len(state_block)) + state_block
    if len(body) > 60_000:
        raise ValueError("Image issue exceeds the issue size limit")
    payload = {"title": f"Image security needs attention: {profile}", "body": body}
    if issue is not None:
        if not pending and lane == "release":
            payload.update(state="closed", state_reason="completed")
        if all(issue.get(key) == value for key, value in payload.items()):
            return None
    return payload


def retirement(issue: dict, canonical: dict, profile: str) -> dict[str, str] | None:
    """Point the superseded open report at the canonical tracker."""
    if issue["number"] == canonical["number"] or issue.get("state") == "closed":
        return None
    return {
        "body": (issue.get("body") or "")
        + f"\n\nTracking continues in #{canonical['number']} for image `{profile}`. This closure consolidates reports; it does not establish security recovery.",
        "state": "closed",
        "state_reason": "not_planned",
    }
