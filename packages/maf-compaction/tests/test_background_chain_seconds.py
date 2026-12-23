"""#3431: background workers admit under background_chain_seconds, not the foreground's."""

# pyright: reportPrivateUsage=false

import asyncio
import logging
import math

import pytest
from test_background_record_merges import prepared, running, tool_reply
from test_record_budget import _size, _Summarizer
from test_summarizer_records import _history, _record_of, _stopped

from maf_compaction import SameAs, observe_record_merges
from maf_compaction import _composed as composed_module
from maf_compaction._composed import _RecordMergeWork

pytestmark = pytest.mark.anyio

_REQUEST_SECONDS = 0.1
_SHORT = 0.05
_LONG = 10.0
_BATCH_TOKENS = 650


class _Slow(_Summarizer):
    async def get_response(self, messages, **kwargs):
        await asyncio.sleep(_REQUEST_SECONDS)
        return await super().get_response(messages, **kwargs)


class _Held(_Summarizer):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def get_response(self, messages, **kwargs):
        self.started.set()
        await self.release.wait()
        return await super().get_response(messages, **kwargs)


def _stored_work(model, **settings):
    messages = _history()
    strategy = _stopped(model, budget=_size(messages) + 60, **settings)
    strategy.user_turns.max_summary_input_tokens = _BATCH_TOKENS
    work = _RecordMergeWork()
    work.bind(strategy, None)
    return strategy, work, messages


@pytest.mark.parametrize(
    ("chain", "background", "several"),
    [
        (_SHORT, _LONG, True),
        (_LONG, _SHORT, False),
        (_SHORT, SameAs.CHAIN_SECONDS, False),
        (_LONG, SameAs.CHAIN_SECONDS, True),
    ],
)
async def test_the_stored_passs_worker_admits_under_background_chain_seconds(
    chain, background, several
):
    model = _Slow(rewrite=_record_of)
    strategy, work, messages = _stored_work(
        model, chain_seconds=chain, background_chain_seconds=background
    )
    await strategy(messages)
    await work.start_stored()
    await running(work)
    assert (len(model.requests) > 1) == several, len(model.requests)
    await work.close()


@pytest.mark.parametrize(
    ("chain", "background", "stopped"),
    [(None, 1.0, True), (1.0, None, False), (1.0, SameAs.CHAIN_SECONDS, True)],
)
async def test_a_tool_rounds_worker_admits_under_background_chain_seconds(
    chain, background, stopped, caplog, monkeypatch
):
    events = []
    with observe_record_merges(lambda phase, event, details: events.append((phase, event))):
        strategy, work, _ = await prepared()
    strategy.chain_seconds = chain
    strategy.background_chain_seconds = background
    clock = iter([0.0])
    monkeypatch.setattr(composed_module, "monotonic", lambda: next(clock, 2.0))
    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        await work.start(tool_reply())
        await running(work)
    assert (("background", "deadline") in events) == stopped
    await work.close()


async def test_a_sending_pass_stops_the_stored_passs_worker_starting_requests():
    """It waits for the request in flight; the rest is its own chain's, under chain_seconds."""
    model = _Held(rewrite=_record_of)
    strategy, work, messages = _stored_work(model, background_chain_seconds=None)
    await strategy(messages)
    await work.start_stored()
    await model.started.wait()
    applying = asyncio.create_task(work.apply_ready(messages))
    await asyncio.sleep(0)
    model.release.set()
    await applying
    assert len(model.requests) == 1
    assert work._task is None
    await work.close()


@pytest.mark.parametrize("seconds", [0, -1.0, math.inf, math.nan, True, "chain_seconds"])
def test_background_chain_seconds_must_be_positive_and_finite(seconds):
    with pytest.raises(ValueError, match="background_chain_seconds"):
        _stopped(_Summarizer(), budget=1000, background_chain_seconds=seconds)


def test_background_chain_seconds_leaves_the_configuration_fingerprint_as_it_was():
    """It decides which answers a worker prepares, so a view persisted before it still binds."""
    fingerprints = {
        _stopped(
            _Summarizer(), budget=1000, background_chain_seconds=seconds
        ).configuration_fingerprint()
        for seconds in (SameAs.CHAIN_SECONDS, _LONG, None)
    }
    assert len(fingerprints) == 1
    assert None not in fingerprints
