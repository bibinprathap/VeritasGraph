"""Verify the demo picker and run a small model inference through Playground."""

import sys

from playwright.sync_api import expect, sync_playwright

origin = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18201"
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="chrome")
    page = browser.new_page()
    response = page.goto(origin + "/studio")
    assert response.headers.get("x-studio-demo") == "disposable"
    api = page.request
    models = api.get(origin + "/models/").json()
    names = [m["id"] for m in models["items"] if m["id"] != "nomic-embed-text:latest"]
    assert "qwen2.5:7b" in names
    for selector in ("#agentModel", "#graphModel", "#tuneBaseModel"):
        options = page.locator(selector + " option")
        expect(options).to_have_count(len(names))
        assert options.all_text_contents() == names
    print("Discovered", models["count"], "models,", len(names), "chat options")
    agents = api.get(origin + "/agents/").json()["items"]
    agent = next(a for a in agents if a["kind"] == "qwen2.5:7b")
    r = api.post(
        origin + "/playground/chat",
        data={
            "agent_id": agent["id"],
            "message": "What is 12 plus 7? Reply with the number only.",
        },
        timeout=95000,
    )
    assert r.ok, (r.status, r.text()[:160])
    result = r.json()
    assert result["eval_count"] and not result["blocked"] and result["reply"]
    print(result["model"], result["eval_count"], result["reply"][:60])
    browser.close()
