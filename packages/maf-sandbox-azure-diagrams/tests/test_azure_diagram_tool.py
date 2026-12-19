"""Prerequisite ordering, bounded results, attribution and cleanup through protocol fakes."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Sequence
from pathlib import Path

import pytest
from maf_sandbox import (
    DEFAULT_CAPABILITIES,
    Artifact,
    Capability,
    Egress,
    ExecResult,
    Isolation,
    IsolationScope,
    LandedArtifact,
    OsFamily,
    OutputSink,
    SandboxCapabilityNotSupported,
    SandboxRouter,
    make_file_system_sink,
)
from maf_sandbox.maf import COMPLETED_TEXT, list_no_files, make_caller_context
from maf_sandbox.testing import (
    FAKE_BACKEND_DECLARATIONS,
    InProcessSandbox,
    InProcessSandboxBackend,
)

from maf_sandbox_azure_diagrams import azure_diagram_sandbox_spec, make_azure_diagram_tools

GRAPH = {
    "version": 1,
    "title": "Web",
    "nodes": [{"id": "web", "service": "app-service", "label": "Web"}],
    "edges": [],
}


class DiagramSandbox(InProcessSandbox):
    def __init__(self, *, probe: int = 0, render: int = 0, output: bool = True):
        super().__init__()
        self.probe = probe
        self.render = render
        self.output = output
        self.phases: list[str] = []

    async def exec(
        self, command: str | Sequence[str], *, working_directory: str, timeout: float
    ) -> ExecResult:
        await super().exec(command, working_directory=working_directory, timeout=timeout)
        assert not isinstance(command, str)
        assert list(command[:3]) == ["python3", "-I", "runner.py"]
        phase = command[3]
        self.phases.append(phase)
        directory = self._working_directory(working_directory)
        if phase == "probe":
            assert f"{directory}/graph.json" not in self.contents
            return ExecResult(exit_code=self.probe, stderr="dot / PNG plugin unavailable")
        assert f"{directory}/graph.json" in self.contents
        if self.output:
            self.contents[f"{directory}/azure-diagram.png"] = b"fake PNG artifact"
        return ExecResult(exit_code=self.render, stderr="renderer diagnostic")


def attach(sandbox: InProcessSandbox, output: Path, *, sink=None, capabilities=None, **options):
    backend = InProcessSandboxBackend(
        sandbox,
        declarations=dataclasses.replace(
            FAKE_BACKEND_DECLARATIONS,
            capabilities=capabilities
            if capabilities is not None
            else (DEFAULT_CAPABILITIES | {Capability.FILES_OUT}),
            isolation_scopes=frozenset(IsolationScope),
            os_families=frozenset({OsFamily.POSIX}),
        ),
    )
    router = SandboxRouter([backend], min_isolation=Isolation.NONE)
    context = make_caller_context(list_no_files, lambda: "tests", lambda: "azure-diagrams")
    [tool] = make_azure_diagram_tools(
        router, "designer", context, sink or make_file_system_sink(output), **options
    )
    return tool, backend


def test_spec_requires_native_closed_call_isolation():
    spec = azure_diagram_sandbox_spec("prepared@sha256:test")
    assert spec.egress == Egress.CLOSED and not spec.egress_allow
    assert spec.host_tools is None
    assert spec.isolation_scope == IsolationScope.CALL
    assert spec.requires == {Capability.EXEC, Capability.FILES_IN, Capability.FILES_OUT}
    assert spec.requires_os_family == OsFamily.POSIX
    assert spec.execution_contract.startswith("azure-diagrams-v1:")
    assert spec.files_out.max_files == 1


def test_success_stages_graph_after_probe_and_preserves_artifact_labels(tmp_path):
    sandbox = DiagramSandbox()
    tool, backend = attach(sandbox, tmp_path)
    answer = asyncio.run(tool.func(graph=GRAPH))
    assert [item.text for item in answer[:2]] == [COMPLETED_TEXT, "Result: created"]
    assert sandbox.phases == ["probe", "render"]
    assert (tmp_path / "azure-diagram.png").read_bytes() == b"fake PNG artifact"
    assert answer[-1].additional_properties["security_label"]["integrity"] == "untrusted"
    assert len(backend.disposed) == 1


@pytest.mark.parametrize("code", [1, 2, 3, 127])
def test_failed_preflight_never_stages_content_or_delivers(tmp_path, code):
    sandbox = DiagramSandbox(probe=code)
    tool, backend = attach(sandbox, tmp_path)
    answer = asyncio.run(tool.func(graph=GRAPH))
    text = "\n".join(item.text or "" for item in answer)
    assert answer[0].text != COMPLETED_TEXT
    assert "Result: refused" not in text
    assert "Provision these outside tool calls" in text
    assert sandbox.phases == ["probe"]
    assert not list(tmp_path.iterdir())
    assert backend.disposed


@pytest.mark.parametrize("code,completed", [(2, True), (3, False), (137, False)])
def test_renderer_refusal_differs_from_operational_failure(tmp_path, code, completed):
    sandbox = DiagramSandbox(render=code)
    tool, backend = attach(sandbox, tmp_path)
    answer = asyncio.run(tool.func(graph=GRAPH))
    assert (answer[0].text == COMPLETED_TEXT) is completed
    assert not list(tmp_path.iterdir())
    assert backend.disposed


def test_invalid_graph_does_not_acquire(tmp_path):
    sandbox = DiagramSandbox()
    tool, backend = attach(sandbox, tmp_path)
    answer = asyncio.run(tool.func(graph={**GRAPH, "image": "https://example.test/icon"}))
    assert [item.text for item in answer[:2]] == [COMPLETED_TEXT, "Result: refused"]
    assert not sandbox.commands and not backend.keys


def test_no_native_exec_is_refused_before_execution(tmp_path):
    sandbox = DiagramSandbox()
    with pytest.raises(SandboxCapabilityNotSupported):
        attach(sandbox, tmp_path, capabilities=frozenset({Capability.RUN_CODE}))
    assert not sandbox.commands


@pytest.mark.parametrize("extra", [{"image": "https://example.test/a.png"}, {"version": True}])
def test_framework_rejects_raw_input_before_coercion_or_field_removal(tmp_path, extra):
    sandbox = DiagramSandbox()
    tool, backend = attach(sandbox, tmp_path)
    with pytest.raises(TypeError, match="Invalid arguments"):
        asyncio.run(tool.invoke(arguments={"graph": {**GRAPH, **extra}}))
    assert not backend.keys and not sandbox.commands


def test_framework_accepts_the_typed_graph_and_preserves_delivery(tmp_path):
    tool, backend = attach(DiagramSandbox(), tmp_path)
    answer = asyncio.run(tool.invoke(arguments={"graph": GRAPH}))
    assert [item.text for item in answer[:2]] == [COMPLETED_TEXT, "Result: created"]
    assert backend.disposed


def test_missing_output_and_sink_failure_are_incomplete(tmp_path):
    async def fail(artifact: Artifact) -> LandedArtifact:
        raise OSError("storage unavailable")

    for sandbox, sink in (
        (DiagramSandbox(output=False), None),
        (DiagramSandbox(), OutputSink(fail)),
    ):
        tool, backend = attach(sandbox, tmp_path, sink=sink)
        answer = asyncio.run(tool.func(graph=GRAPH))
        assert answer[0].text != COMPLETED_TEXT
        assert backend.disposed


def test_every_call_rechecks_runtime_and_uses_distinct_paths(tmp_path):
    artifacts: list[Artifact] = []

    async def deliver(artifact: Artifact) -> LandedArtifact:
        artifacts.append(artifact)
        return LandedArtifact(name=artifact.name, display=artifact.call_id)

    sandbox = DiagramSandbox()
    tool, backend = attach(sandbox, tmp_path, sink=OutputSink(deliver, per_call=True))
    asyncio.run(tool.func(graph=GRAPH))
    asyncio.run(tool.func(graph=GRAPH))
    assert sandbox.phases == ["probe", "render", "probe", "render"]
    assert len({artifact.call_id for artifact in artifacts}) == 2
    sandbox.probe = 3
    answer = asyncio.run(tool.func(graph=GRAPH))
    assert answer[0].text != COMPLETED_TEXT
    assert len(artifacts) == 2
    assert len(backend.disposed) == 3


@pytest.mark.parametrize("timeout", [0, -1, True, float("nan"), float("inf"), 301])
def test_invalid_host_deadlines_are_refused(tmp_path, timeout):
    with pytest.raises(ValueError, match="exec_timeout_seconds"):
        attach(DiagramSandbox(), tmp_path, exec_timeout_seconds=timeout)


@pytest.mark.parametrize("failure", [TimeoutError(), RuntimeError("private transport detail")])
def test_execution_failure_is_incomplete_and_disposes(tmp_path, failure):
    sandbox = InProcessSandbox(raises=failure)
    tool, backend = attach(sandbox, tmp_path)
    answer = asyncio.run(tool.func(graph=GRAPH))
    assert answer[0].text != COMPLETED_TEXT
    assert "private transport detail" not in "\n".join(item.text or "" for item in answer)
    assert backend.disposed and not list(tmp_path.iterdir())


def test_cancellation_disposes_without_delivering(tmp_path):
    async def scenario():
        started = asyncio.Event()

        class Waiting(DiagramSandbox):
            async def exec(self, command, *, working_directory, timeout):
                started.set()
                await asyncio.Event().wait()
                raise AssertionError("unreachable")

        tool, backend = attach(Waiting(), tmp_path)
        task = asyncio.create_task(tool.func(graph=GRAPH))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert backend.disposed and not list(tmp_path.iterdir())

    asyncio.run(scenario())


def test_oversized_artifact_is_not_delivered(tmp_path):
    class Oversized(DiagramSandbox):
        async def exec(self, command, *, working_directory, timeout):
            result = await super().exec(
                command, working_directory=working_directory, timeout=timeout
            )
            if command[3] == "render":
                directory = self._working_directory(working_directory)
                self.contents[f"{directory}/azure-diagram.png"] = b"x" * (8 * 1024 * 1024 + 1)
            return result

    tool, backend = attach(Oversized(), tmp_path)
    answer = asyncio.run(tool.func(graph=GRAPH))
    assert answer[0].text != COMPLETED_TEXT
    assert backend.disposed and not list(tmp_path.iterdir())


def test_old_artifact_cannot_satisfy_a_later_missing_output(tmp_path):
    sandbox = DiagramSandbox()
    tool, backend = attach(sandbox, tmp_path)
    first = asyncio.run(tool.func(graph=GRAPH))
    assert first[0].text == COMPLETED_TEXT
    sandbox.output = False
    second = asyncio.run(tool.func(graph=GRAPH))
    assert second[0].text != COMPLETED_TEXT
    assert len(backend.disposed) == 2


def test_cleanup_failure_is_reported_to_the_host(tmp_path, caplog):
    tool, backend = attach(DiagramSandbox(), tmp_path)
    backend.dispose_error = RuntimeError("failed cleanup")
    asyncio.run(tool.func(graph=GRAPH))
    assert backend.disposed
    assert "the call's sandbox was not disposed" in caplog.text
