"""Bound, session-local reuse of completed observational record judgments."""

from __future__ import annotations

import json
from collections import OrderedDict
from dataclasses import asdict
from hashlib import sha256
from typing import Any, Literal, cast

from ._judge_policy import RecordRoleIdentity, RecordRolePolicy

_MAX_VERDICTS = 128
_STATE_KEY = "record_role_verdicts"
type _Answer = tuple[Literal["faithful", "changed"], float]


def _digest(value: object) -> str:
    return sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _is_digest(value: object) -> bool:
    return (
        isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)
    )


class RecordRoleCache:
    """Keep only completed, model-confirmed verdicts; pending work never survives restore."""

    def __init__(self) -> None:
        self.generation = 0
        self.identity: RecordRoleIdentity | None = None
        self.policy: str | None = None
        self.entries: OrderedDict[str, _Answer] = OrderedDict()

    def begin(self, identity: RecordRoleIdentity | None, policy: RecordRolePolicy) -> int:
        signature = _digest(asdict(policy))
        if identity is None or identity != self.identity or signature != self.policy:
            self.entries.clear()
        self.identity = identity
        self.policy = signature if identity is not None else None
        return self.advance()

    def advance(self) -> int:
        """Invalidate in-flight work while retaining completed verdicts."""
        self.generation += 1
        return self.generation

    def current(self, generation: int) -> bool:
        return generation == self.generation

    def cancel(self, generation: int) -> None:
        if self.current(generation):
            self.generation += 1

    def binding(
        self,
        operation: str,
        task: str,
        role: str | None,
        sources: tuple[str, ...],
        candidate: str,
    ) -> str | None:
        if self.identity is None:
            return None
        return _digest(
            [1, asdict(self.identity), self.policy, operation, task, role, sources, candidate]
        )

    def get(self, binding: str) -> _Answer | None:
        return self.entries.get(binding)

    def put(self, generation: int, binding: str, answer: _Answer) -> None:
        if self.current(generation):
            self.entries[binding] = answer
            self.entries.move_to_end(binding)
            while len(self.entries) > _MAX_VERDICTS:
                self.entries.popitem(last=False)

    def session_state(self) -> dict[str, Any]:
        if self.identity is None:
            return {}
        return {
            _STATE_KEY: {
                "version": 1,
                "identity": asdict(self.identity),
                "policy": self.policy,
                "entries": [
                    [key, label, probability] for key, (label, probability) in self.entries.items()
                ],
            }
        }

    def restore(self, state: dict[str, Any]) -> None:
        self.generation += 1
        self.identity = None
        self.policy = None
        self.entries.clear()
        raw = state.get(_STATE_KEY)
        if not isinstance(raw, dict):
            return
        data = cast(dict[str, Any], raw)
        if type(data.get("version")) is not int or data["version"] != 1:
            return
        raw_identity = data.get("identity")
        policy = data.get("policy")
        raw_entries = data.get("entries")
        if (
            not isinstance(raw_identity, dict)
            or not isinstance(policy, str)
            or not _is_digest(policy)
            or not isinstance(raw_entries, list)
        ):
            return
        identity = cast(dict[str, Any], raw_identity)
        entries = cast(list[object], raw_entries)
        if len(entries) > _MAX_VERDICTS:
            return
        model, configuration = identity.get("model_id"), identity.get("configuration_id")
        if not isinstance(model, str) or not isinstance(configuration, str):
            return
        try:
            restored = RecordRoleIdentity(model, configuration)
        except ValueError:
            return
        valid: OrderedDict[str, _Answer] = OrderedDict()
        for raw_entry in entries:
            if not isinstance(raw_entry, list):
                return
            entry = cast(list[object], raw_entry)
            if len(entry) != 3:
                return
            key, label, probability = entry
            if (
                not isinstance(key, str)
                or not _is_digest(key)
                or label not in ("faithful", "changed")
                or not isinstance(probability, (int, float))
                or isinstance(probability, bool)
                or not 0 <= probability <= 1
                or key in valid
            ):
                return
            valid[key] = ("faithful" if label == "faithful" else "changed", probability)
        self.identity = restored
        self.policy = policy
        self.entries = valid
