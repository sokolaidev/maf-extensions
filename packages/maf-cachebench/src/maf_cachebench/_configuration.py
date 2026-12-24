"""Serializable controls for recall, summaries and session lifecycle experiments."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, fields
from enum import StrEnum
from math import isfinite
from typing import Any, Literal

import maf_compaction

SUPPORTS_RECORD_RECOVERY = hasattr(maf_compaction, "SameAs")
VIEW_MODES = ("default", "carried", "persisted")
# Modes older records carry but this version no longer runs.
RETIRED_VIEW_MODES = ("saved",)


class ResourceToolSet(StrEnum):
    """Named tool-spec sets ``--resource-tools`` selects for the composed row's superseded stage."""

    NONE = "none"
    MAF_FILE_ACCESS = "maf_file_access"


RESOURCE_TOOL_SETS = tuple(choice.value for choice in ResourceToolSet)


class Scenario(StrEnum):
    """What the probe plants and asks about."""

    RECALL = "recall"
    """Requirements, a correction and tool results, asked for in one closing question."""
    FILES = "files"
    """Files written, read and edited with the framework's file tools, asked for by value."""


@dataclass(frozen=True, slots=True)
class CompactionOptions:
    """Controls shared by the live runner, its CLI and recorded cell identity."""

    preserve_prompt_cache: bool = False
    record_instruction: str | None = None
    supports_tool_choice: bool = True
    forced_call_timeout_seconds: float | None = None
    min_groups_before_repeat: int = 4
    max_summary_input_tokens: int | None = None
    summary_timeout_seconds: float | None = None
    summary_input_policy: str = "skip"
    summary_options_json: str = "{}"
    retry_without_summary_options: bool = False
    chunk_cache_size: int = 128
    max_consecutive_summary_failures: int | None = None
    summary_backoff_seconds: float | None = None
    overflow_policy: str = "shed"
    estimate_margin: float = 0.0
    user_summary_prompt: str | None = None
    user_fold_prompt: str | None = None
    record_merge_prompt: str | None = None
    record_budget_share: float | None = maf_compaction.DEFAULT_RECORD_BUDGET_SHARE
    chain_seconds: float | None = maf_compaction.DEFAULT_CHAIN_SECONDS
    record_merge_split_depth: int = 2
    rewrite_gain_fraction: float = maf_compaction.DEFAULT_REWRITE_GAIN_FRACTION
    background_record_merges: bool = False
    tool_delay_seconds: float = 0.0
    session_mode: str = "memory"
    history_mode: str = "incremental"
    stream: bool = False
    persistence_scenario: str = "none"
    media_profile: str = "none"
    media_tokens: int = 1024
    result_rewrite_profile: str = "none"
    record_merge_diagnostics: bool = False
    qualify_record_merges: bool = False
    view_mode: str = "default"
    record_merge_max_records: int | None = None
    record_request_input_tokens: int | None = None
    pending_record_share: float | None = maf_compaction.DEFAULT_PENDING_RECORD_SHARE
    resource_tools: str = ResourceToolSet.NONE.value
    keep_record_ask: bool = False
    stored_view_covers_run: bool = True
    result_token_cache_bytes: int = maf_compaction.DEFAULT_RESULT_TOKEN_CACHE_BYTES
    summarizer_records: bool = True
    record_write_seconds: float = 5.0
    worker_record_write_seconds: float = 120.0
    merge_cache_seconds: float | None = None
    merges_across_reasoning: bool = False
    defer_stored_chain: bool = False
    refetchable_tools: str = ""
    repeated_result_tools: str = ""
    repeated_result_min_chars: int = 2000
    resource_max_reread_ratio: float | None = None
    drop_records_over_budget: bool = False
    state_record_budget: bool = True
    background_chain_seconds: float | Literal["chain_seconds"] | None = "chain_seconds"
    skip_record_work_that_cannot_fit: bool = False
    over_budget_target_fraction: float = 1.0
    summary_tokens_per_minute: int | None = None
    max_parallel_summary_requests: int | None = None

    def __post_init__(self) -> None:
        """Reject invalid controls before a provider is contacted."""
        if self.qualify_record_merges and self.retry_without_summary_options:
            raise ValueError("Record merge qualification requires fixed summarizer options.")
        for name in (
            "forced_call_timeout_seconds",
            "min_groups_before_repeat",
            "max_summary_input_tokens",
            "summary_timeout_seconds",
            "max_consecutive_summary_failures",
            "summary_backoff_seconds",
            "chain_seconds",
            "merge_cache_seconds",
        ):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or not isfinite(value) or value <= 0):
                raise ValueError(f"{name} must be positive and finite, or None.")
        deadline = self.background_chain_seconds
        if (
            deadline is not None
            and deadline != "chain_seconds"
            and (isinstance(deadline, (bool, str)) or not isfinite(deadline) or deadline <= 0)
        ):
            raise ValueError("background_chain_seconds must be positive, chain_seconds or None.")
        target = self.over_budget_target_fraction
        if isinstance(target, bool) or not 0 < target <= 1:
            raise ValueError("over_budget_target_fraction must be in (0, 1].")
        for name in ("summary_tokens_per_minute", "max_parallel_summary_requests"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value < 1):
                raise ValueError(f"{name} must be a positive integer.")
        if (
            self.max_parallel_summary_requests is not None
            and self.summary_tokens_per_minute is None
        ):
            raise ValueError("Parallel requests require --summary-tokens-per-minute.")
        for name in ("record_write_seconds", "worker_record_write_seconds"):
            seconds = getattr(self, name)
            if isinstance(seconds, bool) or not isfinite(seconds) or seconds <= 0:
                raise ValueError(f"{name} must be positive and finite.")
        for name, minimum in (("result_token_cache_bytes", 0), ("repeated_result_min_chars", 1)):
            value = getattr(self, name)
            if type(value) is not int or value < minimum:
                raise ValueError(f"{name} must be an integer of at least {minimum}.")
        for name in ("refetchable_tools", "repeated_result_tools"):
            if raw := getattr(self, name):
                names = {item.strip() for item in raw.split(",")}
                if "" in names or maf_compaction.RECALL_TOOL_NAME in names:
                    raise ValueError(f"{name} requires nonempty tool names other than recall.")
                object.__setattr__(self, name, ",".join(sorted(names)))
        if self.resource_tools != ResourceToolSet.NONE and set(
            self.repeated_result_tools.split(",")
        ) & {spec.name for spec in maf_compaction.MAF_FILE_ACCESS_TOOLS}:
            raise ValueError("Repeated-result tools must be separate from the file tool preset.")
        ratio = self.resource_max_reread_ratio
        if ratio is not None and (isinstance(ratio, bool) or not isfinite(ratio) or ratio < 0):
            raise ValueError("resource_max_reread_ratio must be non-negative and finite, or None.")
        if (
            self.background_chain_seconds != "chain_seconds"
            or self.defer_stored_chain
            or self.merges_across_reasoning
            or self.merge_cache_seconds is not None
        ) and not self.background_record_merges:
            raise ValueError("Worker controls require --background-record-merges.")
        if not self.stored_view_covers_run and self.view_mode != "persisted":
            raise ValueError("Limiting the stored view requires --view-mode persisted.")
        if type(self.chunk_cache_size) is not int or self.chunk_cache_size < 0:
            raise ValueError("chunk_cache_size must be a non-negative integer.")
        if type(self.record_merge_split_depth) is not int or self.record_merge_split_depth < 0:
            raise ValueError("record_merge_split_depth must be a non-negative integer.")
        for name, minimum in (("record_merge_max_records", 2), ("record_request_input_tokens", 1)):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value < minimum):
                raise ValueError(f"{name} must be an integer of at least {minimum}, or None.")
        if (
            isinstance(self.tool_delay_seconds, bool)
            or not isfinite(self.tool_delay_seconds)
            or self.tool_delay_seconds < 0
        ):
            raise ValueError("tool_delay_seconds must be non-negative and finite.")
        if self.record_budget_share is not None and (
            isinstance(self.record_budget_share, bool)
            or not isfinite(self.record_budget_share)
            or not 0 < self.record_budget_share <= 1
        ):
            raise ValueError("record_budget_share must be finite and in (0, 1], or None.")
        if self.pending_record_share is not None and (
            isinstance(self.pending_record_share, bool)
            or not isfinite(self.pending_record_share)
            or not 0 < self.pending_record_share <= 1
        ):
            raise ValueError("pending_record_share must be in (0, 1], or None.")
        if (
            isinstance(self.rewrite_gain_fraction, bool)
            or not isfinite(self.rewrite_gain_fraction)
            or not 0 <= self.rewrite_gain_fraction < 1
        ):
            raise ValueError("rewrite_gain_fraction must be finite and in [0, 1).")
        if (self.max_consecutive_summary_failures is None) != (
            self.summary_backoff_seconds is None
        ):
            raise ValueError(
                "Set max_consecutive_summary_failures and summary_backoff_seconds together."
            )
        for name, choices in (
            ("summary_input_policy", ("skip", "chunk")),
            ("overflow_policy", ("shed", "raise")),
            ("session_mode", ("memory", "roundtrip", "restart")),
            ("history_mode", ("incremental", "replay")),
            ("view_mode", (*VIEW_MODES, *RETIRED_VIEW_MODES)),
            ("resource_tools", RESOURCE_TOOL_SETS),
            (
                "persistence_scenario",
                (
                    "none",
                    "fenced",
                    "stale",
                    "branch",
                    "migrate",
                    "invalid_migration",
                    "after_save",
                    "save_failure",
                    "after_save_failure",
                ),
            ),
            ("media_profile", ("none", "preserve", "describe", "decline", "select_pdf")),
            ("result_rewrite_profile", ("none", "preserve", "invalid")),
        ):
            if getattr(self, name) not in choices:
                raise ValueError(f"{name} must be one of {choices}.")
        if type(self.media_tokens) is not int or self.media_tokens <= 0:
            raise ValueError("media_tokens must be a positive integer.")
        if self.persistence_scenario != "none" and self.session_mode == "memory":
            raise ValueError("Persistence scenarios require roundtrip or restart session mode.")
        if not isfinite(self.estimate_margin) or not 0 <= self.estimate_margin < 1:
            raise ValueError("estimate_margin must be finite and in [0, 1).")
        options = json.loads(self.summary_options_json)
        if not isinstance(options, dict):
            raise ValueError("summary_options_json must contain a JSON object.")
        object.__setattr__(
            self, "summary_options_json", json.dumps(options, sort_keys=True, allow_nan=False)
        )

    def record_pressure_kwargs(self) -> dict[str, Any]:
        """Pass explicit 0.44 options only to a strategy that supports them."""
        settings: dict[str, Any] = {}
        if self.background_chain_seconds != "chain_seconds":
            settings["background_chain_seconds"] = self.background_chain_seconds
        if self.skip_record_work_that_cannot_fit:
            settings["skip_record_work_that_cannot_fit"] = True
        if self.over_budget_target_fraction != 1.0:
            settings["over_budget_target_fraction"] = self.over_budget_target_fraction
        if settings and not SUPPORTS_RECORD_RECOVERY:
            raise ValueError(f"{', '.join(settings)} requires maf-compaction 0.44 or later.")
        return settings

    def summary_kwargs(self) -> dict[str, Any]:
        """Return the user-summary constructor controls."""
        return {
            name: getattr(self, name)
            for name in (
                "max_summary_input_tokens",
                "summary_timeout_seconds",
                "summary_input_policy",
                "retry_without_summary_options",
                "chunk_cache_size",
                "max_consecutive_summary_failures",
                "summary_backoff_seconds",
            )
        } | {
            "summary_options": json.loads(self.summary_options_json),
            "prompt": self.user_summary_prompt,
            "fold_prompt": self.user_fold_prompt,
        }


def add_compaction_arguments(parser: argparse.ArgumentParser) -> None:
    """Expose the serialized controls without a separate set of CLI defaults."""
    group = parser.add_argument_group("compaction behavior and session lifecycle")
    help_text = {
        "preserve_prompt_cache": "Keep recall guidance stable across ordinary and forced turns.",
        "record_instruction": "Custom recall instruction sent to the model.",
        "supports_tool_choice": "Whether the model supports forcing a named recall tool.",
        "forced_call_timeout_seconds": "Timeout for a forced recall attempt.",
        "min_groups_before_repeat": "Minimum new tool groups before another recall record.",
        "max_summary_input_tokens": "Maximum input tokens in one user-summary request.",
        "summary_timeout_seconds": "Timeout for one user-summary request.",
        "summary_input_policy": "Skip or chunk user-summary input exceeding its limit.",
        "summary_options_json": "JSON object of model options for user summaries.",
        "retry_without_summary_options": "Retry a rejected summary request without its options.",
        "chunk_cache_size": "Maximum cached summary chunks; zero disables caching.",
        "max_consecutive_summary_failures": "Failures before backoff; requires its duration.",
        "summary_backoff_seconds": "Summary backoff duration; requires a failure threshold.",
        "overflow_policy": "Shed context or raise when the composed budget cannot be met.",
        "estimate_margin": "Composed token-estimate safety margin in [0, 1).",
        "user_summary_prompt": "Custom user-summary prompt.",
        "user_fold_prompt": "Custom prompt for folding remembered requests.",
        "record_merge_prompt": "Custom prompt for merging recall records.",
        "record_budget_share": "Share of the sending budget for records; 'none' disables it.",
        "chain_seconds": "Record-chain admission deadline in seconds; 'none' disables it.",
        "record_merge_split_depth": "Recursive halvings of refused merge batches; zero disables.",
        "rewrite_gain_fraction": "Minimum fraction a harder rewrite must remove, in [0, 1).",
        "background_record_merges": "Prepare composed record merges while tools execute.",
        "view_mode": "Choose the composed strategy's per-call and cross-turn view storage.",
        "record_merge_max_records": "Maximum records per composed merge or rewrite request.",
        "record_request_input_tokens": "Input token limit per record merge or rewrite request.",
        "pending_record_share": "Minimum releasable tool share for an over-budget recall; or none.",
        "keep_record_ask": "Keep the trailing record request before its answer on later calls.",
        "stored_view_covers_run": "Include the completed run in the persisted view.",
        "result_token_cache_bytes": "Local tool-result token retention in bytes. Zero disables it.",
        "summarizer_records": "Allow the summarizer to write records when recall stalls.",
        "record_write_seconds": "Time budget for foreground record writes.",
        "worker_record_write_seconds": "Time budget per background record write.",
        "merge_cache_seconds": "Hold prepared writes and merges while the cache is warm, or none.",
        "merges_across_reasoning": "Allow background merges before retained reasoning.",
        "defer_stored_chain": "Let background work finish an over-budget stored pass.",
        "refetchable_tools": "Comma-separated tools eligible for retry notices.",
        "repeated_result_tools": "Comma-separated read-only tools eligible for deduplication.",
        "repeated_result_min_chars": "Shortest result eligible to share a copy.",
        "resource_max_reread_ratio": "Maximum characters reread per character saved, or none.",
        "drop_records_over_budget": "Drop older records as a last resort to fit the budget.",
        "background_chain_seconds": "Worker deadline in seconds, chain_seconds, or none.",
        "skip_record_work_that_cannot_fit": "Skip record work unlikely to fit even at best.",
        "over_budget_target_fraction": "Refetch or drop down to this budget share on overflow.",
        "summary_tokens_per_minute": "Token allowance for the cell's summarizer limiter.",
        "max_parallel_summary_requests": "Upper bound on concurrent summarizer requests.",
        "state_record_budget": "Tell the summarizer the merge or rewrite output cap.",
        "resource_tools": "Tool specs for the composed row's superseded-resource stage.",
        "record_merge_diagnostics": "Retain count-only composed record merge diagnostics.",
        "qualify_record_merges": "Require a value-preserving merge in sent history for every seed.",
        "tool_delay_seconds": "Simulated async lookup latency, applied equally to every live row.",
        "session_mode": "Keep objects, round-trip JSON, or also rebuild objects each request.",
        "history_mode": "Send each new input or replay the original conversation.",
        "stream": "Consume complete streaming responses, including persistence cleanup.",
        "persistence_scenario": "Simulated storage scenario; requires roundtrip or restart.",
        "media_profile": "Synthetic media hooks: preserve, describe, decline, or select_pdf.",
        "media_tokens": "Estimated tokens per media part for synthetic media profiles.",
        "result_rewrite_profile": "Synthetic labelled/mixed result hook: preserve or invalid.",
    }
    choices = {
        "summary_input_policy": ("skip", "chunk"),
        "overflow_policy": ("shed", "raise"),
        "session_mode": ("memory", "roundtrip", "restart"),
        "history_mode": ("incremental", "replay"),
        "view_mode": VIEW_MODES,
        "resource_tools": RESOURCE_TOOL_SETS,
        "persistence_scenario": (
            "none",
            "fenced",
            "stale",
            "branch",
            "migrate",
            "invalid_migration",
            "after_save",
            "save_failure",
            "after_save_failure",
        ),
        "media_profile": ("none", "preserve", "describe", "decline", "select_pdf"),
        "result_rewrite_profile": ("none", "preserve", "invalid"),
    }
    defaults = CompactionOptions()
    for field in fields(defaults):
        default = getattr(defaults, field.name)
        flag = "--" + field.name.replace("_", "-")
        kwargs: dict[str, Any] = {"default": default, "help": help_text[field.name]}
        if field.name in choices:
            kwargs["choices"] = choices[field.name]
        if isinstance(default, bool):
            kwargs["action"] = argparse.BooleanOptionalAction
        elif field.name in {
            "record_budget_share",
            "chain_seconds",
            "pending_record_share",
            "resource_max_reread_ratio",
            "merge_cache_seconds",
        }:
            kwargs["type"] = _optional_float
        elif field.name == "background_chain_seconds":
            kwargs["type"] = _background_deadline
        elif field.name in {"rewrite_gain_fraction", "over_budget_target_fraction"}:
            kwargs["type"] = float
        elif field.name.endswith("seconds") or field.name == "estimate_margin":
            kwargs["type"] = float
        elif field.name in {
            "min_groups_before_repeat",
            "max_summary_input_tokens",
            "chunk_cache_size",
            "result_token_cache_bytes",
            "summary_tokens_per_minute",
            "max_parallel_summary_requests",
            "repeated_result_min_chars",
            "max_consecutive_summary_failures",
            "media_tokens",
            "record_merge_split_depth",
            "record_merge_max_records",
            "record_request_input_tokens",
        }:
            kwargs["type"] = int
        else:
            kwargs["type"] = str
        group.add_argument(flag, **kwargs)


def _background_deadline(value: str) -> float | Literal["chain_seconds"] | None:
    return "chain_seconds" if value == "chain_seconds" else _optional_float(value)


def _optional_float(value: str) -> float | None:
    """Parse an optional numeric limit without assigning a second meaning to zero."""
    return None if value.casefold() == "none" else float(value)


def compaction_options(args: argparse.Namespace) -> CompactionOptions:
    """Read all controls from one parsed command line."""
    return CompactionOptions(
        **{field.name: getattr(args, field.name) for field in fields(CompactionOptions)}
    )


def validate_session_support(options: CompactionOptions, *, has_recall: bool) -> None:
    """Reject unsupported persistence experiments before any comparison row makes calls."""
    if options.view_mode in RETIRED_VIEW_MODES:
        raise ValueError(
            f"view_mode {options.view_mode!r} is kept only to read older records; "
            f"run one of {VIEW_MODES}."
        )
    if options.session_mode != "memory" and has_recall:
        if not hasattr(maf_compaction, "SessionPersistence"):
            raise ValueError(
                "Session experiments with recall require maf-compaction's SessionPersistence "
                "API; install the release containing it or use --session-mode memory."
            )
