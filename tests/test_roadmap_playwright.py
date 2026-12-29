"""100 baseline checks for docs/graph-capabilities-roadmap.md. Run serially."""

import json
from uuid import uuid4

import pytest
from playwright.sync_api import expect

from studio_api.tests import test_e2e_playwright as studio

api, playwright_ctx, server = studio.api, studio.playwright_ctx, studio.server

G = "/graphrag/"
GRAPH = {
    "nodes": [{"id": "a", "name": "Acme Corp"}, {"id": "b", "name": "Beacon Labs"}],
    "edges": [{"source": "a", "target": "b", "type": "owns"}],
}
QUERY = {"model": "offline", "question": "Acme Corp"}


def call(api, path, data=None, status=200):
    r = api.get(path) if data is None else api.post(path, data=data)
    assert r.status == status, r.text()
    return r.json()


@pytest.fixture
def clean(api):
    assert api.delete(G + "graph").ok
    return api


@pytest.fixture
def seeded(clean):
    call(clean, G + "import", {"graph": GRAPH, "origin_version": "v1"})
    return clean


@pytest.mark.parametrize(
    "case",
    "names endpoints evidence origin revision edge_type entity_lookup merge self_merge unknown_merge audit".split(),
)
def test_integrity(seeded, case):
    a = seeded
    graph = call(a, G + "export")
    nodes = graph["entities"]
    x, y = nodes
    (edge,) = graph["relationships"].values()
    if case == "names":
        assert {n["name"] for n in nodes.values()} == {"Acme Corp", "Beacon Labs"}
    elif case == "endpoints":
        assert {edge["source"], edge["target"]} == set(nodes)
    elif case == "evidence":
        for record in [*nodes.values(), edge]:
            assert (
                record["sources"] and set(record["sources"]) <= graph["sources"].keys()
            )
    elif case == "origin":
        assert {n["origin"]["origin_id"] for n in nodes.values()} == {"a", "b"}
    elif case == "revision":
        assert all(n["origin"]["origin_version"] == "v1" for n in nodes.values())
    elif case == "edge_type":
        assert edge["description"] == "owns"
    elif case == "entity_lookup":
        assert nodes[x]["name"] in json.dumps(call(a, G + "entities/" + x))
    elif case == "audit":
        assert call(a, G + "audit/verify")["ok"]
    else:
        drop = {"self_merge": x, "unknown_merge": "missing", "merge": y}[case]
        call(
            a,
            G + "entities/merge",
            {"keep_id": x, "drop_id": drop},
            {"self_merge": 400, "unknown_merge": 404}.get(case, 200),
        )
        assert set(call(a, G + "export")["entities"]) == (
            {x} if case == "merge" else {x, y}
        )


@pytest.mark.parametrize("original", ["curated", "extracted", "inferred"])
@pytest.mark.parametrize("strategy", ["skip_existing", "overwrite", "preserve_curated"])
def test_provenance(clean, original, strategy):
    for source, name in [(original, "Old"), ("inferred", "New")]:
        call(
            clean,
            G + "import",
            {
                "graph": {"nodes": [{"id": "a", "name": "Acme", "description": name}]},
                "source_type": source,
                "merge_strategy": strategy,
            },
        )
    (node,) = call(clean, G + "export")["entities"].values()
    # The incoming inferred description is equal in length and never higher ranked.
    preserve = strategy != "overwrite"
    assert node["description"] == ("Old" if preserve else "New")
    assert node["source_type"] == (original if preserve else "inferred")


@pytest.mark.parametrize(
    "question,expected",
    [("Acme Corp", True), ("BEACON LABS", True), ("Zyxelium", False)],
)
@pytest.mark.parametrize("mode", ["governed", "exploratory"])
def test_answerability(seeded, question, expected, mode):
    result = call(seeded, G + "answerable", dict(question=question, mode=mode))
    assert result["answerable"] == (expected and mode == "exploratory")


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_depth", 0),
        ("max_depth", 5),
        ("max_nodes", 0),
        ("max_nodes", 201),
        ("mode", "invalid"),
        ("question", ""),
        ("model", ""),
    ],
)
def test_query_limits(clean, field, value):
    err = call(clean, G + "query", {**QUERY, field: value}, 422)
    assert err["detail"][0]["loc"][-1] == field


@pytest.mark.parametrize("mode", ["exploratory", "governed"])
@pytest.mark.parametrize("depth,nodes", [(1, 1), (4, 200)])
def test_empty_graph(clean, mode, depth, nodes):
    result = call(
        clean, G + "query", dict(QUERY, mode=mode, max_depth=depth, max_nodes=nodes)
    )
    assert result["abstained"] and result["abstain_reason"] == "empty_graph"
    assert result["citations"] == [] and not result["grounded"]


@pytest.mark.parametrize("rating", [-1, 0, 1])
def test_receipt(seeded, rating):
    result = call(seeded, G + "query", dict(QUERY, mode="governed"))
    assert result["abstain_reason"] == "not_answerable"
    url = G + "answers/" + result["answer_id"]
    call(seeded, url + "/feedback", {"rating": rating})
    assert call(seeded, url)["feedback"][0]["rating"] == rating


@pytest.mark.parametrize(
    "field,value",
    [
        ("title", ""),
        ("title", None),
        ("text", ""),
        ("text", None),
        ("text", {}),
        ("text", ["page"]),
        ("model", ""),
        ("model", None),
        ("model", 42),
        ("title", []),
    ],
)
def test_document_validation(clean, field, value):
    err = call(
        clean,
        G + "ingest",
        {"title": "paper", "text": "excerpt", "model": "offline", field: value},
        422,
    )
    assert err["detail"][0]["loc"][-1] == field
    assert not call(clean, G + "export")["sources"]


@pytest.fixture(scope="module")
def chrome(playwright_ctx):
    browser = playwright_ctx.chromium.launch(channel="chrome")
    yield browser
    browser.close()


@pytest.mark.parametrize(
    "case",
    "title multiline question governed format provenance strategy upload malformed empty".split(),
)
def test_studio_input(clean, chrome, server, case):
    page = chrome.new_page()
    page.set_default_timeout(5000)
    try:
        page.goto(server["base"] + "/studio", wait_until="domcontentloaded")
        page.get_by_role("button", name="Knowledge Graph", exact=True).click()
        fields = {
            "title": ("Title", "Résumé 研究"),
            "multiline": ("Text", "Page one\nPage two"),
            "question": ("Question", "Who owns Beacon Labs?"),
        }
        choices = {
            "format": ("Format", "generic"),
            "provenance": ("Provenance", "extracted"),
            "strategy": ("Merge", "overwrite"),
        }
        if case in fields:
            key, value = fields[case]
            control = page.locator("#graph" + key)
            control.fill(value)
            expect(control).to_have_value(value)
        elif case in choices:
            key, value = choices[case]
            control = page.locator("#graphImport" + key)
            control.select_option(value)
            expect(control).to_have_value(value)
        elif case == "governed":
            box = page.locator("#graphGoverned")
            box.check()
            expect(box).to_be_checked()
            box.uncheck()
            expect(box).not_to_be_checked()
        else:
            if case != "empty":
                content = json.dumps(GRAPH) if case == "upload" else "{"
                page.locator("#graphImportFile").set_input_files(
                    {
                        "name": "graph.json",
                        "mimeType": "application/json",
                        "buffer": content.encode(),
                    }
                )
            page.locator("#graphImport").click()
            status = page.locator("#graphImportStatus")
            if case == "upload":
                expect(status).to_contain_text(
                    "+2 entities, ~0 updated, +1 relationships (curated). Total: 2 entities."
                )
                assert call(clean, G + "export")["stats"]["entities"] == 2
            else:
                expect(status).to_have_text(
                    "Choose a JSON file to import."
                    if case == "empty"
                    else "Could not parse the file as JSON."
                )
                assert not call(clean, G + "export")["entities"]
    finally:
        page.close()


@pytest.mark.parametrize("fmt", ["generic", "graphify", "understand_anything"])
@pytest.mark.parametrize("source", ["curated", "extracted", "inferred"])
def test_interchange(clean, fmt, source):
    graph = (
        GRAPH
        if fmt != "graphify"
        else {
            "nodes": [
                {"id": "a", "label": "Acme Corp"},
                {"id": "b", "label": "Beacon Labs"},
            ],
            "links": [{"source": "a", "target": "b", "relation": "owns"}],
        }
    )
    result = call(
        clean, G + "import", dict(format=fmt, source_type=source, graph=graph)
    )["result"]
    assert result["format"] == fmt
    exported = call(clean, G + "export")
    assert len(exported["entities"]) == 2 and len(exported["relationships"]) == 1
    assert {x["source_type"] for x in exported["entities"].values()} == {source}


@pytest.mark.parametrize(
    "patch,status",
    [
        ({"graph": {}}, 400),
        ({"format": "xyz"}, 400),
        ({"graph": []}, 422),
        ({"graph": None}, 422),
        ({"source_type": "bad"}, 400),
        ({"merge_strategy": "bad"}, 400),
    ],
)
def test_bad_import(seeded, patch, status):
    before = call(seeded, G + "export")
    call(seeded, G + "import", {"graph": GRAPH, **patch}, status)
    assert call(seeded, G + "export") == before


@pytest.mark.parametrize("label", ["", "baseline", "図表", "x" * 200, "x" * 201])
def test_snapshot(seeded, label):
    before = call(seeded, G + "export")
    if len(label) > 200:
        call(seeded, G + "snapshots", {"label": label}, 422)
    else:
        snap = call(seeded, G + "snapshots", {"label": label})
        assert seeded.delete(G + "graph").json()["snapshot_id"]
        assert not call(seeded, G + "export")["entities"]
        call(seeded, G + "snapshots/" + snap["id"] + "/restore", {})
    assert call(seeded, G + "export") == before


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"name": ""},
        {"name": "x" * 161},
        {"name": "test", "description": "x" * 4001},
    ],
)
def test_workflow_validation(api, payload):
    call(api, "/workflows", payload, 422)


@pytest.mark.parametrize("action", ["suspend", "resume", "cancel", "complete"])
def test_unknown_run(api, action):
    call(api, "/workflows/runs/missing/" + action, {}, 404)


@pytest.mark.parametrize(
    "sequence,expected",
    [
        ("", "running"),
        ("suspend", "suspended"),
        ("suspend resume", "running"),
        ("cancel", "canceled"),
        ("complete", "completed"),
        ("suspend cancel", "canceled"),
    ],
)
@pytest.mark.parametrize("payload", [{}, {"source": "Acme", "ids": [1, 2]}])
def test_workflow(api, sequence, expected, payload):
    wf = call(api, "/workflows", {"name": uuid4().hex}, 201)["item"]
    path = "/workflows/" + wf["id"] + "/runs"
    run = call(api, path, {"input": payload}, 201)["run"]
    url = "/workflows/runs/" + run["run_id"]
    for action in sequence.split():
        call(api, url + "/" + action, {})
    saved = call(api, url)["run"]
    assert saved["input"] == payload and saved["status"] == expected
    assert call(api, url + "/events")["count"] == 1 + len(sequence.split())
