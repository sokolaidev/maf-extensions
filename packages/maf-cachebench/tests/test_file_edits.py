"""The file-editing preset, its current-value check and the superseded-resource rows (#3031)."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from agent_framework import (
    CharacterEstimatorTokenizer,
    ChatResponse,
    Content,
    FileAccessProvider,
    Message,
    UsageDetails,
)
from maf_compaction import (
    MAF_FILE_ACCESS_TOOLS,
    SupersededResourceCompactionStrategy,
    maf_file_access_succeeded,
)
from test_live import StubChatClient, _probed, _record

from maf_cachebench import (
    FILE_EDITS_PRESET,
    SCHEMA_VERSION,
    STRATEGY_BUILDERS,
    TRANSCRIPT_PRESETS,
    CompactionOptions,
    FileVerdict,
    ProviderRuntime,
    SeedRecord,
    StrategyOptions,
    build_file_edit_scenario,
    build_live_scenario,
    build_preset,
    build_strategy,
    run_live,
    score_file_answer,
)
from maf_cachebench._cli_selection import standalone_strategy_names
from maf_cachebench._configuration import ResourceToolSet, add_compaction_arguments
from maf_cachebench._diagnostics import COUNTER_LABELS, counters
from maf_cachebench._file_edits import (
    _PLAN,
    FileWorkspace,
    _arguments,
    _Planted,
    build_live_file_scenario,
)
from maf_cachebench._live import _strategy_notes
from maf_cachebench._live_cli import _LEGEND, _aggregate, _flags, _workload_settings
from maf_cachebench._live_cli import build_parser as _live_parser
from maf_cachebench._metrics import serialize_message
from maf_cachebench._recall_cli import (
    FileProbe,
    Scenario,
    _render_files,
    _replay,
    build_parser,
)

pytestmark = pytest.mark.anyio

TOKENIZER = CharacterEstimatorTokenizer()
FILE_TOOLS = {
    FileAccessProvider.READ_TOOL_NAME,
    FileAccessProvider.READ_LINES_TOOL_NAME,
    FileAccessProvider.WRITE_TOOL_NAME,
    FileAccessProvider.REPLACE_TOOL_NAME,
    FileAccessProvider.REPLACE_LINES_TOOL_NAME,
}


class _Summarizer:
    async def get_response(self, messages: Any, **kwargs: Any) -> ChatResponse:
        return ChatResponse(messages=[Message(role="assistant", contents=["summary"])])


def _options(**compaction: Any) -> StrategyOptions:
    return StrategyOptions(
        tokenizer=TOKENIZER,
        max_context_window_tokens=8_000,
        max_output_tokens=1_000,
        summarizer=_Summarizer(),
        compaction=CompactionOptions(**compaction),
    )


def _calls(messages: list[Message]) -> list[tuple[str, dict[str, Any]]]:
    return [
        (content.name or "", json.loads(str(content.arguments)))
        for message in messages
        for content in message.contents
        if content.type == "function_call"
    ]


def _history(salt: str = "cell") -> list[Message]:
    transcript = build_preset(FILE_EDITS_PRESET, salt=salt, tokenizer=TOKENIZER)
    return [
        transcript.system,
        *(message for turn in transcript.turns for message in (*turn.request, *turn.reply)),
    ]


def test_the_files_preset_is_deterministic_and_uses_the_file_tools() -> None:
    transcript = build_preset(FILE_EDITS_PRESET, salt="cell")
    assert len(transcript.turns) == TRANSCRIPT_PRESETS[FILE_EDITS_PRESET].turns
    first, second = _history(), _history()
    assert [m.to_dict() for m in first] == [m.to_dict() for m in second]
    assert [m.to_dict() for m in _history("other")] != [m.to_dict() for m in first]
    calls = _calls(first)
    assert {name for name, _ in calls} == FILE_TOOLS
    assert all("file_name" in arguments for _, arguments in calls)
    assert transcript.turns[-1].reply == ()


def test_every_file_goes_stale_at_known_points() -> None:
    scenario = build_file_edit_scenario(salt="cell")
    rendered = "\n".join(serialize_message(message) for message in _history())
    for fact in scenario.facts:
        assert fact.current in rendered
        assert all(value in rendered for value in fact.stale)
    question = scenario.transcript.turns[-1].request[0].text
    assert all(fact.file_name in question for fact in scenario.facts)


def test_the_check_scores_stale_apart_from_missing() -> None:
    facts = build_file_edit_scenario(salt="cell").facts
    first, second, third = facts
    answer = f"{first.file_name}: {first.current}\n{second.file_name}: {second.stale[0]}\n"
    score = score_file_answer(answer, facts, final_prompt=first.current)
    assert [outcome.verdict for outcome in score.outcomes] == [
        FileVerdict.CURRENT,
        FileVerdict.STALE,
        FileVerdict.MISSING,
    ]
    assert score.count(FileVerdict.STALE) == 1 and score.count(FileVerdict.MISSING) == 1
    assert score.outcomes[0].current_in_prompt and not score.outcomes[1].current_in_prompt
    assert score.correctness == pytest.approx(1 / 3)
    # The body the failed write sent is a stale value, and current wins beside a stale one.
    failed = score_file_answer(third.stale[-1], facts, final_prompt="")
    assert failed.outcomes[2].verdict is FileVerdict.STALE
    both = score_file_answer(f"{third.stale[0]} then {third.current}", facts, final_prompt="")
    assert both.outcomes[2].verdict is FileVerdict.CURRENT


async def test_the_standalone_row_shortens_the_preset_and_keeps_every_current_copy() -> None:
    assert "superseded_resource" in STRATEGY_BUILDERS
    assert "superseded_resource" in standalone_strategy_names()
    strategy = build_strategy("superseded_resource", _options())
    history = _history()
    assert await strategy(history)  # type: ignore[misc]
    counts = counters(strategy, None)
    assert counts["resource_results_shortened"] > 0
    assert counts["resource_arguments_shortened"] > 0
    assert counts["resource_chars_reclaimed"] > 0
    rendered = "\n".join(serialize_message(message) for message in history)
    for fact in build_file_edit_scenario(salt="cell").facts:
        assert fact.current in rendered
    assert not await strategy(history)  # type: ignore[misc]


async def test_the_recall_cli_replays_the_files_scenario_offline() -> None:
    args = build_parser().parse_args(["azure", "--scenario", Scenario.FILES.value])
    assert args.scenario == Scenario.FILES
    strategy = build_strategy("superseded_resource", _options())
    scenario = build_file_edit_scenario(salt="cell")
    history, projected = await _replay(scenario.transcript, strategy, TOKENIZER)
    assert len(projected) == len(history)
    prompt = "\n".join(serialize_message(message) for message in projected)
    answer = "\n".join(f"{fact.file_name}: {fact.current}" for fact in scenario.facts)
    score = score_file_answer(answer, scenario.facts, prompt)
    assert all(outcome.current_in_prompt for outcome in score.outcomes)
    probe = FileProbe(score, len(projected), len(history), 1, 2, 30)
    table = _render_files([("superseded_resource", 1, probe)], show_answers=False)
    assert "superseded_resource" in table and "stale" in table


def test_resource_tools_is_a_validated_compaction_option() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    add_compaction_arguments(parser)
    args = parser.parse_args(["--resource-tools", ResourceToolSet.MAF_FILE_ACCESS.value])
    assert args.resource_tools == ResourceToolSet.MAF_FILE_ACCESS
    assert CompactionOptions().resource_tools == ResourceToolSet.NONE
    with pytest.raises(ValueError, match="resource_tools"):
        CompactionOptions(resource_tools="bogus")


def test_the_switch_turns_the_stage_on_for_the_composed_row_only() -> None:
    off = build_strategy("tool_and_user_summary_anchored", _options())
    on = build_strategy(
        "tool_and_user_summary_anchored",
        _options(resource_tools=ResourceToolSet.MAF_FILE_ACCESS.value),
    )
    assert off._superseded is None  # type: ignore[union-attr]
    assert on._superseded is not None  # type: ignore[union-attr]
    assert on._superseded.succeeded is not None  # type: ignore[union-attr]
    assert off.configuration_fingerprint() != on.configuration_fingerprint()  # type: ignore[union-attr]
    plain = build_strategy("tool_and_user_summary_anchored", _options())
    assert off.configuration_fingerprint() == plain.configuration_fingerprint()  # type: ignore[union-attr]


async def test_the_counts_reach_the_flags_the_record_and_the_legend() -> None:
    strategy = build_strategy("superseded_resource", _options())
    await strategy(_history())  # type: ignore[misc]
    notes = _strategy_notes(strategy)
    results = strategy.resource_results_shortened  # type: ignore[union-attr]
    assert f"RESSHORT:{results}" in notes
    assert any(note.startswith("ARGSHORT:") for note in notes)
    assert any(note.startswith("RESCHARS:") for note in notes)
    assert {"RESSHORT", "ARGSHORT", "RESCHARS"} <= set(COUNTER_LABELS.values())
    assert all(
        any(f"{label}:<n>" in line for line in _LEGEND)
        for label in ("RESSHORT", "ARGSHORT", "RESCHARS")
    )
    assert SCHEMA_VERSION == 28


async def test_seed_records_carry_the_counts_and_older_ones_read_zero() -> None:
    outcome, scenario = await _probed(
        StubChatClient(usage=UsageDetails(input_token_count=1)), repeats=1
    )
    record = _record(
        replace(
            outcome,
            resource_results_shortened=4,
            resource_arguments_shortened=2,
            resource_chars_reclaimed=900,
        ),
        scenario,
        strategy="superseded_resource",
    )
    restored = SeedRecord.from_dict(record.to_dict())
    assert (
        restored.resource_results_shortened,
        restored.resource_arguments_shortened,
        restored.resource_chars_reclaimed,
    ) == (4, 2, 900)
    older = record.to_dict()
    older["schema"] = 27
    for name in (
        "resource_results_shortened",
        "resource_arguments_shortened",
        "resource_chars_reclaimed",
    ):
        del older[name]
    assert SeedRecord.from_dict(older).resource_results_shortened == 0


async def test_run_live_reads_the_counts_off_the_strategy(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Counted(SupersededResourceCompactionStrategy):
        @property
        def resource_results_shortened(self) -> int:
            return 5

    counted = _Counted(MAF_FILE_ACCESS_TOOLS)
    monkeypatch.setattr("maf_cachebench._live.build_strategy", lambda name, options: counted)
    outcome = await run_live(
        ProviderRuntime(client=StubChatClient(), model="stub"),
        strategy_name="superseded_resource",
        options=_options(),
        scenario=build_live_scenario(salt="res", filler_turns=2, filler_tokens=50, tool_turns=2),
    )
    assert outcome.resource_results_shortened == 5
    assert "RESSHORT:5" in outcome.strategy_notes


class _FileModel(StubChatClient):
    """Makes each pinned file call with the script's own arguments, and answers the question.

    The closing answer gives the first file its current value, the second a stale one and the
    third nothing, so each verdict is counted once per probe repeat.
    """

    def __init__(self, arguments: list[dict[str, Any]], answer: str) -> None:
        super().__init__(obey_tool_choice=True)
        self.arguments = list(arguments)
        self.answer = answer

    def _inner_get_response(
        self, *, messages: Any, stream: bool, options: Any, **kwargs: Any
    ) -> Any:
        index = len(self.seen)
        self.seen.append(len(messages))
        choice = options.get("tool_choice")
        pinned = choice.get("required_function_name") if isinstance(choice, dict) else None
        last = messages[-1]
        asked = last.role == "user" and "Final question" in (last.text or "")

        async def _go() -> ChatResponse:
            if pinned:
                contents: list[Any] = [
                    Content.from_function_call(
                        call_id=f"call_{index}",
                        name=pinned,
                        arguments=json.dumps(self.arguments.pop(0)),
                    )
                ]
            else:
                contents = [self.answer if asked else f"Done #{index}."]
            return ChatResponse(
                messages=Message(role="assistant", contents=contents),
                usage_details=UsageDetails(input_token_count=100, cache_read_input_token_count=0),
            )

        return _go()


async def test_a_live_files_cell_edits_the_workspace_and_scores_each_file() -> None:
    scenario = build_live_file_scenario(salt="live", body_tokens=200)
    planted = _Planted.plant("live", 200)
    arguments = [_arguments(planted, op, index, version) for op, index, version in _PLAN]
    first, second, _third = scenario.file_facts
    model = _FileModel(
        arguments, f"{first.file_name}: {first.current}\n{second.file_name}: {second.stale[0]}"
    )
    outcome = await run_live(
        ProviderRuntime(client=model, model="stub"),
        strategy_name="superseded_resource",
        options=_options(),
        scenario=scenario,
        probe_repeats=2,
    )
    assert outcome.error is None
    assert not model.arguments, "every scripted file call was made"
    assert outcome.file_facts == scenario.file_facts, "the workspace ended as the script planned"
    assert outcome.tool_calls_made == len(_PLAN)
    assert outcome.resource_results_shortened > 0
    assert "RESSHORT" in " ".join(outcome.strategy_notes)
    # The failed write left the third file's earlier value in place.
    assert scenario.file_facts[2].current in outcome.snapshot_prompt
    record = _record(outcome, scenario, strategy="superseded_resource")
    assert (record.files_current, record.files_stale, record.files_missing) == (2, 2, 2)
    restored = SeedRecord.from_dict(record.to_dict())
    assert (restored.files_current, restored.files_stale, restored.files_missing) == (2, 2, 2)
    assert "FILES:2/2/2" in _flags(_aggregate("superseded_resource", [record]), None)
    assert any("FILES:<c>/<s>/<m>" in line for line in _LEGEND)


async def test_the_workspace_tools_answer_as_the_provider_does() -> None:
    workspace = FileWorkspace()
    write, read, read_lines, replace_text, replace_lines = workspace.tools()
    written = write("a.txt", "current_value=A\nrest\n", True)
    assert written == "File 'a.txt' written."
    assert maf_file_access_succeeded(
        FileAccessProvider.WRITE_TOOL_NAME, {"file_name": "a.txt"}, "File 'a.txt' written."
    )
    refused = write("a.txt", "x", False)
    assert refused.startswith("File 'a.txt' already exists.")
    assert read("a.txt") == "current_value=A\nrest\n"
    assert read_lines("a.txt", 1, 1) == "1\tcurrent_value=A\n"
    replaced = replace_text("a.txt", "current_value=A", "current_value=B")
    assert replaced == "Replaced 1 occurrence(s) in 'a.txt'."
    not_replaced = replace_text("a.txt", "missing", "x")
    assert not_replaced.startswith("Could not replace")
    edit = {"line_number": 1, "new_line": "current_value=C\n", "expected_line": "current_value=B"}
    edited = replace_lines("a.txt", [edit])
    assert edited == "Replaced 1 line(s) in 'a.txt'."
    not_edited = replace_lines("a.txt", [edit])
    assert not_edited.startswith("Could not edit")
    assert read("b.txt") == "File 'b.txt' not found."
    saved = workspace.snapshot()
    write("a.txt", "changed", True)
    workspace.restore(saved)
    assert read("a.txt").startswith("current_value=C")


def test_the_live_cli_selects_the_files_scenario_and_dry_runs_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from maf_cachebench._live_cli import main

    code = main(
        [
            "foundry:gpt-5.6-luna",
            "--dry-run",
            "--scenario",
            Scenario.FILES.value,
            "--strategies",
            "none,superseded_resource",
            "--tool-result-tokens",
            "300",
        ]
    )
    printed = capsys.readouterr().out
    assert code == 0
    assert "turns: 20  facts: 3" in printed
    assert "scenario: files, 3 files edited in 19 file tool calls" in printed
    assert "model calls: >=" in printed
    workload = _workload_settings(_live_parser().parse_args(["x", "--scenario", "files"]))
    assert workload.scenario == Scenario.FILES
    assert workload.to_dict()["scenario"] == Scenario.FILES
    assert "scenario" not in _workload_settings(_live_parser().parse_args(["x"])).to_dict()
