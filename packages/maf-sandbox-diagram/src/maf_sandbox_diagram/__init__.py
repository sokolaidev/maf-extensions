"""Azure architecture PNGs using sandboxed Python Diagrams and native Graphviz."""

import warnings as _warnings
from contextlib import suppress as _suppress

from ._graph import CATALOG, AzureDiagram, DiagramEdge, DiagramGroup, DiagramNode
from ._tool import (
    AZURE_DIAGRAM_KIND,
    CREATE_AZURE_DIAGRAM_TOOL_NAME,
    azure_diagram_sandbox_spec,
    make_azure_diagram_tools,
)

__all__ = [
    "AZURE_DIAGRAM_KIND",
    "CATALOG",
    "CREATE_AZURE_DIAGRAM_TOOL_NAME",
    "AzureDiagram",
    "DiagramEdge",
    "DiagramGroup",
    "DiagramNode",
    "MafSandboxDiagramExperimentalWarning",
    "azure_diagram_sandbox_spec",
    "make_azure_diagram_tools",
]


class MafSandboxDiagramExperimentalWarning(UserWarning):
    """Warning category for the experimental Azure diagram kind."""


def _warn_experimental() -> None:
    # Hosts that promote warnings to errors must still be able to import the kind.
    with _suppress(MafSandboxDiagramExperimentalWarning):
        _warnings.warn(
            "maf_sandbox_diagram is experimental and may change or be removed without notice.",
            category=MafSandboxDiagramExperimentalWarning,
            stacklevel=2,
        )


_warn_experimental()
