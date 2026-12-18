import json
from pathlib import Path

import pytest


@pytest.fixture
def graph_type(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("VERITASGRAPH_DB", str(tmp_path / "studio.db"))
    from veritasgraph.research import ResearchGraph

    return ResearchGraph


def test_source_identity_and_isolation(graph_type):
    graph = graph_type(chat=lambda _: '{"entities":[{"name":"Orbit"}]}')
    graph.index("doc_a#0", "Notes", "Orbit")
    graph.source("doc_a#0")["text"] = "changed"
    with pytest.raises(ValueError, match="Duplicate"):
        graph.index("doc_a#0", "Other", "replacement")
    assert graph.source("doc_a#0")["text"] == "Orbit"
    with pytest.raises(KeyError):
        graph_type(chat=lambda _: "").source("doc_a#0")
    with pytest.raises(ValueError):
        graph.index("not-citable", "Notes", "Orbit")


def test_unretrieved_citation_is_not_grounded(graph_type):
    replies = iter(['{"entities":[{"name":"Orbit"}]}', 'Unknown [doc_other#0]'])
    graph = graph_type(chat=lambda _: next(replies))
    graph.index("doc_a#0", "Notes", "Orbit")
    result = graph.query("Orbit?")
    assert result["retrieved_source_ids"] == ["doc_a#0"]
    assert result["unknown_citations"] == ["doc_other#0"]
    assert not result["grounded"] and not result["citations"]


def test_reviewer_case(graph_type):
    from examples.joss.run import run

    run()


def test_fixture_license():
    corpus = Path(__file__).parents[1] / "examples/joss/corpus.json"
    assert json.loads(corpus.read_text(encoding="utf-8"))["license"] == "CC0-1.0"