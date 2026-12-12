"""Measure role preservation on the actual candidates of one compaction pass."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from time import perf_counter
from typing import Literal

from agent_framework import Message
from agent_framework._compaction import project_included_messages

from ._judge_policy import RecordRoleIdentity, RecordRolePolicy, RecordRoleRubric
from ._offload import off_loop
from ._record_diagnostics import RecordReduction
from ._record_role_cache import RecordRoleCache


@dataclass(frozen=True)
class RecordRoleCandidate:
    """The source bodies and replacement for one question in a judge batch."""

    sources: tuple[str, ...]
    candidate: str


@dataclass(frozen=True)
class RecordRoleBatch:
    """A shared host task and independent questions keyed by pass-local IDs."""

    task: str
    task_role: str | None
    candidates: Mapping[int, RecordRoleCandidate]
    rubric: RecordRoleRubric = field(default_factory=RecordRoleRubric)


@dataclass(frozen=True)
class RecordRoleVerdict:
    """A host adapter's selected answer and its probability."""

    label: Literal["faithful", "changed", "uncertain"]
    probability: float


def _token_count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


@dataclass(frozen=True)
class RecordRoleResponse:
    """Verdicts and batch token counts. Missing or invalid counts become ``None``."""

    verdicts: Mapping[int, RecordRoleVerdict]
    input_tokens: int | None = None
    output_tokens: int | None = None
    model_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "input_tokens", _token_count(self.input_tokens))
        object.__setattr__(self, "output_tokens", _token_count(self.output_tokens))
        if not isinstance(self.model_id, str) or not self.model_id.strip():
            object.__setattr__(self, "model_id", None)


type RecordRoleJudge = Callable[
    [RecordRoleBatch], Awaitable[Mapping[int, RecordRoleVerdict] | RecordRoleResponse]
]
type _Decision = Literal["accept", "refuse", "undecided"]


async def timed_decision[T](call: Callable[[], Awaitable[T]], seconds: float) -> T:
    """Apply a cooperative per-request deadline while preserving caller cancellation."""

    async def invoke() -> T:
        return await call()

    owner = asyncio.current_task()
    cancellations = owner.cancelling() if owner is not None else 0
    request = None
    deadline = asyncio.timeout(seconds)
    try:
        try:
            async with deadline:
                request = asyncio.create_task(invoke())
                response = await request
        finally:
            if (owner is not None and owner.cancelling() > cancellations) or (
                request is not None and request.cancelling() and not deadline.expired()
            ):
                raise asyncio.CancelledError
    except Exception as exc:
        if deadline.expired():
            raise TimeoutError from exc
        raise
    if deadline.expired():
        raise TimeoutError
    return response


@dataclass(frozen=True)
class RecordRoleObservation:
    """A candidate's actual strategy outcome and the independently measured role decision.

    For candidates passed to the judge, ``candidate_id`` is the index of their first observation.
    """

    operation: RecordReduction
    strategy_outcome: str
    route: Literal["guard", "structured", "judge", "cache"]
    decision: _Decision
    reason: str
    probability: float | None = None
    candidate_id: int | None = None
    binding: str | None = None
    model_id: str | None = None


@dataclass(frozen=True)
class RecordRoleRequest:
    """The questions, elapsed time and available usage of one attempted decision request."""

    candidate_ids: tuple[int, ...]
    seconds: float
    input_tokens: int | None
    output_tokens: int | None
    model_id: str | None = None
    stage: Literal["relevance", "prose", "fields"] | None = None
    label: str | None = None
    probability: float | None = None
    error: str | None = None


@dataclass(frozen=True)
class RecordRoleReport:
    """Results from one pass, including actual adapter requests and elapsed judge time."""

    changed: bool
    observations: tuple[RecordRoleObservation, ...]
    request_details: tuple[RecordRoleRequest, ...]
    policy: RecordRolePolicy = field(default_factory=RecordRolePolicy)

    @property
    def batch_sizes(self) -> tuple[int, ...]:
        """Number of unique questions asked in each decision request."""
        return tuple(len(request.candidate_ids) for request in self.request_details)

    @property
    def judge_seconds(self) -> float:
        """Total elapsed time spent waiting for decision requests."""
        return sum(request.seconds for request in self.request_details)

    @property
    def requests(self) -> int:
        """Number of decision adapter calls issued by this pass."""
        return len(self.request_details)


def _fields(records: tuple[str, ...]) -> dict[str, str] | None:
    fields: dict[str, str] = {}
    for record in records:
        for line in record.splitlines():
            if not line.strip():
                continue
            label, _, value = line.partition(":")
            label = " ".join(label.split()).casefold()
            value = value.strip()
            if (
                not label
                or label in fields
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", value)
            ):
                return None
            fields[label] = value
    return fields


def _user_assignment(message: Message | None, role: str) -> str | None:
    if message is None or message.role != "user" or len(message.contents) != 1:
        return None
    content = message.contents[0]
    if content.type != "text" or not content.text or len(content.text) > 1024:
        return None
    fields = _fields((content.text,))
    return fields[role] if fields and fields.keys() == {role} else None


def _witness_survives(messages: list[Message], original: Message, role: str, value: str) -> bool:
    projected = project_included_messages(messages)
    if not projected or projected[-1] is not original or _user_assignment(original, role) != value:
        return False
    for message in projected[:-1]:
        for content in message.contents:
            # Opaque survivors cannot rule out a competing assignment.
            if content.type != "text":
                return False
            text = content.text or ""
            if role in " ".join(text.split()).casefold():
                # A mention outside a matching field may qualify or contradict the assignment.
                other_lines = (
                    line for line in text.splitlines() if _fields((line,)) != {role: value}
                )
                if role in " ".join(" ".join(other_lines).split()).casefold():
                    return False
    return True


def _compare(
    item: RecordRoleCandidate, role: str, witness: str | None
) -> Literal["match", "conflict", "witness"] | None:
    sources = _fields(item.sources)
    if not sources or role not in sources:
        return None
    candidate = _fields((item.candidate,))
    if not candidate:
        return None
    if candidate == sources:
        return "match"
    if witness == sources[role] and candidate == {k: v for k, v in sources.items() if k != role}:
        return "witness"
    if (
        candidate.keys() == sources.keys()
        and candidate[role] != sources[role]
        and sorted(candidate.values()) == sorted(sources.values())
    ):
        return "conflict"
    return None


class RecordRolePass:
    """Collect unique unresolved candidates within the host's per-pass request budget."""

    def __init__(
        self,
        task: str,
        task_role: str | None,
        max_requests: int,
        batch_size: int,
        max_text_bytes: int,
        *,
        policy: RecordRolePolicy | None = None,
        identity: RecordRoleIdentity | None = None,
        cache: RecordRoleCache | None = None,
        closing_user: Message | None = None,
        preserve_cached_verdicts: bool = False,
    ) -> None:
        if type(max_requests) is not int or max_requests < 0:
            raise ValueError("max_requests must be a non-negative integer")
        if type(batch_size) is not int or batch_size < 1:
            raise ValueError("batch_size must be a positive integer")
        if type(max_text_bytes) is not int or max_text_bytes < 1:
            raise ValueError("max_text_bytes must be a positive integer")
        self.task = task
        self.policy = policy if policy is not None else RecordRolePolicy()
        self.identity = identity
        self.cache = cache if cache is not None else RecordRoleCache()
        self.generation = (
            self.cache.advance()
            if preserve_cached_verdicts
            else self.cache.begin(identity, self.policy)
        )
        self.bindings: dict[int, str] = {}
        self.sealed = False
        self.task_role = task_role
        self.role = " ".join((task_role or "").split()).casefold()
        self.closing_user = closing_user
        self.witness = _user_assignment(closing_user, self.role)
        self.witness_positions: list[int] = []
        self.max_requests = max_requests
        self.batch_size = batch_size
        self.max_text_bytes = max_text_bytes
        self.context_bytes = len(task.encode()) + len((task_role or "").encode())
        self.used_bytes = 0
        self.batches: list[dict[int, RecordRoleCandidate]] = []
        self.seen: dict[tuple[RecordReduction, RecordRoleCandidate], int] = {}
        self.positions: dict[int, list[int]] = {}
        self.rows: list[RecordRoleObservation] = []

    def observe(
        self, operation: RecordReduction, outcome: str, bodies: list[str], text: str
    ) -> None:
        if self.sealed or not self.cache.current(self.generation):
            return
        if outcome != "accepted":
            self.rows.append(RecordRoleObservation(operation, outcome, "guard", "refuse", outcome))
            return
        item = RecordRoleCandidate(tuple(bodies), text)
        reason = _compare(item, self.role, self.witness) if self.role else None
        if reason is not None:
            decision: _Decision
            if reason == "witness":
                self.witness_positions.append(len(self.rows))
                decision = "undecided"
            else:
                decision = "accept" if reason == "match" else "refuse"
            self.rows.append(
                RecordRoleObservation(operation, outcome, "structured", decision, reason)
            )
            return
        position = len(self.rows)
        binding = (
            self.cache.binding(operation, self.task, self.task_role, item.sources, text)
            if self.identity is not None
            else None
        )
        if (
            self.task.strip()
            and binding is not None
            and (saved := self.cache.get(binding)) is not None
            and saved[1] >= self.policy.min_probability
        ):
            label, probability = saved
            self.rows.append(
                RecordRoleObservation(
                    operation,
                    outcome,
                    "cache",
                    "accept" if label == "faithful" else "refuse",
                    label,
                    probability,
                    binding=binding,
                    model_id=self.identity.model_id if self.identity is not None else None,
                )
            )
            return
        queued = self._enqueue(operation, item, position) if self.task.strip() else "missing_task"
        if binding is not None:
            self.bindings[position] = binding
        self.rows.append(
            RecordRoleObservation(operation, outcome, "judge", "undecided", queued, binding=binding)
        )

    def _enqueue(self, operation: RecordReduction, item: RecordRoleCandidate, position: int) -> str:
        known = self.seen.get((operation, item))
        if known is not None:
            self.positions[known].append(position)
            return "pending"
        if not self.max_requests or (
            len(self.batches) == self.max_requests and len(self.batches[-1]) == self.batch_size
        ):
            return "request_budget"
        size = len(item.candidate.encode()) + sum(len(body.encode()) for body in item.sources)
        if self.context_bytes + size > self.max_text_bytes:
            return "oversize"
        if (
            not self.batches
            or len(self.batches[-1]) == self.batch_size
            or self.used_bytes + size > self.max_text_bytes
        ):
            if len(self.batches) == self.max_requests:
                return "request_budget"
            self.batches.append({})
            self.used_bytes = self.context_bytes
        self.batches[-1][position] = item
        self.seen[(operation, item)] = position
        self.positions[position] = [position]
        self.used_bytes += size
        return "pending"

    async def finish(
        self, changed: bool, judge: RecordRoleJudge, *, messages: list[Message] | None = None
    ) -> RecordRoleReport:
        return await self.finish_with(changed, lambda: self._score_batches(judge), messages)

    async def finish_with(
        self,
        changed: bool,
        score: Callable[[], Awaitable[list[RecordRoleRequest]]],
        messages: list[Message] | None,
    ) -> RecordRoleReport:
        self.sealed = True
        try:
            await self._confirm_witness(messages)
            requests = await score()
            if not self.cache.current(self.generation):
                self.rows = [
                    replace(row, decision="undecided", reason="stale")
                    if row.route in ("judge", "cache")
                    else row
                    for row in self.rows
                ]
            return RecordRoleReport(changed, tuple(self.rows), tuple(requests), self.policy)
        except BaseException:
            self.cache.cancel(self.generation)
            raise
        finally:
            self.sealed = False

    async def _confirm_witness(self, messages: list[Message] | None) -> None:
        if self.witness_positions and self.closing_user is not None and self.witness is not None:
            confirmed = messages is not None and await off_loop(
                _witness_survives, messages, self.closing_user, self.role, self.witness
            )
            for position in self.witness_positions:
                self.rows[position] = replace(
                    self.rows[position],
                    decision="accept" if confirmed else "undecided",
                    reason="surviving_user_field" if confirmed else "unconfirmed_user_field",
                )

    async def _score_batches(self, judge: RecordRoleJudge) -> list[RecordRoleRequest]:
        requests: list[RecordRoleRequest] = []
        for items in self.batches:
            if not self.cache.current(self.generation):
                break
            start = perf_counter()
            answers: Mapping[int, RecordRoleVerdict] = {}
            input_tokens = output_tokens = None
            model_id = None
            reason = "malformed"
            batch = RecordRoleBatch(self.task, self.task_role, items.copy(), self.policy.rubric)
            try:
                response = await timed_decision(
                    lambda batch=batch: judge(batch), self.policy.timeout_seconds
                )
                if isinstance(response, RecordRoleResponse):
                    input_tokens, output_tokens = response.input_tokens, response.output_tokens
                    model_id = response.model_id
                    replies = response.verdicts
                else:
                    replies = response
                if isinstance(replies, Mapping) and all(  # pyright: ignore[reportUnnecessaryIsInstance]
                    type(key) is int and key in items for key in replies
                ):
                    answers = dict(replies)
            except TimeoutError:
                reason = "timeout"
            except Exception:
                reason = "unavailable"
            requests.append(
                RecordRoleRequest(
                    tuple(items), perf_counter() - start, input_tokens, output_tokens, model_id
                )
            )
            for key in items:
                verdict = answers.get(key)
                decision: _Decision = "undecided"
                status, probability = reason, None
                if (
                    isinstance(verdict, RecordRoleVerdict)
                    and verdict.label in ("faithful", "changed", "uncertain")
                    and type(verdict.probability) in (int, float)
                    and 0 <= verdict.probability <= 1
                ):
                    probability = verdict.probability
                    status = (
                        verdict.label if probability >= self.policy.min_probability else "uncertain"
                    )
                    if status == "faithful":
                        decision = "accept"
                    elif status == "changed":
                        decision = "refuse"
                if self.identity is not None and model_id != self.identity.model_id and answers:
                    decision, status = "undecided", "model_mismatch"
                if not self.cache.current(self.generation):
                    decision, status = "undecided", "stale"
                binding = self.bindings.get(key)
                if (
                    binding is not None
                    and status in ("faithful", "changed")
                    and probability is not None
                ):
                    self.cache.put(
                        self.generation,
                        binding,
                        ("faithful" if status == "faithful" else "changed", probability),
                    )
                for position in self.positions[key]:
                    self.rows[position] = replace(
                        self.rows[position],
                        decision=decision,
                        reason=status,
                        probability=probability,
                        candidate_id=key,
                        model_id=model_id,
                    )
        return requests
