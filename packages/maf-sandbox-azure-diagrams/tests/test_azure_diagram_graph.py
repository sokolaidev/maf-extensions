"""The public graph boundary refuses unsupported data without interpreting code."""

from __future__ import annotations

import copy
import json

import pytest

from maf_sandbox_azure_diagrams._graph import CATALOG, GraphError, encode_graph, validate_graph

GRAPH = {
    "version": 1,
    "title": "Web application",
    "nodes": [
        {"id": "web", "service": "app-service", "label": "Résumé\nWeb", "group": "app"},
        {"id": "db", "service": "sql-database", "label": "Data", "group": "data"},
    ],
    "groups": [
        {"id": "app", "label": "Application"},
        {"id": "data", "label": "Data", "parent": "app"},
    ],
    "edges": [{"source": "web", "target": "db", "label": "SQL", "style": "dashed"}],
}


def test_nested_graph_roundtrips_unicode_without_mutation():
    graph = copy.deepcopy(GRAPH)
    assert json.loads(encode_graph(graph)) == GRAPH
    assert graph == GRAPH


@pytest.mark.parametrize(
    "change",
    [
        lambda g: g.update(version=True),
        lambda g: g.update(version=2),
        lambda g: g.update(direction="LR"),
        lambda g: g.update(image="https://example.test/a.png"),
        lambda g: g.update(nodes=[]),
        lambda g: g.update(nodes=g["nodes"] * 31),
        lambda g: g.update(edges=g["edges"] * 121),
        lambda g: g["nodes"][0].update(service="__import__('os')"),
        lambda g: g["nodes"][0].update(service=["app-service"]),
        lambda g: g["nodes"][0].update(id="../escape"),
        lambda g: g["nodes"][0].update(id="db"),
        lambda g: g["nodes"][0].update(id="app"),
        lambda g: g["nodes"][0].update(group="absent"),
        lambda g: g["nodes"][0].update(label="x" * 49),
        lambda g: g["nodes"][0].update(label="a\nb\nc\nd"),
        lambda g: g["nodes"][0].update(label="\x00"),
        lambda g: g["nodes"][0].update(label="\ud800"),
        lambda g: g["nodes"][0].update(label=""),
        lambda g: g["nodes"][0].update(path="/etc/passwd"),
        lambda g: g["edges"][0].update(target="missing"),
        lambda g: g["edges"][0].update(style="invis"),
        lambda g: g["edges"][0].update(color="red"),
        lambda g: g["groups"][0].update(parent="data"),
        lambda g: g["groups"][0].update(parent="missing"),
        lambda g: g["groups"].append(g["groups"][0]),
    ],
)
def test_invalid_graphs_are_rejected(change):
    graph = copy.deepcopy(GRAPH)
    change(graph)
    with pytest.raises(GraphError):
        validate_graph(graph)


@pytest.mark.parametrize("last_width", [47, 48])
def test_newlines_do_not_consume_the_label_character_budget(last_width):
    label = "\n".join(["a" * 48, "b" * 48, "c" * last_width])
    assert json.loads(encode_graph({**GRAPH, "title": label}))["title"] == label


def test_cluster_depth_is_bounded_even_when_parents_appear_later():
    graph = copy.deepcopy(GRAPH)
    graph["groups"] = [
        {"id": "data", "label": "Data", "parent": "app"},
        {"id": "app", "label": "App", "parent": "outer"},
        {"id": "outer", "label": "Outer"},
    ]
    validate_graph(graph)
    graph["groups"][-1]["parent"] = "extra"
    graph["groups"].append({"id": "extra", "label": "Extra"})
    with pytest.raises(GraphError, match="depth"):
        validate_graph(graph)


def test_cycles_and_duplicate_service_instances_are_supported():
    graph = copy.deepcopy(GRAPH)
    graph["nodes"][1]["service"] = "app-service"
    graph["edges"].append({"source": "db", "target": "web"})
    graph["edges"].append({"source": "web", "target": "web"})
    validate_graph(graph)
    assert "private-endpoint" in CATALOG
