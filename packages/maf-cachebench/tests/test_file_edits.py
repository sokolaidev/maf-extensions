"""The file-editing preset, its current-value check and the superseded-resource rows (#3031)."""

from __future__ import annotations

import json
import pathlib
from copy import deepcopy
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
    _FUNCTIONS as FUNCTIONS,
)
from maf_cachebench._file_edits import (
    _PLAN,
    FileWorkspace,
    _arguments,
    _Planted,
    build_live_file_scenario,
    file_tool_target,
)
from maf_cachebench._live import _strategy_notes
from maf_cachebench._live_cli import (
    _LEGEND,
    CellStats,
    _aggregate,
    _control_message_gap,
    _flags,
    _workload_settings,
)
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
    FileAccessProvider.GREP_TOOL_NAME,
    "file_ensure_suffixes",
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
    assert all(
        "file_name" in args
        for name, args in calls
        if name not in (FileAccessProvider.GREP_TOOL_NAME, "file_ensure_suffixes")
    )
    assert transcript.turns[-1].reply == ()


def test_every_file_goes_stale_at_known_points() -> None:
    scenario = build_file_edit_scenario(salt="cell")
    rendered = "\n".join(serialize_message(message) for message in _history())
    for fact in scenario.facts:
        assert fact.current in rendered
        assert all(value in rendered for value in fact.stale)
    question = scenario.transcript.turns[-1].request[0].text
    assert all(fact.file_name in question for fact in scenario.facts)


def test_the_preset_keeps_every_value_in_tool_data() -> None:
    scenario = build_file_edit_scenario(salt="cell")
    without_tools = [
        message
        for message in _history()
        if not any(
            content.type in ("function_call", "function_result") for content in message.contents
        )
    ]
    rendered = "\n".join(serialize_message(message) for message in without_tools)
    for fact in scenario.facts:
        assert fact.current is not None and fact.current not in rendered
        assert not any(value in rendered for value in fact.stale)


def test_every_scripted_result_is_what_the_workspace_returns() -> None:
    planted = _Planted.plant("cell", 350)
    workspace = FileWorkspace()
    tools = {tool.__name__: tool for tool in workspace.tools()}
    expected = [
        tools[FUNCTIONS[op]](**_arguments(planted, op, index, version))
        for op, index, version in _PLAN
    ]
    scripted = [
        str(content.result)
        for message in _history()
        for content in message.contents
        if content.type == "function_result"
    ]
    assert scripted == expected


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
    failed = score_file_answer(f"{third.file_name}: {third.stale[-1]}", facts, final_prompt="")
    assert failed.outcomes[2].verdict is FileVerdict.STALE
    both = score_file_answer(
        f"{third.file_name}: {third.stale[0]}, no, {third.current}", facts, final_prompt=""
    )
    assert both.outcomes[2].verdict is FileVerdict.CURRENT


def test_a_value_counts_only_for_the_file_it_is_given_to() -> None:
    facts = build_file_edit_scenario(salt="cell").facts
    names = [fact.file_name for fact in facts]
    currents = [fact.current for fact in facts]
    swapped = "\n".join(
        f"{name}: {value}" for name, value in zip(names, [*currents[1:], currents[0]], strict=True)
    )
    score = score_file_answer(swapped, facts, final_prompt="")
    assert score.count(FileVerdict.CURRENT) == 0
    # A stale value of this file given under the next file's name is not a stale answer here.
    stale_elsewhere = f"{names[0]}: unsure\n{names[1]}: {facts[0].stale[0]}"
    outcomes = score_file_answer(stale_elsewhere, facts, final_prompt="").outcomes
    assert outcomes[0].verdict is FileVerdict.MISSING
    # The base name is enough when the path is never written.
    short = f"{names[2].rsplit('/', 1)[-1]}: {currents[2]}"
    assert (
        score_file_answer(short, facts, final_prompt="").outcomes[2].verdict is FileVerdict.CURRENT
    )


def test_a_file_holding_no_planted_value_is_never_current() -> None:
    planned = build_file_edit_scenario(salt="cell").facts
    workspace = FileWorkspace()
    write = workspace.tools()[0]
    write(planned[0].file_name, "current_value=SOMETHING-ELSE\n", True)
    observed = workspace.facts(planned)
    assert all(fact.current is None for fact in observed), "one invalid, two missing"
    assert set(observed[0].stale) == {planned[0].current, *planned[0].stale}
    answer = "\n".join(f"{fact.file_name}: {fact.current}" for fact in planned)
    score = score_file_answer(answer, observed, final_prompt=answer)
    assert score.count(FileVerdict.CURRENT) == 0
    assert score.count(FileVerdict.STALE) == len(planned)
    assert not any(outcome.current_in_prompt for outcome in score.outcomes)


async def test_the_standalone_row_shortens_the_preset_and_keeps_every_current_copy() -> None:
    assert "superseded_resource" in STRATEGY_BUILDERS
    assert "superseded_resource" in standalone_strategy_names()
    strategy = build_strategy("superseded_resource", _options())
    history = _history()
    assert await strategy(history)  # type: ignore[misc]
    counts = counters(strategy, None)
    assert counts["resource_results_shortened"] > 0
    assert counts["resource_read_hook_results_shortened"] == 1
    assert counts["resource_change_hook_results_shortened"] == 3
    assert counts["resource_arguments_shortened"] == 0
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
    assert "READHOOK:1" in notes and "CHANGEHOOK:3" in notes
    assert not any(note.startswith("ARGSHORT:") for note in notes)
    assert any(note.startswith("RESCHARS:") for note in notes)
    labels = {"RESSHORT", "ARGSHORT", "RESCHARS", "READHOOK", "CHANGEHOOK"}
    assert labels <= set(COUNTER_LABELS.values())
    assert all(any(f"{label}:<n>" in line for line in _LEGEND) for label in labels)
    assert SCHEMA_VERSION == 33


async def test_seed_records_carry_the_counts_and_older_ones_read_zero() -> None:
    outcome, scenario = await _probed(
        StubChatClient(usage=UsageDetails(input_token_count=1)), repeats=1
    )
    record = _record(
        replace(
            outcome,
            resource_results_shortened=4,
            resource_read_hook_results_shortened=1,
            resource_change_hook_results_shortened=3,
            resource_arguments_shortened=2,
            resource_chars_reclaimed=900,
        ),
        scenario,
        strategy="superseded_resource",
    )
    restored = SeedRecord.from_dict(record.to_dict())
    assert restored.resource_read_hook_results_shortened == 1
    assert restored.resource_change_hook_results_shortened == 3
    assert (
        restored.resource_results_shortened,
        restored.resource_arguments_shortened,
        restored.resource_chars_reclaimed,
    ) == (4, 2, 900)
    older = record.to_dict()
    older["schema"] = 27
    for name in (
        "resource_results_shortened",
        "resource_read_hook_results_shortened",
        "resource_change_hook_results_shortened",
        "resource_arguments_shortened",
        "resource_chars_reclaimed",
    ):
        del older[name]
    old = SeedRecord.from_dict(older)
    assert (
        old.resource_results_shortened,
        old.resource_read_hook_results_shortened,
        old.resource_change_hook_results_shortened,
    ) == (0, 0, 0)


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

    def __init__(
        self, arguments: list[dict[str, Any]], answer: str, *, edit_on_probe: str | None = None
    ) -> None:
        super().__init__(obey_tool_choice=True)
        self.arguments = list(arguments)
        self.answer = answer
        #: A file each probe reads and then overwrites, as a probe allowed tools might.
        self.edit_on_probe = edit_on_probe
        self.probe_reads: list[str] = []

    def _inner_get_response(
        self, *, messages: Any, stream: bool, options: Any, **kwargs: Any
    ) -> Any:
        index = len(self.seen)
        self.seen.append(len(messages))
        choice = options.get("tool_choice")
        pinned = choice.get("required_function_name") if isinstance(choice, dict) else None
        last = messages[-1]
        asked = last.role == "user" and "Final question" in (last.text or "")

        questions = [
            position
            for position, message in enumerate(messages)
            if message.role == "user" and "Final question" in (message.text or "")
        ]
        results = (
            [
                content
                for message in messages[questions[-1] :]
                for content in message.contents
                if content.type == "function_result"
            ]
            if questions
            else []
        )
        probing = self.edit_on_probe is not None and questions and len(results) < 2

        async def _go() -> ChatResponse:
            if probing:
                if results:
                    self.probe_reads.append(str(results[0].result))
                name, arguments = (
                    (
                        FileAccessProvider.WRITE_TOOL_NAME,
                        {"file_name": self.edit_on_probe, "content": "probe\n", "overwrite": True},
                    )
                    if results
                    else (FileAccessProvider.READ_TOOL_NAME, {"file_name": self.edit_on_probe})
                )
                contents: list[Any] = [
                    Content.from_function_call(
                        call_id=f"call_{index}", name=name, arguments=json.dumps(arguments)
                    )
                ]
            elif pinned:
                contents = [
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
    assert outcome.resource_read_hook_results_shortened > 0
    assert outcome.resource_change_hook_results_shortened > 0
    assert outcome.resource_results_shortened > 0
    assert "RESSHORT" in " ".join(outcome.strategy_notes)
    # The failed write left the third file's earlier value in place.
    assert scenario.file_facts[2].current in outcome.snapshot_prompt
    record = _record(outcome, scenario, strategy="superseded_resource")
    assert (record.files_current, record.files_stale, record.files_missing) == (2, 2, 2)
    restored = SeedRecord.from_dict(record.to_dict())
    assert (restored.files_current, restored.files_stale, restored.files_missing) == (2, 2, 2)
    assert "FILES:2/2/2/0" in _flags(_aggregate("superseded_resource", [record]), None)
    assert any("FILES:<c>/<s>/<m>/<x>" in line for line in _LEGEND)


async def test_a_placeholder_written_to_the_store_scores_corrupted_on_each_probe() -> None:
    scenario = build_live_file_scenario(salt="copy", body_tokens=200)
    planted = _Planted.plant("copy", 200)
    arguments = [_arguments(planted, op, index, version) for op, index, version in _PLAN]
    overwrite = next(args for args in reversed(arguments) if args.get("overwrite") is True)
    overwrite["content"] = "[Superseded by call call_abc.]"
    answer = "\n".join(f"{fact.file_name}: {fact.current}" for fact in scenario.file_facts)
    outcome = await run_live(
        ProviderRuntime(client=_FileModel(arguments, answer), model="stub"),
        strategy_name="superseded_resource",
        options=_options(),
        scenario=scenario,
        probe_repeats=2,
    )
    assert outcome.error is None
    record = _record(outcome, scenario, strategy="superseded_resource")
    assert record.correctness_samples == pytest.approx((2 / 3, 2 / 3))
    restored = SeedRecord.from_dict(record.to_dict())
    assert restored.files_corrupted == 2
    assert "FILES:4/0/0/2" in _flags(_aggregate("superseded_resource", [restored]), None)
    old = record.to_dict()
    old["schema"] = 30
    del old["files_corrupted"]
    earlier = SeedRecord.from_dict(old)
    assert earlier.files_corrupted is None
    assert "FILES:4/0/0/?" in _flags(_aggregate("superseded_resource", [earlier]), None)


async def test_the_workspace_tools_answer_as_the_provider_does() -> None:
    workspace = FileWorkspace()
    write, read, read_lines, replace_text, replace_lines, *_ = workspace.tools()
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
    assert "turns: 22  facts: 3" in printed
    assert "scenario: files, 3 files edited in 21 file tool calls" in printed
    assert "model calls: >=" in printed
    workload = _workload_settings(_live_parser().parse_args(["x", "--scenario", "files"]))
    assert workload.scenario == Scenario.FILES
    assert workload.to_dict()["scenario"] == Scenario.FILES
    assert workload.file_tool_calls == len(_PLAN)
    assert workload != replace(workload, file_tool_calls=None)
    assert "scenario" not in _workload_settings(_live_parser().parse_args(["x"])).to_dict()


def test_live_replacements_preserve_literal_line_endings() -> None:
    scenario = build_live_file_scenario(salt="edits", body_tokens=200)
    planted = _Planted.plant("edits", 200)
    for position, (op, index, version) in enumerate(_PLAN):
        if op.value in {"replace", "replace_line"}:
            expected = _arguments(planted, op, index, version)
            assert json.dumps(expected) in scenario.transcript.turns[position].request[0].text


@pytest.mark.parametrize(
    ("op", "change"),
    [
        ("batch", {"suffixes": {"a": "longer", "b": "second"}}),
        ("replace_line", {"edits": [{"line_number": 2, "new_line": "x"}]}),
        ("replace_line", {"edits": [{"line_number": n, "new_line": "x"} for n in (1, 2)]}),
        ("replace_line", {"edits": [{"line_number": 1, "new_line": "y"}]}),
        ("replace", {"new_string": "other"}),
        ("replace", {"old_string": "other"}),
        ("replace", {"replace_all": True}),
        ("write", {"content": "other"}),
        ("write", {"overwrite": False}),
    ],
)
def test_mutation_targets_include_requested_edits(op: str, change: dict[str, Any]) -> None:
    planted = _Planted.plant("mutations", 200)
    item = next(item for item in _PLAN if item[0].value == op)
    tool = FUNCTIONS[item[0]]
    args = _arguments(planted, *item)
    if op == "batch":
        args["suffixes"] = {"b": "second", "a": "first"}
    elif op == "replace_line":
        args["edits"] = [{"line_number": 1, "new_line": "x"}]
    original = file_tool_target(tool, args, planted.facts())
    assert original != file_tool_target(tool, args | change, planted.facts())
    if op == "batch":
        args["suffixes"] = {"a": "first", "b": "second"}
        assert original == file_tool_target(tool, args, planted.facts())


def test_equivalent_line_edits_match_the_workspace() -> None:
    name = "config.yaml"
    tool = FileAccessProvider.REPLACE_LINES_TOOL_NAME
    first = {"line_number": 1, "new_line": "changed\n", "expected_line": "first"}
    second = {"line_number": 2, "new_line": "updated\n"}

    def apply(edits: list[dict[str, Any]]) -> tuple[str, str]:
        workspace = FileWorkspace()
        workspace.files[name] = "first\nsecond\n"
        replace_lines = next(fn for fn in workspace.tools() if fn.__name__ == tool)
        replace_lines(name, edits)
        target = file_tool_target(tool, {"file_name": name, "edits": edits}, ())
        return workspace.files[name], target

    expected, fingerprint = apply([first, second])
    assert expected == "changed\nupdated\n"
    for equivalent in (
        [first, dict(second, expected_line=None)],
        [dict(first, expected_line="first\n"), second],
        [second, first],
    ):
        actual, target = apply(equivalent)
        assert actual == expected
        assert target == fingerprint
    for different in (
        [dict(first, new_line="changed"), second],
        [first, dict(second, expected_line="")],
        [dict(first, expected_line="first\r\n"), second],
    ):
        actual, target = apply(different)
        assert actual != expected
        assert target != fingerprint


def test_retrieval_targets_follow_file_tool_defaults_and_search_validation() -> None:
    import inspect

    tools = {tool.__name__: tool for tool in FileWorkspace().tools()}

    def target(tool: str, *args: Any, **kwargs: Any) -> str:
        arguments = inspect.signature(tools[tool]).bind(*args, **kwargs).arguments
        return file_tool_target(tool, arguments, ())

    lines = FileAccessProvider.READ_LINES_TOOL_NAME
    assert target(lines, "a", 3) == target(lines, file_name="a", start_line=3, end_line=None)
    assert target(lines, "a", 3) != target(lines, "a", 3, 5)
    grep = FileAccessProvider.GREP_TOOL_NAME
    assert target(grep, "Needle", None, "/src/") == target(
        grep, regex_pattern="needle", glob_pattern="*", directory="src"
    )

    def search(salt: str) -> str:
        planted = _Planted.plant(salt, 200)
        term = planted.values[0][0].split("-")[1]
        return file_tool_target(grep, {"regex_pattern": term}, planted.facts())

    # A leading digit causes the file tool to refuse the search.
    assert search("control") != search("control1")


async def test_retrieval_workloads_compare_ranges_and_salted_searches() -> None:
    async def cell(salt: str, strategy: str, **changes: Any) -> CellStats:
        scenario = build_live_file_scenario(salt=salt, body_tokens=200)
        planted = _Planted.plant(salt, 200)
        arguments = [_arguments(planted, op, index, version) for op, index, version in _PLAN]
        search = next(args for args in arguments if "regex_pattern" in args)
        search["regex_pattern"] = planted.values[0][0].split("-")[1]
        lines = next(args for args in arguments if "start_line" in args)
        for key, value in changes.items():
            (lines if key in lines else search)[key] = value
        outcome = await run_live(
            ProviderRuntime(client=_FileModel(arguments, "answer"), model="stub"),
            strategy_name="none",
            options=_options(),
            scenario=scenario,
            probe_repeats=1,
        )
        assert outcome.error is None
        return _aggregate(strategy, [_record(outcome, scenario, strategy=strategy)])

    control = await cell("control1", "none")
    equivalent = await cell("beta", "composed", directory="", glob_pattern="*")
    assert _control_message_gap([control, equivalent]) is None
    for changes in (
        {"start_line": 2},
        {"end_line": 6},
        {"directory": "src"},
        {"glob_pattern": "*.md"},
        {"regex_pattern": "current_value"},
    ):
        changed = await cell("beta", "composed", **changes)
        assert _control_message_gap([control, changed]) == "tools", changes


async def test_every_probe_repeat_starts_from_the_seed_files() -> None:
    scenario = build_live_file_scenario(salt="probe", body_tokens=200)
    planted = _Planted.plant("probe", 200)
    arguments = [_arguments(planted, op, index, version) for op, index, version in _PLAN]
    first = scenario.file_facts[0]
    model = _FileModel(arguments, "answer", edit_on_probe=first.file_name)
    outcome = await run_live(
        ProviderRuntime(client=model, model="stub"),
        strategy_name="none",
        options=_options(),
        scenario=scenario,
        probe_repeats=3,
    )
    assert outcome.error is None
    assert len(model.probe_reads) == 3
    assert all(read.startswith(f"current_value={first.current}") for read in model.probe_reads)


async def test_main_accuracy_scores_the_value_a_failed_edit_left() -> None:
    scenario = build_live_file_scenario(salt="fail", body_tokens=200)
    planted = _Planted.plant("fail", 200)
    arguments = [_arguments(planted, op, index, version) for op, index, version in _PLAN]
    # The last edit of the second file names a line it does not hold, so it is refused.
    last_edit = max(
        position
        for position, (op, index, _) in enumerate(_PLAN)
        if index == 1 and op.value == "replace_line"
    )
    arguments[last_edit]["edits"][0]["expected_line"] = "current_value=WRONG\n"
    first, second, third = scenario.file_facts
    kept = second.stale[-1]
    answer = f"{first.file_name}: {first.current}\n{second.file_name}: {kept}\n{third.file_name}: {third.current}"
    outcome = await run_live(
        ProviderRuntime(client=_FileModel(arguments, answer), model="stub"),
        strategy_name="none",
        options=_options(),
        scenario=scenario,
        probe_repeats=2,
    )
    assert outcome.error is None
    assert outcome.file_facts[1].current == kept, "the refused edit left the earlier value"
    trace = outcome.compaction_diagnostics["workload_tools"]
    (write,) = trace[0]
    (refused,) = trace[last_edit]
    assert write.startswith(f"file_access_write:{first.file_name}@")
    assert write.endswith(f":{first.file_name}")
    assert refused.startswith(f"file_access_replace_lines:{second.file_name}@")
    assert refused.endswith(":")
    record = _record(outcome, scenario, strategy="none")
    assert record.correctness_samples == (1.0, 1.0)
    assert (record.files_current, record.files_stale, record.files_missing) == (6, 0, 0)


async def test_a_rebuilt_superseded_row_keeps_its_accepted_edits() -> None:
    from maf_cachebench._behavior import restore_behavior, snapshot_behavior

    scenario = build_file_edit_scenario(salt="restart")
    history = [
        scenario.transcript.system,
        *(m for turn in scenario.transcript.turns for m in (*turn.request, *turn.reply)),
    ]
    first = build_strategy("superseded_resource", _options())
    shortened = deepcopy(history)
    assert await first(shortened)  # type: ignore[misc]
    snapshot = snapshot_behavior(first, None)
    assert snapshot.session_state
    # The restart: a new row, its behaviour restored, over the stored originals with reasoning
    # the model produced on the shortened prefix.
    rebuilt = build_strategy("superseded_resource", _options())
    restore_behavior(rebuilt, None, snapshot)
    thinking = Message(
        role="assistant", contents=[Content.from_text_reasoning(text="t", protected_data="s")]
    )
    stored = [*deepcopy(history), thinking]
    await rebuilt(stored)  # type: ignore[misc]
    sent = [m.to_dict() for m in stored[:-1]]
    assert sent == [m.to_dict() for m in shortened]


def test_record_merge_qualification_refuses_the_files_scenario_before_any_call(
    tmp_path: pathlib.Path,
) -> None:
    from maf_cachebench._live_cli import main

    with pytest.raises(SystemExit, match="lookup"):
        main(
            [
                "foundry:gpt-5.6-luna",
                "--dry-run",
                "--scenario",
                Scenario.FILES.value,
                "--strategies",
                "tool_and_user_summary_anchored",
                "--qualify-record-merges",
                "--results-jsonl",
                str(tmp_path / "results.jsonl"),
            ]
        )


async def test_the_workspace_refuses_duplicate_and_empty_line_edits_as_the_provider_does() -> None:
    workspace = FileWorkspace()
    write, read, _read_lines, _replace_text, replace_lines, *_ = workspace.tools()
    original = "current_value=A\nrest\n"
    write("a.txt", original, True)
    first = {"line_number": 1, "new_line": "current_value=B\n"}
    second = {"line_number": 1, "new_line": "current_value=C\n"}
    twice = replace_lines("a.txt", [first, second])
    assert twice.startswith("Could not edit")
    nothing = replace_lines("a.txt", [])
    assert nothing.startswith("Could not edit")
    assert read("a.txt") == original
    assert not maf_file_access_succeeded(
        FileAccessProvider.REPLACE_LINES_TOOL_NAME, {"file_name": "a.txt"}, twice
    )
