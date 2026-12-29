import io
import time
import zipfile
import pytest
from playwright.sync_api import expect
from studio_api.tests import test_e2e_playwright as studio
from veritasgraph import hybrid, media, packages, governance

server, playwright_ctx, api, page = (
    studio.server,
    studio.playwright_ctx,
    studio.api,
    studio.page,
)
OPS = "/graphrag/ops/"


@pytest.fixture
def graph(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("VERITASGRAPH_DB", str(tmp_path / "source.db"))
    from studio_api.graphrag_engine import GraphRAGEngine

    engine = GraphRAGEngine()
    engine.import_graph(
        {
            "nodes": [{"id": "a", "name": "Beacon"}, {"id": "b", "name": "Acme"}],
            "edges": [{"source": "a", "target": "b", "type": "owns"}],
        },
        title="Acme Beacon",
    )
    return engine


@pytest.fixture
def target(graph, monkeypatch, tmp_path):
    monkeypatch.setenv("VERITASGRAPH_DB", str(tmp_path / "target.db"))
    return type(graph)()


def test_hybrid(graph, monkeypatch):
    monkeypatch.setattr(hybrid, "embed", lambda docs, *args: [(1.0, 0.0) for _ in docs])
    assert (
        hybrid.retrieve(graph, "Acme", 2, 10, "hybrid")["retrieval"]["fallback"]
        == "missing_index"
    )
    hybrid.rebuild(graph)
    sid = next(iter(graph.sources))
    monkeypatch.setattr(graph, "_chat", lambda *args: f"Beacon [{sid}]")
    result = graph.query("Acme", "test", strategy="hybrid")
    assert result["grounded"]
    assert result["retrieval"]["ranks"][sid]["graph"] == 1
    assert (
        governance.get_answer(graph.store, result["answer_id"])["evidence"]["retrieval"]
        == result["retrieval"]
    )
    assert graph.query("Acme", "test", strategy="hybrid", mode="governed")["abstained"]
    assert graph.query("unknown_name", "test", strategy="hybrid")["abstained"]
    assert (
        hybrid.retrieve(graph, "Acme", 2, 10, "lexical_vector")["retrieval"]["strategy"]
        == "lexical_vector"
    )
    monkeypatch.setattr(
        hybrid, "embed", lambda *args: (_ for _ in ()).throw(TimeoutError())
    )
    assert (
        hybrid.retrieve(graph, "Acme", 2, 10, "hybrid")["retrieval"]["fallback"]
        == "timeout"
    )
    graph.import_graph({"nodes": [{"id": "z", "name": "Zulu"}]})
    assert (
        hybrid.retrieve(graph, "Acme", 2, 10, "hybrid")["retrieval"]["fallback"]
        == "stale_index"
    )


def test_cycles():
    nodes = ["a", "b", "c", "d"]
    edges = [dict(source=a, target=b) for a, b in ["ab", "bc", "ca"]]
    scores = hybrid.pagerank(nodes, edges, ["a"], time.monotonic() + 1)
    assert scores["a"] > scores["b"] > scores["d"] == 0
    assert sum(scores.values()) == pytest.approx(1)
    assert hybrid.pagerank(nodes, edges, [], 0) == {}


def test_roundtrip(graph, target):
    graph.ontology.upsert_type("company")
    graph.ontology.upsert_term("Acme", entity_ids=list(graph.entities))
    raw = packages.export(graph)
    assert not packages.transfer(target, raw)["applied"]
    assert not target.entities
    assert packages.transfer(target, raw, True)["applied"]
    assert target.export_graph() == graph.export_graph()
    assert target.quality()["score"] == graph.quality()["score"]
    assert target.ontology.snapshot()["terms"][0]["status"] == "proposed"
    assert not packages.transfer(target, raw, True)["applied"]
    assert governance.verify_audit(target.store)["ok"]


def test_rollback(graph, target, monkeypatch):
    raw = packages.export(graph)
    monkeypatch.setattr(
        governance, "record_audit", lambda *args: (_ for _ in ()).throw(RuntimeError())
    )
    with pytest.raises(RuntimeError):
        packages.transfer(target, raw, True)
    assert not target.export_graph()["entities"]
    assert target.store.is_empty()


def test_corruption(graph, target):
    raw = io.BytesIO(packages.export(graph))
    with zipfile.ZipFile(raw, "a") as z:
        z.writestr("../unexpected", "x")
    with pytest.raises(ValueError):
        packages.transfer(target, raw.getvalue(), True)
    assert target.store.is_empty()


def test_media(graph, monkeypatch, tmp_path):
    monkeypatch.setattr(
        graph,
        "extract_chunk",
        lambda *a, **kw: {"entities": [{"name": "Acme", "type": "org"}]},
    )
    raw = b"Acme owns Beacon"
    result = media.ingest(graph, "demo.txt", raw, "test", "reviewer")
    assert graph.sources[result["doc_id"] + "#0"]["locator"]["method"] == "text"
    assert media.ingest(graph, "again.txt", raw, "test", "reviewer")["duplicate"]
    p = tmp_path / "demo.txt"
    p.write_bytes(raw)
    assert len(packages.unpack(packages.export(graph, [p]))[1]["files"]) == 2
    with pytest.raises(InterruptedError):
        media.ingest(
            graph, "cancel.txt", b"hello", "test", "admin", cancel=lambda: True
        )
    with pytest.raises(ValueError):
        list(media.load("bad.bin", b"bad"))
    with pytest.raises(ValueError):
        list(media.load("empty.txt", b""))


def test_studio_controls(page):
    page.get_by_role("button", name="Knowledge Graph", exact=True).click()
    page.locator("#graphStrategy").select_option("hybrid")
    page.locator("#graphOps summary").click()
    expect(page.locator("#opsStep")).to_have_value("reindex")
    expect(page.locator("#packApply")).to_be_disabled()
    expect(page.locator("#opsRule")).to_have_value("review")


def test_workflow_gate(api):
    api.delete("/graphrag/graph")
    assert api.post(
        "/graphrag/import", data={"graph": {"nodes": [{"id": "a", "name": "Acme"}]}}
    ).ok

    def launch():
        response = api.post(OPS + "automation?key=once")
        assert response.ok, response.text()
        return response.json()

    run = launch()
    assert run["status"] == "suspended"
    assert launch()["run_id"] == run["run_id"]
    path = OPS + "automation/" + run["run_id"]
    assert (
        api.post("/workflows/runs/" + run["run_id"] + "/resume", data={}).status == 409
    )
    assert (
        api.post("/approvals/" + run["approval_id"] + "/approve", data={}).status == 409
    )
    assert api.post(path + "/reject").json()["status"] == "canceled"
    assert api.post(path + "/approve").status == 409
    assert api.put(OPS + "automation", data={"step": "unapproved"}).status == 400
    assert api.put(OPS + "automation", data={"retries": 50}).status == 422
    raw = api.get(OPS + "package").body()
    assert api.post(OPS + "package", data=raw).json()["additions"]["entities"] == 0
    assert api.post(OPS + "package", data=b"bad").status == 400


def test_plugin_contract(monkeypatch):
    import sys
    from types import SimpleNamespace
    from veritasgraph.extensions import registry

    def register(reg):
        reg.register(
            "loader", ".demo", "1", lambda raw: [(raw.decode(), {"method": "demo"})]
        )

    monkeypatch.setitem(
        sys.modules, "test_loader", SimpleNamespace(API_VERSION=1, register=register)
    )
    monkeypatch.setenv("VG_PLUGINS", "test_loader")
    registry.cache_clear()
    try:
        assert list(media.load("input.demo", b"hello")) == [
            ("hello", {"method": "demo"})
        ]
        with pytest.raises(ValueError):
            register(registry())
    finally:
        registry.cache_clear()


def test_archive_collision(graph, target):
    from copy import deepcopy

    rows = deepcopy(graph.export_graph())
    first = next(iter(rows["entities"].values()))
    first["name"] = "Other person"
    next(iter(rows["sources"].values()))["text"] = "Other source"
    target.store.write_rows(
        sources=rows["sources"].values(), entities=rows["entities"].values()
    )
    raw = packages.export(graph)
    result = packages.transfer(target, raw, True)
    assert result["id_map"]["entities"][first["id"]] != first["id"]
    assert len(target.sources) == 2
    assert not packages.transfer(target, raw, True)["applied"]
    assert target.entities[first["id"]]["name"] == "Other person"


def test_archive_digests_and_dangling_sources(graph, target):
    raw = packages.export(graph)
    for corrupt in (True, False):
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            payload = z.read("graph.json")
            manifest = z.read("manifest.json")
        import json

        data = json.loads(payload)
        next(iter(data["entities"].values()))["sources"] = ["missing"]
        payload = packages.encode(data)
        if not corrupt:
            m = json.loads(manifest)
            m["files"]["graph.json"] = packages.digest(payload)
            manifest = packages.encode(m)
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("graph.json", payload)
            z.writestr("manifest.json", manifest)
        with pytest.raises(ValueError, match="digest" if corrupt else "Dangling"):
            packages.transfer(target, out.getvalue(), True)
    assert target.store.is_empty()


def test_job_failure(api):
    result = api.post(OPS + "media?name=bad.bin&model=offline", data=b"bad")
    assert result.ok
    path = OPS + "media/" + result.json()["id"]
    for _ in range(40):
        state = api.get(path).json()
        if state["status"] == "failed":
            break
        time.sleep(0.025)
    assert state["status"] == "failed"
    assert "Unsupported" in state["error"]


def test_retry_and_authorization(graph, monkeypatch, tmp_path):
    import importlib
    from fastapi import HTTPException
    from starlette.requests import Request
    from studio_api.routes import operations as ops

    storage = importlib.import_module("studio_api.store")
    monkeypatch.setattr(storage, "_DATA_DIR", tmp_path)
    monkeypatch.setattr(storage, "_SNAPSHOT", tmp_path / "workspace.json")
    monkeypatch.setattr(ops, "engine", graph)
    monkeypatch.setattr(ops, "store", storage.StudioStore())
    request = Request({"type": "http", "method": "POST", "path": "/"})
    request.state.role = "viewer"
    with pytest.raises(HTTPException) as denied:
        ops.admin(request)
    assert denied.value.status_code == 403
    request.state.role = "admin"
    calls = []

    def flaky(engine, cancel):
        calls.append(1)
        if len(calls) < 3:
            raise ValueError()
        return {"ok": True}

    monkeypatch.setitem(ops.registry().entries, ("step", "flaky"), ("1", flaky))
    ops.configure(ops.Automation(step="flaky", retries=1), request)
    run = ops.trigger("event", "admin")
    assert run["status"] == "failed" and len(calls) == 2
    assert ops.decide(run["run_id"], "retry", request)["status"] == "completed"
    assert ops.trigger("event", "admin")["status"] == "completed" and len(calls) == 3
    assert ops.store.get_trace(run["trace_id"])["status"] == "completed"


def test_media_policy(graph, monkeypatch):
    from veritasgraph import pii

    monkeypatch.setattr(pii, "policy", lambda: "reject")
    before = graph.export_graph()
    with pytest.raises(pii.PIIRejected):
        media.ingest(graph, "test.txt", b"Email alice@example.org", "test", "admin")
    assert before == graph.export_graph()
