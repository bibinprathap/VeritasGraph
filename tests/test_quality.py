import json
from copy import deepcopy

from playwright.sync_api import expect

from studio_api.tests import test_e2e_playwright as studio
from veritasgraph import cli
from veritasgraph.ontology import Vocabulary
from veritasgraph.quality import score_graph

api, playwright_ctx, server, page = (
    studio.api,
    studio.playwright_ctx,
    studio.server,
    studio.page,
)


def test_diagnostics():
    entities = {
        "a": {"name": "Acme", "sources": ["s", "gone"], "type": "org"},
        "b": {"name": "ACME", "sources": ["s"]},
        "c": {},
    }
    edges = {
        "r": {"source": "a", "target": "b", "sources": ["s"]},
        "bad": {"source": "a", "target": "gone"},
    }
    vocab = Vocabulary(types={"org": "org"}, type_names=["org"])
    args = (entities, edges, {"s": {}}, 7, vocab)
    original = deepcopy(args)
    report = score_graph(*args)
    assert args == original
    assert report == score_graph(*args)
    assert {f["reason"] for f in report["findings"]} == {
        "unsupported_edge",
        "missing_evidence",
        "broken_reference",
        "invalid_endpoint",
        "isolated_entity",
        "duplicate_candidate",
        "uncertified_type",
    }
    assert report["metrics"]["ontology"]["excluded"] == 2
    assert report["metrics"]["connectivity"]["affected_ids"] == ["c"]
    assert report["score"] == 52.33


def test_cli(monkeypatch, capsys):
    class Engine:
        def quality(self):
            return score_graph({}, {}, {}, 0)

    monkeypatch.setattr(cli, "_engine", Engine)
    assert cli.main(["quality"]) == 0
    assert json.loads(capsys.readouterr().out)["score"] is None


def test_repair_and_studio(api, page, server):
    def get(path):
        response = api.get("/graphrag/" + path)
        assert response.ok, response.text()
        return response.json()

    def upload(nodes, edges):
        assert api.post(
            "/graphrag/import",
            data={
                "graph": {
                    "nodes": [{"id": n, "name": n} for n in nodes],
                    "edges": edges,
                }
            },
        ).ok

    assert api.delete("/graphrag/graph").ok
    assert get("quality")["score"] is None
    upload(["Acme"], [])
    before = get("export")
    first = get("quality")
    assert first["score"] == 80
    assert get("quality") == first
    assert get("export") == before
    page.goto(server["base"] + "/studio", wait_until="domcontentloaded")
    page.get_by_role("button", name="Knowledge Graph", exact=True).click()
    page.locator("#qualityRun").click()
    expect(page.locator("#qualityReport")).to_contain_text("isolated entity")
    page.locator("#qualityOrder").click()
    page.get_by_text("Inspect evidence", exact=True).click()
    expect(page.locator("#qualityEvidence")).to_contain_text("Imported")
    upload(["Acme", "Beacon"], [{"source": "Acme", "target": "Beacon", "type": "owns"}])
    final = get("quality")
    assert final["graph_revision"] > first["graph_revision"]
    assert final["score"] == 100
    assert not final["findings"]
    page.locator("#qualityRun").click()
    expect(page.locator("#qualityReport")).to_contain_text("100 / 100")


def test_partial_evidence_and_certified_aliases():
    vocab = Vocabulary(predicate_names=["owns"], predicates={"holds": "owns"})
    entities = {"x": {"sources": ["s", "missing"]}, "y": {"sources": ["s"]}}
    edge = {"source": "x", "target": "y", "predicate": "holds", "sources": ["s"]}
    report = score_graph(entities, {"e": edge}, {"s": {}}, 9, vocab)
    assert report["score"] == 100
    assert report["findings"][0]["missing"] == ["missing"]
    assert report["metrics"]["ontology"]["excluded"] == 2
    edge["predicate"] = "unknown"
    report = score_graph(entities, {"e": edge}, {"s": {}}, 9, vocab)
    assert report["score"] == 80
    assert report["metrics"]["ontology"]["affected_ids"] == ["e"]
