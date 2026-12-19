"""Versioned graph contract shared by the host and the fixed guest runner."""

from __future__ import annotations

import json
import re
from typing import Literal, NotRequired, TypedDict, cast

DIAGRAMS_VERSION = "0.25.1"
MAX_INPUT_BYTES = 64 * 1024
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
MAX_DIAGNOSTIC = 2000
MAX_AXIS = 4096
MAX_PIXELS = 12_000_000

# Only these module/class pairs can be loaded in the guest.
CATALOG: dict[str, tuple[str, str]] = {
    "app-service": ("compute", "AppServices"),
    "functions": ("compute", "FunctionApps"),
    "aks": ("compute", "KubernetesServices"),
    "container-apps": ("compute", "ContainerApps"),
    "container-registry": ("compute", "ContainerRegistries"),
    "virtual-machine": ("compute", "VirtualMachine"),
    "application-gateway": ("network", "ApplicationGateway"),
    "front-door": ("network", "FrontDoors"),
    "load-balancer": ("network", "LoadBalancers"),
    "virtual-network": ("network", "VirtualNetworks"),
    "firewall": ("network", "Firewall"),
    "private-endpoint": ("network", "PrivateEndpoint"),
    "cosmos-db": ("database", "CosmosDb"),
    "sql-database": ("database", "SQLDatabases"),
    "postgresql": ("database", "DatabaseForPostgresqlServers"),
    "redis": ("database", "CacheForRedis"),
    "blob-storage": ("storage", "BlobStorage"),
    "data-lake": ("storage", "DataLakeStorage"),
    "service-bus": ("integration", "ServiceBus"),
    "event-grid": ("integration", "EventGridTopics"),
    "api-management": ("integration", "APIManagement"),
    "logic-apps": ("integration", "LogicApps"),
    "key-vault": ("security", "KeyVaults"),
    "entra-id": ("identity", "AzureActiveDirectory"),
}


class DiagramNode(TypedDict):
    """One service instance; group names an optional containing cluster."""

    id: str
    service: str
    label: str
    group: NotRequired[str]


class DiagramGroup(TypedDict):
    """A named cluster, optionally nested inside another cluster."""

    id: str
    label: str
    parent: NotRequired[str]


class DiagramEdge(TypedDict):
    """A directed relationship between service instances."""

    source: str
    target: str
    label: NotRequired[str]
    style: NotRequired[Literal["solid", "dashed", "dotted"]]


class AzureDiagram(TypedDict):
    """Schema version 1: a service graph rendered to one PNG."""

    version: Literal[1]
    title: str
    nodes: list[DiagramNode]
    edges: list[DiagramEdge]
    groups: NotRequired[list[DiagramGroup]]


class GraphError(ValueError):
    """The request is outside the supported graph contract."""


def _object(value: object, required: set[str], optional: set[str]) -> dict[str, object]:
    if not isinstance(value, dict):
        raise GraphError("Graph entries must be objects")
    row = cast(dict[str, object], value)
    if not required <= row.keys() or row.keys() - required - optional:
        raise GraphError("Missing or unsupported graph fields")
    return row


def _label(value: object) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 144:
        raise GraphError("Labels must contain 1 to 144 characters")
    lines = value.split("\n")
    if len(lines) > 3 or any(len(line) > 48 for line in lines):
        raise GraphError("Labels allow at most three lines of 48 characters")
    if any((ord(char) < 32 and char != "\n") or 127 <= ord(char) <= 159 for char in value):
        raise GraphError("Labels cannot contain control characters")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise GraphError("Labels must be valid UTF-8") from exc


def _id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,47}", value):
        raise GraphError("IDs must start with a letter and use up to 48 letters, digits, _ or -")
    return value


def _rows(value: object, maximum: int) -> list[object]:
    if not isinstance(value, list):
        raise GraphError(f"Expected a list of at most {maximum} entries")
    rows = cast(list[object], value)
    if len(rows) > maximum:
        raise GraphError(f"Expected a list of at most {maximum} entries")
    return rows


def validate_graph(value: object) -> AzureDiagram:
    """Reject unknown fields, invalid references, cycles and unsupported service IDs."""
    graph = _object(value, {"version", "title", "nodes", "edges"}, {"groups"})
    if type(graph["version"]) is not int or graph["version"] != 1:
        raise GraphError("Graph version must be 1")
    _label(graph["title"])
    groups: dict[str, str | None] = {}
    for item in _rows(graph.get("groups", []), 16):
        group = _object(item, {"id", "label"}, {"parent"})
        identifier = _id(group["id"])
        if identifier in groups:
            raise GraphError("Duplicate group ID")
        _label(group["label"])
        groups[identifier] = _id(group["parent"]) if "parent" in group else None
    for identifier in groups:
        seen: set[str] = set()
        parent: str | None = identifier
        while parent is not None:
            if parent not in groups or parent in seen or len(seen) == 3:
                raise GraphError("Groups require existing parents, no cycles and depth at most 3")
            seen.add(parent)
            parent = groups[parent]
    nodes: set[str] = set()
    for item in _rows(graph["nodes"], 60):
        node = _object(item, {"id", "service", "label"}, {"group"})
        identifier = _id(node["id"])
        if identifier in nodes or identifier in groups:
            raise GraphError("Node and group IDs must be unique")
        nodes.add(identifier)
        _label(node["label"])
        if not isinstance(node["service"], str) or node["service"] not in CATALOG:
            raise GraphError("Unknown service ID; use the installed Azure service catalog")
        if "group" in node and _id(node["group"]) not in groups:
            raise GraphError("Node group does not exist")
    if not nodes:
        raise GraphError("Supply at least one node")
    for item in _rows(graph["edges"], 120):
        edge = _object(item, {"source", "target"}, {"label", "style"})
        if _id(edge["source"]) not in nodes or _id(edge["target"]) not in nodes:
            raise GraphError("Edge endpoints must name existing nodes")
        if "label" in edge:
            _label(edge["label"])
        if edge.get("style", "solid") not in ("solid", "dashed", "dotted"):
            raise GraphError("Edge style must be solid, dashed or dotted")
    return cast(AzureDiagram, graph)


def encode_graph(value: object) -> str:
    """Validate and serialize without permitting Python objects or unbounded extra fields."""
    graph = validate_graph(value)
    encoded = json.dumps(graph, ensure_ascii=False, allow_nan=False)
    if len(encoded.encode("utf-8")) > MAX_INPUT_BYTES:
        raise GraphError("Graph exceeds the 64 KiB input limit")
    return encoded
