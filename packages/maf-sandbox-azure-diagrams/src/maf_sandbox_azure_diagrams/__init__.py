"""Azure architecture PNGs using sandboxed Python Diagrams and native Graphviz."""

import warnings as _warnings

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
    "MafSandboxAzureDiagramsExperimentalWarning",
    "azure_diagram_sandbox_spec",
    "make_azure_diagram_tools",
]


class MafSandboxAzureDiagramsExperimentalWarning(UserWarning):
    """Warning category for the experimental Azure diagram kind."""


def _warn_experimental() -> None:
    try:
        _warnings.warn(
            "maf_sandbox_azure_diagrams is experimental and may change or be removed "
            "without notice.",
            category=MafSandboxAzureDiagramsExperimentalWarning,
            stacklevel=2,
        )
    except MafSandboxAzureDiagramsExperimentalWarning:
        pass


_warn_experimental()
