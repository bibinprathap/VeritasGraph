"""Disposable, shared Studio. Only run inside the isolated demo container."""

import base64
import hashlib
import os
from pathlib import Path

import uvicorn
from fastapi.responses import HTMLResponse


def start():
    mounts = {
        line.split()[1]: line.split()[2]
        for line in Path("/proc/mounts").read_text().splitlines()
    }
    if (
        set(os.listdir("/sys/class/net")) != {"lo"}
        or mounts.get("/data") != "tmpfs"
        or os.getenv("STUDIO_DATA_DIR") != "/data"
        or os.getenv("VERITASGRAPH_DB")
        or os.getenv("STUDIO_API_TOKENS")
        or os.getenv("VG_PLUGINS")
        or os.getuid() == 0
    ):
        raise RuntimeError(
            "The demo requires an isolated network and disposable storage"
        )
    os.environ["STUDIO_AUTH"] = "off"
    os.environ["VG_OLLAMA_SOCKET"] = "/socket/models.sock"
    from studio_api.main import app, engine
    from studio_api.models import ResourceUpdateRequest
    from studio_api.store import store

    for agent in store.list_resources("agents"):
        store.update_resource(
            "agents", agent.id, ResourceUpdateRequest(kind="qwen2.5:7b")
        )

    engine.import_graph(
        {
            "nodes": [
                {"id": "atlas", "name": "Atlas", "type": "project"},
                {"id": "lab", "name": "Harbor Lab", "type": "organization"},
                {"id": "ada", "name": "Ada Rivera", "type": "person"},
            ],
            "edges": [
                {"source": "lab", "target": "atlas", "type": "sponsors"},
                {"source": "ada", "target": "atlas", "type": "leads"},
            ],
        },
        title="Fictional project directory",
        actor="demo-seed",
    )

    html = (
        Path("demos/agent-studio/index.html")
        .read_text()
        .replace('<html lang="en">', '<html lang="en" data-public-demo>', 1)
    )
    # Keep the demo self-contained even when the private app uses web fonts.
    html = "\n".join(line for line in html.split("\n") if "@import url(" not in line)
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()

    @app.middleware("http")
    async def demo_response(request, call_next):
        if request.url.path == "/studio":
            response = HTMLResponse(html)
        else:
            response = await call_next(request)
        response.headers["X-Studio-Demo"] = "disposable"
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data: blob:; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'none'"
        )
        return response

    uvicorn.run(app, uds="/socket/studio.sock", limit_concurrency=64, access_log=False)


if __name__ == "__main__":
    start()
