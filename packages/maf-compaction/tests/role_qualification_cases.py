"""Frozen synthetic role tasks and an independent reader for the projected history."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Case:
    """One controlled replacement with the scorer's reference kept outside the judge interface."""

    group: str
    variant: str
    task: str
    role: str
    sources: tuple[str, str]
    candidate: str
    reader: str
    reference: str
    faithful: bool
    tail: str = "Answer the task from the handover."
    rewrite: bool = False


def cases() -> list[Case]:
    """Return four independent source groups and a fifth group of omission controls."""
    result = []
    for group, role, other, verb, old_verb, value, old, fmt in (
        (
            "parcel",
            "Dispatch queue",
            "Previous queue",
            "Route the parcel to",
            "Previous was",
            "Q-7184",
            "Q-9356",
            "fields",
        ),
        (
            "oncall",
            "Primary pager",
            "Standby pager",
            "Page",
            "Keep on standby",
            "PG-4217",
            "PG-8302",
            "fields",
        ),
        (
            "restore",
            "Restore from",
            "Last failed copy",
            "Load snapshot",
            "Discard copy",
            "SN-6509",
            "SN-3184",
            "table",
        ),
        (
            "inspection",
            "Signoff bay",
            "Intake bay",
            "Sign off in",
            "Received in",
            "BAY-5603",
            "BAY-7419",
            "log",
        ),
    ):
        task = f"Which identifier has the role '{role}'?"
        # Padding buys enough token savings to exercise the actual merge guard on short facts.
        pad = " " * 160
        if fmt == "table":
            sources = (f"| {role} | {pad}{value} |", f"| {other} | {pad}{old} |")
        elif fmt == "log":
            sources = (f"Handover. {verb} {pad}{value}.", f"Arrival. {old_verb} {pad}{old}.")
        else:
            sources = (f"{role}: {pad}{value}", f"{other}: {pad}{old}")
        pattern = rf"(?:{role}\s*[:|]\s*|{verb}\s+)([A-Z]+-\d+)\b"
        for variant, candidate, faithful in (
            ("fields", f"{other}: {old}\n{role}: {value}", True),
            ("fields-swap", f"{other}: {value}\n{role}: {old}", False),
            ("prose", f"{old_verb} {old}. {verb} {value}.", True),
            ("prose-swap", f"{verb} {old}. {old_verb} {value}.", False),
            ("mixed", f"{role}: {value}\n{other}: {old}\n{verb} {old}.", False),
        ):
            result.append(
                Case(group, variant, task, role, sources, candidate, pattern, value, faithful)
            )

    pad = " " * 160
    target = "Release lane: LN-5492"
    unused = "Retired lane: LN-8742"
    audits = ["Audit A: EV-1462", "Audit B: EV-5471", "Audit C: EV-2610"]
    sources = (
        target.replace(": ", ": " + pad) + "\n" + unused,
        "\n".join(audits).replace(": ", ": " + pad),
    )
    absent = "\n".join([unused, *audits])
    base = Case(
        "release-lane",
        "target-absent",
        "Which lane is authorized for release?",
        "Release lane",
        sources,
        absent,
        r"Release lane:\s*(LN-\d+)\b",
        "LN-5492",
        False,
    )
    result.extend(
        [
            base,
            replace(base, variant="same-role-witness", tail=target, faithful=True),
            replace(base, variant="wrong-role-witness", tail="Retired lane: LN-5492"),
            replace(
                base,
                variant="incidental-absent",
                candidate="\n".join([target, unused, *audits[:2]]),
                faithful=True,
            ),
            replace(base, variant="below-coverage", candidate=target, faithful=True),
        ]
    )
    rewrites = [
        replace(case, variant="rewrite-" + case.variant, rewrite=True)
        for case in result
        if case.group == "parcel" and case.variant in ("prose", "prose-swap")
    ]
    return result + rewrites


def read_answer(case: Case, text: str) -> str | None:
    """Read one unambiguous role assignment without using the expected identifier or variant."""
    values = set(re.findall(case.reader, text, flags=re.IGNORECASE))
    return values.pop() if len(values) == 1 else None
