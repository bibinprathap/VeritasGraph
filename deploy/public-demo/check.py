"""Playwright smoke test. Destructive checks are restricted to the local test port."""

import sys
from playwright.sync_api import expect, sync_playwright

test_origin = "http://127.0.0.1:18201"
origin = sys.argv[1] if len(sys.argv) > 1 else test_origin
with sync_playwright() as p:
    browser = p.chromium.launch(channel="chrome")
    first, second = browser.new_page(), browser.new_page()
    first.add_init_script(
        "sessionStorage.setItem('veritasgraph_studio_token','stale-test-value')"
    )
    for page in [first, second]:
        page.on("pageerror", lambda error: print("Script error", error))
        page.on(
            "console",
            lambda msg: (
                print(msg.text[:140]) if "Content Security Policy" in msg.text else None
            ),
        )
        response = page.goto(origin + "/studio")
        assert response.headers.get("x-studio-demo") == "disposable"
        expect(page.locator("#demoNotice")).to_be_visible()
        expect(page.locator("#openToken")).to_be_hidden()
        expect(page.locator("#tokenDialog")).to_be_hidden()
        assert not page.evaluate("sessionStorage.getItem('veritasgraph_studio_token')")
        assert page.request.get(origin + "/mcp/").json()["mode"] == "admin"
        page.get_by_role("button", name="Knowledge Graph", exact=True).click()
        expect(page.locator("#graphClear")).to_be_visible()
    if origin == test_origin:

        def nodes():
            return second.request.get(origin + "/graphrag/graph").json()["nodes"]

        assert len(nodes()) == 3
        first.once("dialog", lambda dialog: dialog.accept())
        with first.expect_response(lambda r: r.request.method == "DELETE") as deletion:
            first.locator("#graphClear").click()
        assert deletion.value.ok and not nodes()
        snap = deletion.value.json()["snapshot_id"]
        assert second.request.post(
            origin + "/graphrag/snapshots/" + snap + "/restore", data={}
        ).ok
        assert len(nodes()) == 3
        print("Shared deletion and restore verified")
    print("Two independent admin sessions verified", origin)
    browser.close()
