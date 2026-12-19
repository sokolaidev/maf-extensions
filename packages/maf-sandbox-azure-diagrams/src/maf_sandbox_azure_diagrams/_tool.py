"""One graph-to-PNG call using the router's execution and artifact contracts."""

from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Awaitable, Callable
from importlib.resources import files
from typing import Annotated, Any, Literal

from maf_sandbox import (
    CallerContext,
    Capability,
    DeclaredOutput,
    Egress,
    IsolationScope,
    OsFamily,
    OutputSink,
    SandboxRouter,
    SandboxSpec,
    SourceIntegrity,
    TransferLimits,
    collect_outputs,
    error_detail,
)
from maf_sandbox.maf import SandboxResult, SandboxToolSession, sandboxed_tool
from pydantic import BeforeValidator

from ._graph import (
    CATALOG,
    MAX_DIAGNOSTIC,
    MAX_OUTPUT_BYTES,
    AzureDiagram,
    GraphError,
    encode_graph,
    validate_graph,
)

AZURE_DIAGRAM_KIND = "azure-diagrams"
CREATE_AZURE_DIAGRAM_TOOL_NAME = "create_azure_diagram"
_LOGGER = logging.getLogger(__name__)
_FAILED = "The diagram could not be completed."
_REFUSED = "The graph is outside the supported diagram contract."
_PREREQUISITES = (
    "The sandbox needs the prepared Diagrams runtime, native Graphviz with PNG support, "
    "local icons and fonts. Provision these outside tool calls."
)
_DELIVERY = "Collection or delivery of the diagram PNG failed."
_TIMEOUT = "The diagram runtime exceeded its execution deadline."
_FIXED_SENTENCES = (_FAILED, _REFUSED, _PREREQUISITES, _DELIVERY, _TIMEOUT)


def _programs() -> dict[str, str]:
    root = files("maf_sandbox_azure_diagrams")
    return {
        "runner.py": root.joinpath("_runner.py").read_text(encoding="utf-8"),
        "_graph.py": root.joinpath("_graph.py").read_text(encoding="utf-8"),
    }


def azure_diagram_sandbox_spec(image: str | None = None) -> SandboxSpec:
    """Require a disposable POSIX runtime with native execution and closed egress."""
    digest = hashlib.sha256("".join(_programs().values()).encode()).hexdigest()
    return SandboxSpec(
        kind=AZURE_DIAGRAM_KIND,
        image=image,
        isolation_scope=IsolationScope.CALL,
        requires=frozenset({Capability.EXEC, Capability.FILES_IN, Capability.FILES_OUT}),
        requires_os_family=OsFamily.POSIX,
        egress=Egress.CLOSED,
        egress_allow=(),
        outputs_named_at_call_time=True,
        execution_contract=f"azure-diagrams-v1:{digest}",
        files_out=TransferLimits(
            max_bytes_per_file=MAX_OUTPUT_BYTES, max_total_bytes=MAX_OUTPUT_BYTES, max_files=1
        ),
    )


def make_azure_diagram_tools(
    router: SandboxRouter | None,
    agent_id: str,
    context: CallerContext,
    sink: OutputSink,
    *,
    image: str | None = None,
    direction: Literal["TB", "LR"] = "LR",
    exec_timeout_seconds: float = 60,
    argument_integrity: SourceIntegrity | None = None,
) -> list[Any]:
    """Attach create_azure_diagram(graph), delivering one PNG through the host's sink.

    The sandbox must already contain the prepared runtime. Every call probes prerequisites
    inside that sandbox before staging graph data; no successful preflight is cached.
    """
    if direction not in {"TB", "LR"}:
        raise ValueError("direction must be TB or LR")
    if (
        type(exec_timeout_seconds) not in (int, float)
        or not math.isfinite(exec_timeout_seconds)
        or not 1 <= exec_timeout_seconds <= 300
    ):
        raise ValueError("exec_timeout_seconds must be finite and in [1, 300]")
    return sandboxed_tool(
        lambda session: _create_tool(session, sink, direction, exec_timeout_seconds),
        router=router,
        agent_id=agent_id,
        context=context,
        spec=azure_diagram_sandbox_spec(image),
        name=CREATE_AZURE_DIAGRAM_TOOL_NAME,
        approval_mode="never_require",
        source_integrity=SourceIntegrity.UNTRUSTED,
        argument_integrity=argument_integrity,
        result_contract=True,
        fixed_sentences=_FIXED_SENTENCES,
        verdicts=("created", "refused"),
        output_sink=sink,
        logger=_LOGGER,
    )


def _create_tool(
    session: SandboxToolSession, sink: OutputSink, direction: str, timeout: float
) -> Callable[..., Awaitable[SandboxResult]]:
    async def create_azure_diagram(
        graph: Annotated[AzureDiagram, BeforeValidator(validate_graph)],
    ) -> SandboxResult:
        """Create a new architecture PNG directly from services, groups and connections.

        Prefer this tool for a fresh architecture PNG when this catalog and graph schema fit.
        Python Diagrams and Graphviz handle layout and PNG export in one call: this is easier
        when you do not need an editable draw.io document. Draw.io also has Azure icons and
        PNG export. Use create_drawio for editable .drawio output or draw.io-specific geometry
        and styling; use export_drawio for an existing stored draw.io document.

        Supply version=1, title, nodes and edges; groups are optional. Nodes have unique id,
        service and label, and optional group. Groups have id, label and optional parent.
        Edges have source and target node IDs, optional label, and solid/dashed/dotted style.
        Limits: 60 nodes, 120 edges, 16 groups nested at most 3 levels, 64 KiB input.
        Labels allow three lines of 48 characters each. Use short labels and group related
        services; split dense systems into separate diagrams. Unknown services, unsupported
        glyphs and graphs exceeding the PNG size budget are refused. No arbitrary Python,
        DOT, image URLs, paths or additional style fields are accepted.

        Example: {"version":1,"title":"Web application","nodes":[
        {"id":"web","service":"app-service","label":"Web"},
        {"id":"db","service":"sql-database","label":"Database"}],
        "edges":[{"source":"web","target":"db","label":"SQL"}]}.

        The result contains a saved PNG reference. Rendering does not validate architecture.

        Args:
            graph: Version 1 Azure service graph using the catalog below.
        """
        try:
            data = encode_graph(graph)
        except (GraphError, TypeError, ValueError, RecursionError) as exc:
            return SandboxResult(
                completed=True,
                verdict="refused",
                trusted_output=(_REFUSED,),
                output=(str(exc)[:MAX_DIAGNOSTIC],),
            )
        key = session.key()
        if isinstance(key, str):
            return SandboxResult(completed=False, trusted_output=(key,))
        sandbox = await session.acquire(key)
        if isinstance(sandbox, str):
            return SandboxResult(completed=False, trusted_output=(sandbox,))
        guest_directory = session.guest_call_path()
        call_id = guest_directory.rsplit("/", 1)[-1]
        preflight = True
        try:
            for name, program in _programs().items():
                await sandbox.write_file(name, program, working_directory=guest_directory)
            probe_seconds = min(15.0, timeout / 3)
            result = await sandbox.exec(
                ["python3", "-I", "runner.py", "probe", "--timeout", str(probe_seconds * 0.9)],
                working_directory=guest_directory,
                timeout=probe_seconds,
            )
            if result.exit_code == 0:
                preflight = False
                await sandbox.write_file("graph.json", data, working_directory=guest_directory)
                render_seconds = timeout - probe_seconds
                result = await sandbox.exec(
                    [
                        "python3",
                        "-I",
                        "runner.py",
                        "render",
                        "--direction",
                        direction,
                        "--timeout",
                        str(render_seconds * 0.9),
                    ],
                    working_directory=guest_directory,
                    timeout=render_seconds,
                )
        except TimeoutError:
            return SandboxResult(completed=False, trusted_output=(_TIMEOUT,))
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("Azure diagram execution failed: %s", error_detail(exc))
            return SandboxResult(
                completed=False, trusted_output=(_PREREQUISITES if preflight else _FAILED,)
            )
        if result.exit_code != 0:
            diagnostic = result.stdout if result.producer_owns_stderr else result.stderr
            refused = not preflight and result.exit_code == 2
            return SandboxResult(
                completed=refused,
                verdict="refused" if refused else None,
                trusted_output=(_PREREQUISITES if preflight else _REFUSED if refused else _FAILED,),
                output=((diagnostic or "The guest returned no diagnostic")[:MAX_DIAGNOSTIC],),
            )
        try:
            landed = await collect_outputs(
                sandbox,
                session.spec,
                sink=sink,
                outputs=(
                    DeclaredOutput(
                        path=f"{call_id}/azure-diagram.png",
                        name="azure-diagram.png",
                        media_type="image/png",
                    ),
                ),
                call_id=call_id,
                observer=session.observer,
                key=key,
            )
            if len(landed) != 1:
                raise ValueError("Expected exactly one PNG")
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("Azure diagram delivery failed: %s", error_detail(exc))
            return SandboxResult(completed=False, trusted_output=(_DELIVERY,))
        return SandboxResult(
            completed=True, verdict="created", output=tuple(item.display for item in landed)
        )

    create_azure_diagram.__doc__ = (
        f"{create_azure_diagram.__doc__}\nService IDs: {', '.join(CATALOG)}."
        f" Configured layout direction: {direction}."
    )
    return create_azure_diagram
