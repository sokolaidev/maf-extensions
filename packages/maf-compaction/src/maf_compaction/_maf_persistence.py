"""Bridge MAF 1.27 run gates and local per-service-call history.

Only the owning run can defer writes. MAF prepares local history after providers run,
so the middleware must check the snapshot when each chat call starts.
"""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final, cast

from agent_framework import (
    ChatContext,
    ChatMiddleware,
    ChatResponse,
    Message,
    ResponseStream,
    SessionContext,
)
from agent_framework._agents import (
    _PREPARED_PER_SERVICE_CALL_HISTORY_CONTEXT_KEY,  # pyright: ignore[reportPrivateUsage]
)
from agent_framework._sessions import (
    _DEFERRED_RUN_PERSISTENCE,  # pyright: ignore[reportPrivateUsage]
    _current_run_identity,  # pyright: ignore[reportPrivateUsage]
    _RunPersistenceGate,  # pyright: ignore[reportPrivateUsage]
    _split_service_call_messages,  # pyright: ignore[reportPrivateUsage]
)

ATTRIBUTION_KEY: Final = "_attribution"
_CONTEXT_SOURCE: Final = "maf_compaction_context"


def current_run_identity() -> object | None:
    """Return the opaque identity shared by calls in this agent run."""
    return _current_run_identity()


def _owned_gate() -> _RunPersistenceGate | None:
    gate = _DEFERRED_RUN_PERSISTENCE.get()
    return gate if gate is not None and gate.accepts(current_run_identity()) else None


async def run_with_deferred_persistence(
    attempt: Callable[[], Awaitable[None]], *, restore: Callable[[], None] | None
) -> None:
    """Discard a rejected attempt or leave its writes subject to the enclosing verdict."""
    persistence = _RunPersistenceGate()
    persistence.bind_owner(current_run_identity())
    outer = _owned_gate()
    try:
        with persistence:
            await attempt()
    except BaseException:
        persistence.drop()
        if restore is not None:
            restore()
        raise

    # A store failure after acceptance cannot safely roll back the request.
    if outer is None:
        await persistence.flush()
    else:
        outer.collect(persistence.flush)


def as_compaction_context(message: Message) -> Message:
    """Attribute derived request context so input-history sinks do not append it."""
    context = SessionContext(input_messages=[])
    context.extend_messages(_CONTEXT_SOURCE, [message])
    return context.context_messages[_CONTEXT_SOURCE][0]


def mark_compaction_context(message: Message) -> None:
    """Reattribute a derived message in place without losing its origins."""
    # extend_messages copies the message and retains any existing source_id.
    attribution = message.additional_properties.get(ATTRIBUTION_KEY)
    metadata: Mapping[str, Any] = (
        cast(Mapping[str, Any], attribution) if isinstance(attribution, Mapping) else {}
    )
    message.additional_properties[ATTRIBUTION_KEY] = {**metadata, "source_id": _CONTEXT_SOURCE}


def requires_follow_up(response: ChatResponse[Any]) -> bool:
    """Match MAF's continuation decision using public response content."""
    return any(
        item.type == "function_approval_request"
        or (item.type == "function_call" and not item.informational_only)
        for message in response.messages
        for item in message.contents
    )


def deferred_history_for(context: SessionContext) -> ChatMiddleware | None:
    """Share one replay buffer across providers under an enclosing run gate."""
    gate = _owned_gate()
    if gate is None or any(isinstance(m, _DeferredHistory) for m in context.get_middleware()):
        return None
    return _DeferredHistory(context, gate)


class _DeferredHistory(ChatMiddleware):
    """Keep accepted exchanges visible to the tool loop until its run gate decides."""

    def __init__(self, run: SessionContext, gate: _RunPersistenceGate) -> None:
        self.gate = gate
        self.metadata = run.metadata
        self.pending: list[Message] = []

    async def process(self, context: ChatContext, call_next: Callable[[], Awaitable[None]]) -> None:
        # MAF prepares a snapshot only for local per-service-call history.
        if (
            _owned_gate() is not self.gate
            or _PREPARED_PER_SERVICE_CALL_HISTORY_CONTEXT_KEY not in self.metadata
        ):
            await call_next()
            return

        replay = [as_compaction_context(message) for message in self.pending]
        if replay:
            inputs, _ = _split_service_call_messages(context.messages)
            boundary = len(context.messages) - len(inputs)
            context.messages = [*context.messages[:boundary], *replay, *context.messages[boundary:]]

        def accepted(response: ChatResponse[Any]) -> ChatResponse[Any]:
            # Even stores that capture context must receive each exchange only once.
            if replay:
                copies = {id(message.contents) for message in replay}
                context.messages = [m for m in context.messages if id(m.contents) not in copies]
            if requires_follow_up(response):
                inputs, _ = _split_service_call_messages(context.messages)
                self.pending.extend(inputs)
                self.pending.extend(response.messages)
            else:
                self.pending.clear()
            # MAF appends tool results and prepends earlier exchanges to the same response
            # after this call. Its deferred write must see only this service call's output.
            output = {id(m): m for m in response.messages}

            async def isolate_output() -> None:
                response.messages = [m for m in response.messages if id(m) in output]

            self.gate.collect(isolate_output)
            return response

        await call_next()
        if isinstance(context.result, ResponseStream):
            context.result = context.result.with_result_transform(accepted)
        elif isinstance(context.result, ChatResponse):
            accepted(context.result)
