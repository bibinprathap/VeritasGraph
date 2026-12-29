"""Authenticated MCP contracts and Studio browser journeys, no live models required."""

import base64
import json
import re
import secrets
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest
from playwright.sync_api import expect

from studio_api.tests import test_e2e_playwright as studio

playwright_ctx = studio.playwright_ctx
ROLES = {"viewer": "read", "editor": "write", "admin": "admin"}
READ = set(
    """check_answerable query search_entities get_entity get_graph get_ontology
search_terms get_term get_answer_receipt compile_status structured_search structured_get_term
structured_list_measures structured_ask quality get_source index_status""".split()
)
WRITE = {"ingest_document", "import_graph", "propose_term"}
ADMIN = set(
    """clear_graph reindex ingest_media media_status cancel_media export_package inspect_package
import_package automation_status configure_automation run_automation automation_action""".split()
)
ALLOWED = {"viewer": READ, "editor": READ | WRITE, "admin": READ | WRITE | ADMIN}
PREFIX = "veritasgraph_"
TOOLS = "/mcp/tools/" + PREFIX
GRAPH = {
    "nodes": [{"id": "a", "name": "Acme"}, {"id": "b", "name": "Beacon"}],
    "edges": [{"source": "a", "target": "b", "type": "owns"}],
}


class Model(BaseHTTPRequestHandler):
    """Stand in for Ollama while exercising Studio's actual HTTP clients."""

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/embed":
            reply = {"embeddings": [[1.0, 0.0] for _ in data["input"]]}
        elif self.path == "/api/chat":
            prompt = data["messages"][-1]["content"]
            if prompt.startswith("CONTEXT:"):
                sid = re.search(r"\[([a-z]+_[a-z0-9]+#\d+)\]", prompt).group(1)
                content = f"Acme owns Beacon [{sid}]"
            else:
                content = json.dumps(
                    {"entities": [{"name": "Acme", "type": "organization"}]}
                )
            reply = {"message": {"content": content}}
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(reply).encode())


@pytest.fixture(scope="module")
def tokens():
    return {role: secrets.token_hex(24) for role in ROLES}


@pytest.fixture(scope="module")
def server(tmp_path_factory, tokens):
    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        host = f"http://127.0.0.1:{model.server_port}"
        worker = threading.Thread(target=model.serve_forever, daemon=True)
        worker.start()
        try:
            yield from studio.serve_studio(
                tmp_path_factory.mktemp("mcp"),
                STUDIO_AUTH="on",
                STUDIO_API_TOKENS=",".join(f"{v}:{k}" for k, v in tokens.items()),
                VERITASGRAPH_MCP_MODE="admin",
                VERITASGRAPH_PII_POLICY="tag",
                VG_GRAPHRAG_CHAT="ollama",
                OLLAMA_HOST=host,
                VG_EMBED_HOST=host,
                VERITASGRAPH_COMPILE_INTERVAL="0",
                VG_PLUGINS="",
                NO_PROXY="127.0.0.1,localhost",
            )
        finally:
            model.shutdown()
            worker.join()


@pytest.fixture(scope="module")
def clients(server, tokens, playwright_ctx):
    contexts = {
        role: playwright_ctx.request.new_context(
            base_url=server["base"],
            extra_http_headers={"Authorization": "Bearer " + token},
        )
        for role, token in tokens.items()
    }
    yield contexts
    for ctx in contexts.values():
        ctx.dispose()


@pytest.fixture
def clean(clients):
    admin = clients["admin"]
    assert admin.delete("/graphrag/graph").ok
    return admin


@pytest.fixture(scope="module")
def browser(playwright_ctx):
    instance = playwright_ctx.chromium.launch(channel="chrome")
    yield instance
    instance.close()


@pytest.fixture
def explorer(browser, server, tokens):
    def open_as(role):
        page = browser.new_page()
        page.set_default_timeout(7000)
        page.route("https://**/*", lambda route: route.abort())
        page.add_init_script(
            f"sessionStorage.setItem('veritasgraph_studio_token', {json.dumps(tokens[role])})"
        )
        page.goto(server["base"] + "/studio", wait_until="domcontentloaded")
        page.get_by_role("button", name="Tools", exact=True).click()
        expect(page.locator("#mcpMode")).to_have_text(ROLES[role] + " mode")
        expect(page.locator("#mcpTool")).to_have_value(PREFIX + "quality")
        return page

    yield open_as
    for context in browser.contexts:
        context.close()


def rpc(ctx, method, **params):
    response = ctx.post(
        "/mcp/rpc",
        data={"jsonrpc": "2.0", "id": "case", "method": method, "params": params},
    )
    assert response.ok, response.text()
    obj = response.json()
    assert obj["jsonrpc"] == "2.0" and obj["id"] == "case"
    return obj


def call(ctx, tool, **args):
    response = ctx.post(TOOLS + tool, data={"arguments": args})
    assert response.ok, response.text()
    data = response.json()
    assert "error" not in data, data
    return data


@pytest.mark.parametrize("role", ROLES)
def test_discovery_across_transports(clients, role):
    ctx = clients[role]
    info = ctx.get("/mcp/").json()
    direct = ctx.get("/mcp/tools").json()["tools"]
    assert rpc(ctx, "tools/list")["result"]["tools"] == direct
    assert info["mode"] == ROLES[role]
    assert len(direct) == info["tool_count"] == len(ALLOWED[role])
    assert {t["name"] for t in direct} == {PREFIX + n for n in ALLOWED[role]}
    for tool in direct:
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert set(schema.get("required", [])) <= schema.get("properties", {}).keys()
        assert not any(k.startswith("_") for k in tool)


@pytest.mark.parametrize(
    "role,tool",
    [
        (r, t)
        for r in ("viewer", "editor")
        for t in sorted(ALLOWED["admin"] - ALLOWED[r])
    ],
)
def test_denied_on_http_and_rpc(clients, role, tool):
    ctx = clients[role]
    assert ctx.post(TOOLS + tool, data={}).status == 403
    assert (
        rpc(ctx, "tools/call", name=PREFIX + tool, arguments={})["error"]["code"]
        == -32601
    )


@pytest.mark.parametrize(
    "path", ["/mcp/", "/mcp/tools", "/mcp/resources", "/mcp/rpc", TOOLS + "quality"]
)
def test_auth_required(playwright_ctx, server, path):
    ctx = playwright_ctx.request.new_context(base_url=server["base"])
    try:
        method = ctx.post if path in ("/mcp/rpc", TOOLS + "quality") else ctx.get
        assert method(path).status == 401
    finally:
        ctx.dispose()


@pytest.mark.parametrize("resource", ["graph", "stats", "ontology", "quality", "index"])
def test_resource_parity(clients, resource):
    ctx = clients["viewer"]
    uri = "veritasgraph://" + resource
    assert uri in {
        row["uri"] for row in rpc(ctx, "resources/list")["result"]["resources"]
    }
    direct = ctx.get("/mcp/resources/read", params={"uri": uri}).json()
    assert rpc(ctx, "resources/read", uri=uri)["result"]["contents"] == [direct]
    assert direct["mimeType"] == "application/json"
    assert isinstance(json.loads(direct["text"]), dict)


@pytest.mark.parametrize(
    "version", ["2025-03-26", "2025-06-18", "2025-11-25", "2024-11-05"]
)
def test_handshake(clients, version):
    ctx = clients["viewer"]
    init = rpc(ctx, "initialize", protocolVersion=version)["result"]
    assert init["protocolVersion"] == version
    assert {"tools", "prompts", "resources"} <= init["capabilities"].keys()
    assert rpc(ctx, "ping")["result"] == {}


@pytest.mark.parametrize(
    "tool,args",
    [
        ("query", {"question": "Acme", "strategy": "bogus"}),
        ("query", {"question": "Acme", "max_depth": 5}),
        ("search_entities", {"query": "Acme", "max_nodes": 0}),
        ("get_source", {"source_id": "missing"}),
        ("get_answer_receipt", {"answer_id": "missing"}),
        ("quality", {"ignored": True}),
        ("inspect_package", {"content_base64": "!!!"}),
        ("import_package", {"content_base64": "YQ==", "confirm": False}),
        ("configure_automation", {"trigger": "scheduled", "interval": 1}),
        ("configure_automation", {"trigger": "manual", "step": "unknown"}),
        ("automation_action", {"action": "approve", "run_id": "absent"}),
        ("cancel_media", {"job_id": "absent"}),
        ("media_status", {"job_id": "absent"}),
    ],
)
def test_invalid_calls_are_tool_errors(clients, tool, args):
    reply = rpc(clients["admin"], "tools/call", name=PREFIX + tool, arguments=args)[
        "result"
    ]
    assert reply["isError"] is True
    assert reply["structuredContent"]["error"]
    assert json.loads(reply["content"][0]["text"]) == reply["structuredContent"]


@pytest.mark.parametrize("strategy", ["baseline", "lexical_vector", "hybrid"])
def test_citations_and_receipts(clean, clients, strategy):
    call(clients["editor"], "import_graph", graph=GRAPH)
    call(clean, "reindex")
    ctx = clients["viewer"]
    answer = call(ctx, "query", question="Who owns Beacon?", strategy=strategy)
    assert answer["grounded"] and not answer["abstained"]
    assert answer["retrieval"]["strategy"] == strategy
    sid = answer["citations"][0]["id"]
    assert call(ctx, "get_source", source_id=sid)["id"] == sid
    receipt = call(ctx, "get_answer_receipt", answer_id=answer["answer_id"])
    assert receipt["evidence"]["retrieval"] == answer["retrieval"]
    assert receipt["evidence"]["cited_source_ids"] == [sid]
    assert call(
        ctx, "query", question="Who owns Beacon?", strategy=strategy, mode="governed"
    )["abstained"]


def test_stale_index_fallback(clean):
    call(clean, "import_graph", graph=GRAPH)
    call(clean, "reindex")
    call(clean, "import_graph", graph={"nodes": [{"name": "Extra", "id": "x"}]})
    assert call(clean, "index_status")["state"] == "stale"
    assert (
        call(clean, "search_entities", query="Acme", strategy="hybrid")["retrieval"][
            "fallback"
        ]
        == "stale_index"
    )


def test_media_job_and_redaction(clean, clients):
    raw = base64.b64encode(b"Acme contact alice@example.org").decode()

    def ingest():
        job = call(clean, "ingest_media", name="note.txt", content_base64=raw)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            row = call(clean, "media_status", job_id=job["id"])
            if row["status"] == "completed":
                return row["result"]
            assert row["status"] not in ("failed", "canceled"), row
            time.sleep(0.05)
        pytest.fail("Ingestion did not finish")

    sid = ingest()["doc_id"] + "#0"
    assert ingest()["duplicate"]
    assert "alice@example.org" in call(clean, "get_source", source_id=sid)["text"]
    assert (
        "alice@example.org"
        not in call(clients["viewer"], "get_source", source_id=sid)["text"]
    )


@pytest.mark.parametrize(
    "action,status",
    [("approve", "completed"), ("reject", "canceled"), ("cancel", "canceled")],
)
def test_review_gate(clean, action, status):
    call(clean, "import_graph", graph={"nodes": [{"id": "a", "name": "Acme"}]})
    key = uuid4().hex
    run = call(clean, "run_automation", key=key)
    assert run["status"] == "suspended"
    assert call(clean, "run_automation", key=key)["run_id"] == run["run_id"]
    final = call(clean, "automation_action", run_id=run["run_id"], action=action)
    assert final["status"] == status
    assert call(clean, "run_automation", key=key)["status"] == status


@pytest.mark.parametrize("role", ROLES)
def test_explorer_visibility(explorer, role):
    page = explorer(role)
    options = page.locator("#mcpTool option")
    assert {opt.get_attribute("value") for opt in options.all()} == {
        PREFIX + t for t in ALLOWED[role]
    }
    page.locator("#mcpTool").select_option(PREFIX + "query")
    expect(page.locator("#mcpFields [name=strategy]")).to_have_value("baseline")
    expect(page.locator("#mcpFields [name=question]")).to_have_attribute("required", "")
    with page.expect_response("**/mcp/tools") as response:
        page.locator("#mcpRefresh").click()
    assert response.value.ok
    expect(page.locator("#mcpTool")).to_have_value(PREFIX + "query")


def test_explorer_cancel_and_commit(clean, explorer):
    page = explorer("editor")
    page.locator("#mcpTool").select_option(PREFIX + "import_graph")
    field = page.locator("#mcpFields [name=graph]")
    field.fill("{broken")
    page.locator("#mcpRun").click()
    expect(page.locator("#mcpOutcome")).to_have_text("Failed")
    field.fill(json.dumps(GRAPH))
    page.once("dialog", lambda d: d.dismiss())
    page.locator("#mcpRun").click()
    expect(page.locator("#mcpOutcome")).to_have_text("Canceled")
    assert call(clean, "quality")["score"] is None
    page.once("dialog", lambda d: d.accept())
    page.locator("#mcpRun").click()
    expect(page.locator("#mcpOutcome")).to_have_text("Completed")
    assert call(clean, "quality")["score"] == 100


def test_explorer_package_roundtrip(clean, explorer, tmp_path):
    call(clean, "import_graph", graph=GRAPH)
    page = explorer("admin")
    tool = page.locator("#mcpTool")
    run = page.locator("#mcpRun")
    tool.select_option(PREFIX + "export_package")
    page.once("dialog", lambda d: d.accept())
    with page.expect_download() as download:
        run.click()
    path = tmp_path / "graph.vgk"
    download.value.save_as(path)
    with zipfile.ZipFile(path) as archive:
        assert set(archive.namelist()) == {"manifest.json", "graph.json"}
    expect(page.locator("#mcpResult")).not_to_contain_text("content_base64")
    call(clean, "clear_graph")
    for name in ["inspect_package", "import_package"]:
        tool.select_option(PREFIX + name)
        page.locator("input[name=content_base64]").set_input_files(path)
        if name == "import_package":
            page.locator("input[name=confirm]").check()
            page.once("dialog", lambda d: d.accept())
        run.click()
        expect(page.locator("#mcpOutcome")).to_have_text("Completed")
        result = json.loads(page.locator("#mcpResult").inner_text())
        assert result["applied"] == (name == "import_package")
        assert result["additions"]["entities"] == 2
    assert call(clean, "quality")["score"] == 100


def test_studio_token_retry(browser, server, tokens):
    page = browser.new_page()
    try:
        page.goto(server["base"] + "/studio")
        dialog = page.get_by_role("dialog", name="Sign in to Studio")
        expect(dialog).to_be_visible()
        field = dialog.get_by_label("Studio API token")
        expect(field).to_have_attribute("type", "password")
        field.fill("discard this")
        dialog.get_by_text("Cancel").click()
        page.get_by_role("button", name="API token", exact=True).click()
        expect(field).to_have_value("")
        field.fill("invalid")
        dialog.get_by_text("Sign in", exact=True).click()
        expect(dialog).to_contain_text("Studio rejected the token")
        field.fill(tokens["viewer"])
        with page.expect_response(lambda r: r.url.rstrip("/").endswith("/agents") and r.status == 200):
            dialog.get_by_text("Sign in", exact=True).click()
        expect(dialog).not_to_be_visible()
    finally:
        page.close()
