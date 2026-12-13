"""Place compaction middleware inside per-service-call history persistence."""

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, cast

from agent_framework import (
    AgentSession,
    ChatContext,
    ChatMiddleware,
    ChatResponse,
    ContextProvider,
    Message,
    ResponseStream,
    SessionContext,
)
from agent_framework._agents import (
    _PREPARED_PER_SERVICE_CALL_HISTORY_CONTEXT_KEY,  # pyright: ignore[reportPrivateUsage]
)
from agent_framework._sessions import (
    _CURRENT_RUN_IDENTITY,  # pyright: ignore[reportPrivateUsage]
    _DEFERRED_RUN_PERSISTENCE,  # pyright: ignore[reportPrivateUsage]
    _response_contains_follow_up_request,  # pyright: ignore[reportPrivateUsage]
    _RunPersistenceGate,  # pyright: ignore[reportPrivateUsage]
    _split_service_call_messages,  # pyright: ignore[reportPrivateUsage]
)

from ._request import as_compaction_context, attribute_compaction_context, inherit_strategy_settings


class _DeferredHistory(ChatMiddleware):
    """Keep accepted exchanges visible to the tool loop until its run gate decides."""

    def __init__(self, run: SessionContext, gate: _RunPersistenceGate) -> None:
        self.gate = gate
        self.metadata = run.metadata
        self.pending: list[Message] = []

    async def process(self, context: ChatContext, call_next: Callable[[], Awaitable[None]]) -> None:
        # MAF prepares a snapshot only for local per-service-call history.
        if (
            _DEFERRED_RUN_PERSISTENCE.get() is not self.gate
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
            if _response_contains_follow_up_request(response):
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
            context.result = context.result.with_result_hook(accepted)
        elif isinstance(context.result, ChatResponse):
            accepted(context.result)


class _CompactionContextMiddleware(ChatMiddleware):
    async def process(self, context: ChatContext, call_next: Callable[[], Awaitable[None]]) -> None:
        strategy = context.kwargs.get(
            "compaction_strategy", getattr(context.client, "compaction_strategy", None)
        )
        if strategy is not None:

            async def compact(messages: list[Message]) -> bool:
                original_contents = {id(message.contents): message.contents for message in messages}
                try:
                    return await cast(Callable[[list[Message]], Awaitable[bool]], strategy)(
                        messages
                    )
                finally:
                    attribute_compaction_context(messages, original_contents)

            inherit_strategy_settings(compact, strategy)
            context.kwargs = {**context.kwargs, "compaction_strategy": compact}
        await call_next()


class CompactionMiddlewareProvider(ContextProvider):
    """Run recall and request observers after history loading, before persistence.

    Install this provider on the agent instead of installing its chat middleware
    directly. Recall retries then reuse one loaded request and persist only the
    accepted response. Under a run gate, later local calls can see accepted exchanges
    before the gate releases their writes. Middleware order is preserved.
    """

    def __init__(
        self,
        middleware: Sequence[ChatMiddleware],
        *,
        source_id: str = "maf_compaction_middleware",
    ) -> None:
        super().__init__(source_id)
        self.middleware = list(middleware)

    async def before_run(
        self,
        *,
        agent: Any,
        session: AgentSession,
        context: SessionContext,
        state: dict[str, Any],
    ) -> None:
        middleware = [*self.middleware, _CompactionContextMiddleware()]
        # A gate opened later around one chat call flushes before the next history load.
        gate = _DEFERRED_RUN_PERSISTENCE.get()
        if (
            gate is not None
            and gate.accepts(_CURRENT_RUN_IDENTITY.get())
            and not any(isinstance(m, _DeferredHistory) for m in context.get_middleware())
        ):
            middleware.insert(0, _DeferredHistory(context, gate))
        context.extend_middleware(self.source_id, middleware)
