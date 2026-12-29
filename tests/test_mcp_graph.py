"""Graph roadmap contract through stdio, Studio HTTP, JSON-RPC and the UI."""

import base64
import json
import os
import subprocess
import sys
import time

from playwright.sync_api import expect
from studio_api.tests import test_e2e_playwright as studio

server, playwright_ctx, api, page = (
    studio.server,
    studio.playwright_ctx,
    studio.api,
    studio.page,
)


def session(tmp_path, mode, requests):
    env = dict(
        os.environ,
        STUDIO_DATA_DIR=str(tmp_path),
        VERITASGRAPH_DB=str(tmp_path / "graph.db"),
        VERITASGRAPH_MCP_MODE=mode,
        PYTHONDONTWRITEBYTECODE="1",
    )
    messages = [
        dict(jsonrpc="2.0", id=i, method=method, params=params)
        for i, (method, params) in enumerate(requests)
    ]
    reply = subprocess.run(
        [sys.executable, "-m", "veritasgraph_mcp"],
        env=env,
        text=True,
        input="".join(json.dumps(msg) + "\n" for msg in messages),
        capture_output=True,
        check=True,
        timeout=45,
    )
    return [json.loads(line) for line in reply.stdout.splitlines()]


def call(name, /, **kwargs):
    return "tools/call", dict(name="veritasgraph_" + name, arguments=kwargs)


def result(reply):
    assert not reply["result"]["isError"], reply
    return reply["result"]["structuredContent"]


def test_stdio_modes(tmp_path):
    for mode in ("read", "write", "admin"):
        listing, quality, index, config = session(
            tmp_path,
            mode,
            [
                ("tools/list", {}),
                ("resources/read", {"uri": "veritasgraph://quality"}),
                call("index_status"),
                call("automation_status"),
            ],
        )
        tools = {t["name"]: t for t in listing["result"]["tools"]}
        assert "veritasgraph_quality" in tools
        assert ("veritasgraph_ingest_media" in tools) == (mode == "admin")
        assert ("veritasgraph_export_package" in tools) == (mode == "admin")
        assert (
            "hybrid"
            in tools["veritasgraph_query"]["inputSchema"]["properties"]["strategy"][
                "enum"
            ]
        )
        assert json.loads(quality["result"]["contents"][0]["text"])["score"] is None
        assert result(index)["state"] == "missing"
        if mode == "admin":
            assert result(config)["config"]["trigger"] == "manual"
        else:
            assert config["error"]["code"] == -32601


def test_stdio_admin(tmp_path):
    graph = {"nodes": [{"id": "x", "name": "Acme"}], "edges": []}
    imported, quality, search, package, run, again, bad = session(
        tmp_path,
        "admin",
        [
            call("import_graph", graph=graph),
            call("quality"),
            call("search_entities", query="Acme", strategy="hybrid"),
            call("export_package"),
            call("run_automation", key="single"),
            call("run_automation", key="single"),
            call("ingest_media", name="test.pdf", content_base64="!*"),
        ],
    )
    result(imported)
    assert result(quality)["score"] == 80
    assert result(search)["retrieval"]["fallback"] == "missing_index"
    assert result(run)["run_id"] == result(again)["run_id"]
    assert bad["result"]["isError"]
    raw = result(package)["content_base64"]
    assert base64.b64decode(raw).startswith(b"PK")
    source, preview, denied, decision = session(
        tmp_path,
        "admin",
        [
            call("get_source", source_id=result(search)["source_ids"][0]),
            call("inspect_package", content_base64=raw),
            call("import_package", content_base64=raw, confirm=False),
            call("automation_action", run_id=result(run)["run_id"], action="reject"),
        ],
    )
    assert result(source)["text"]
    assert not result(preview)["applied"]
    assert denied["result"]["isError"]
    assert result(decision)["status"] == "canceled"


def test_bridge(api):
    direct = api.post("/mcp/tools/veritasgraph_quality", data={}).json()
    assert direct == api.get("/graphrag/quality").json()
    method, params = call("quality")
    reply = api.post(
        "/mcp/rpc", data=dict(jsonrpc="2.0", id=1, method=method, params=params)
    )
    assert result(reply.json()) == direct
    bad = api.post(
        "/mcp/tools/veritasgraph_query",
        data={"question": "test", "strategy": "missing"},
    )
    assert "error" in bad.json()


def test_explorer(page):
    page.get_by_role("button", name="Tools", exact=True).click()
    expect(page.locator("#mcpTool")).to_have_value("veritasgraph_quality")
    page.locator("#mcpRun").click()
    expect(page.locator("#mcpResult")).to_contain_text("graph_revision")
    page.locator("#mcpTool").select_option("veritasgraph_query")
    page.locator("#mcpFields [name=question]").fill("Acme")
    page.locator("#mcpFields [name=strategy]").select_option("hybrid")
    page.locator("#mcpRun").click()
    expect(page.locator("#mcpResult")).to_contain_text('"requested": "hybrid"')
    page.get_by_role("button", name="Knowledge Graph", exact=True).click()
    page.locator("#graphOps summary").click()
    expect(page.locator("#graphIndexState")).to_contain_text("Search index")


def test_admin_bridge_shared_state(tmp_path, monkeypatch):
    """Exercise the same graph and background jobs over MCP and Studio."""
    monkeypatch.setenv("VERITASGRAPH_DB", str(tmp_path / "admin.db"))
    monkeypatch.setenv("STUDIO_AUTH", "on")
    monkeypatch.setenv("VERITASGRAPH_MCP_MODE", "admin")
    viewer, admin = "v" * 32, "a" * 32
    monkeypatch.setenv("STUDIO_API_TOKENS", f"{viewer}:viewer,{admin}:admin")
    monkeypatch.setenv("STUDIO_DATA_DIR", str(tmp_path))
    from fastapi.testclient import TestClient
    from studio_api import main
    from studio_api import graphrag_engine as ge
    from studio_api.routes import operations, graphrag
    from veritasgraph import hybrid

    graph = ge.GraphRAGEngine()
    for module in (ge, operations, graphrag, main):
        monkeypatch.setattr(module, "engine", graph)
    monkeypatch.setattr(hybrid, "embed", lambda docs, *args: [(1.0, 0.0) for _ in docs])
    monkeypatch.setattr(
        graph,
        "extract_chunk",
        lambda *a, **kw: {"entities": [{"name": "Acme", "type": "company"}]},
    )
    with TestClient(main.app) as client:
        client.headers["Authorization"] = "Bearer " + viewer
        base = "/mcp/tools/veritasgraph_"
        assert client.post(base + "reindex", json={}).status_code == 403
        assert client.post(base + "export_package", json={}).status_code == 403
        client.headers["Authorization"] = "Bearer " + admin
        payload = {
            "name": "sample.txt",
            "content_base64": base64.b64encode(b"Acme owns Beacon").decode(),
        }
        job = client.post(base + "ingest_media", json=payload).json()

        for _ in range(100):
            state = client.get("/graphrag/ops/media/" + job["id"]).json()
            if state["status"] == "completed":
                break
            time.sleep(0.02)
        assert state["status"] == "completed", state
        assert (
            client.post(base + "media_status", json={"job_id": job["id"]}).json()
            == state
        )
        assert client.post(base + "reindex", json={}).json()["sources"] == 1
        assert client.post(base + "index_status", json={}).json()["state"] == "ready"
        sid = next(iter(graph.sources))
        monkeypatch.setattr(graph, "_chat", lambda *a: f"Acme [{sid}]")
        answer = client.post(
            base + "query", json={"question": "Acme", "strategy": "hybrid"}
        ).json()
        assert answer["retrieval"]["strategy"] == "hybrid"
        assert answer["citations"][0]["locator"]["method"] == "text"
        raw = client.post(base + "export_package", json={}).json()["content_base64"]
        assert client.delete("/graphrag/graph").is_success
        assert client.post(base + "index_status", json={}).json()["state"] == "stale"
        assert client.post(
            base + "import_package", json={"content_base64": raw, "confirm": True}
        ).json()["applied"]
        assert client.get("/graphrag/graph").json()["stats"]["sources"] == 1
