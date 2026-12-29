"""Local-only inference gateway. Never forward client URLs, headers or raw options."""

import asyncio
import sys
import time
from collections import deque

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
CHAT = (
    "qwen2.5:7b",
    "qwen3:latest",
    "qwen3.5:9b",
    "qwen3:latest-hermes64k",
    "qwen2.5:7b-hermes64k",
    "glm-4.7-flash:latest",
    "qwen2.5-coder:32b",
)
EMBED = "nomic-embed-text:latest"
active = asyncio.Lock()
starts = deque()


async def ollama(endpoint, data=None):
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:11434", trust_env=False, timeout=85
    ) as client:
        try:
            response = (
                await client.get(endpoint)
                if data is None
                else await client.post(endpoint, json=data)
            )
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, "Local model unavailable") from None


@app.get("/api/tags")
async def tags():
    inventory = await ollama("/api/tags")
    installed = {
        m["name"]: m
        for m in inventory["models"]
        if not m.get("remote_host") and not m.get("remote_model")
    }
    return {
        "models": [
            {
                "name": name,
                "size": installed[name].get("size"),
                "details": {"family": installed[name].get("details", {}).get("family")},
            }
            for name in (*CHAT, EMBED)
            if name in installed
        ]
    }


@app.post("/api/chat")
@app.post("/api/embed")
async def infer(request: Request):
    if not 0 < int(request.headers.get("content-length", "0")) <= 131072:
        raise HTTPException(413, "Invalid request size")
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(400)
    model = body.get("model")
    chat = request.url.path == "/api/chat"
    if not chat and model == "nomic-embed-text":
        model = EMBED
    if model not in (CHAT if chat else (EMBED,)):
        raise HTTPException(403, "Model unavailable for this operation")
    payload = {"model": model, "keep_alive": "2m"}
    if chat:
        messages = body.get("messages")
        if not isinstance(messages, list) or not 1 <= len(messages) <= 48:
            raise HTTPException(400)
        payload["messages"] = []
        for msg in messages:
            if (
                not isinstance(msg, dict)
                or msg.get("role") not in ("system", "user", "assistant")
                or not isinstance(msg.get("content"), str)
            ):
                raise HTTPException(400)
            payload["messages"].append({"role": msg["role"], "content": msg["content"]})
        payload.update(stream=False, options={"num_ctx": 4096, "num_predict": 768})
        if model.startswith(("qwen3", "glm")):
            payload["think"] = False
    else:
        texts = body.get("input")
        if (
            not isinstance(texts, list)
            or not 1 <= len(texts) <= 32
            or not all(isinstance(t, str) for t in texts)
        ):
            raise HTTPException(400)
        payload["input"] = texts
    now = time.monotonic()
    while starts and starts[0] <= now - 60:
        starts.popleft()
    if active.locked() or len(starts) >= 20:
        raise HTTPException(429, "Demo busy. Retry shortly.")
    async with active:
        starts.append(now)
        if model not in [m["name"] for m in (await tags())["models"]]:
            raise HTTPException(404, "Local model unavailable")
        result = await ollama("/api/chat" if chat else "/api/embed", payload)
        if not chat:
            return {"embeddings": result["embeddings"]}
        return {
            "message": {"role": "assistant", "content": result["message"]["content"]},
            "eval_count": result.get("eval_count"),
            "total_duration": result.get("total_duration"),
        }


if __name__ == "__main__":
    uvicorn.run(
        app,
        uds=sys.argv[1],
        access_log=False,
        limit_concurrency=32,
        proxy_headers=False,
        timeout_graceful_shutdown=3,
    )
