"""Administrator-only local graph operations and review-gated automation."""

import asyncio
import hashlib
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from studio_api.graphrag_engine import engine
from studio_api.security import caller_actor, caller_role
from studio_api.store import store
from veritasgraph import hybrid, media, packages
from veritasgraph.extensions import registry

log = logging.getLogger(__name__)


def admin(request: Request):
    if caller_role(request) != "admin":
        raise HTTPException(403, "Administrator required")


def protect_managed_run(request: Request):
    """Generic workflow actions must not override graph approval decisions."""
    if request.method != "POST":
        return
    rid = request.path_params.get("run_id")
    aid = request.path_params.get("approval_id")
    if aid:
        rid = next(
            (a["run_id"] for a in store.list_approvals() if a["approval_id"] == aid),
            None,
        )
    if rid and engine.store.get_meta("auto-run:" + rid):
        raise HTTPException(409, "Use graph administration for this managed run")


operations = APIRouter(prefix="/graphrag/ops", dependencies=[Depends(admin)])
workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="graph")
lock = threading.RLock()
jobs = {}
slots = threading.BoundedSemaphore(4)


async def body(request, limit):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise HTTPException(413, "File too large")
        raw.extend(chunk)
    return bytes(raw)


@operations.post("/reindex")
def reindex():
    try:
        return hybrid.rebuild(engine)
    except Exception as exc:
        raise HTTPException(503, "Local embedding index unavailable") from exc


@operations.get("/package")
def download():
    try:
        return Response(packages.export(engine), media_type="application/zip")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@operations.post("/package")
async def upload(request: Request, apply: bool = False):
    raw = await body(request, packages.LIMIT)
    try:
        return await asyncio.to_thread(
            import_package, raw, apply, caller_actor(request)
        )
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(400, "Invalid knowledge package") from exc


def import_package(raw, apply, actor):
    result = packages.transfer(engine, raw, apply, actor)
    if result["applied"]:
        try:
            result["index"] = hybrid.rebuild(engine)
        except Exception:
            result["index"] = "unavailable"
    return result


@operations.post("/media")
async def submit(request: Request, name: str, model: str):
    if not slots.acquire(False):
        raise HTTPException(429, "Ingestion queue full")
    try:
        raw = await body(request, media.LIMIT)
        return _start_media(raw, name, model, caller_actor(request))
    except BaseException:
        slots.release()
        raise


def enqueue_media(raw, name, model, actor):
    if not slots.acquire(False):
        raise HTTPException(429, "Ingestion queue full")
    try:
        return _start_media(raw, name, model, actor)
    except BaseException:
        slots.release()
        raise


def _start_media(raw, name, model, actor):
    if (
        not model.strip()
        or not name
        or len(name) > 255
        or not 0 < len(raw) <= media.LIMIT
    ):
        raise HTTPException(422, "Invalid file, name or model")
    jid = uuid.uuid4().hex
    stop = threading.Event()
    state = {"id": jid, "status": "queued", "chunks": 0}
    with lock:
        if len(jobs) >= 100:
            for old, (row, _) in list(jobs.items()):
                if row["status"] in ("completed", "failed", "canceled"):
                    del jobs[old]
                    break
        jobs[jid] = (state, stop)

    def work():
        def progress(status, chunks):
            with lock:
                state.update(status=status, chunks=chunks)

        try:
            if stop.is_set():
                raise InterruptedError()
            progress("extracting", 0)
            result = media.ingest(
                engine, name, raw, model, actor, progress, stop.is_set
            )
            with lock:
                state.update(status="completed", result=result)
            if not result.get("duplicate"):
                notify_ingested(result["doc_id"], actor)
        except InterruptedError:
            progress("canceled", state["chunks"])
        except Exception as exc:
            with lock:
                state.update(
                    status="failed",
                    error=str(exc)
                    if isinstance(exc, ValueError)
                    else type(exc).__name__,
                )
        finally:
            slots.release()

    workers.submit(work)
    return {"id": jid}


@operations.get("/media/{jid}")
def status(jid: str):
    with lock:
        if jid not in jobs:
            raise HTTPException(404)
        return dict(jobs[jid][0])


@operations.delete("/media/{jid}")
def cancel(jid: str):
    with lock:
        if jid not in jobs:
            raise HTTPException(404)
        jobs[jid][1].set()
        return status(jid)


class Automation(BaseModel):
    trigger: Literal["manual", "ingest", "scheduled"] = "manual"
    interval: int = Field(3600, ge=60, le=86400)
    retries: int = Field(0, ge=0, le=2)
    rule: str = "review"
    step: str = "reindex"


def config():
    return Automation.model_validate_json(engine.store.get_meta("automation", "{}"))


@operations.put("/automation")
def configure(payload: Automation, request: Request):
    return configure_automation(payload, caller_actor(request))


def configure_automation(payload, actor):
    if any(
        pair not in registry().entries
        for pair in [("quality", payload.rule), ("step", payload.step)]
    ):
        raise HTTPException(400, "Disabled extension")
    engine.store.set_meta("automation", payload.model_dump_json())
    engine._audit(
        actor,
        "automation.configure",
        payload.trigger,
        payload.model_dump(),
    )
    return payload


@operations.get("/automation")
def history():
    runs = [
        r
        for r in store.list_workflow_runs()
        if engine.store.get_meta("auto-run:" + r["run_id"])
    ]
    return {"config": config(), "plugins": registry().describe(), "runs": runs[:50]}


def execute(rid, actor, approved_revision=None):
    run = store.get_workflow_run(rid)
    options = Automation.model_validate(run["input"]["config"])
    deadline = time.monotonic() + 120

    def stopped():
        return (
            time.monotonic() > deadline
            or store.get_workflow_run(rid)["status"] != "running"
        )

    try:
        report = engine.quality()
        if stopped():
            raise TimeoutError()
        plugins = registry()
        if plugins.describe() != run["input"]["plugins"]:
            raise ValueError("Plugin versions changed")
        if (
            plugins.get("quality", options.rule)(report)
            and approved_revision != report["graph_revision"]
        ):
            if stopped():
                raise InterruptedError()
            return store.suspend_workflow_run(
                rid,
                actor,
                {
                    "revision": report["graph_revision"],
                    "score": report["score"],
                    "required_role": "admin",
                },
            )
        for attempt in range(options.retries + 1):
            if stopped():
                raise TimeoutError()
            try:

                def invalid():
                    return stopped() or engine.graph_version != report["graph_revision"]

                if invalid():
                    raise InterruptedError()
                result = plugins.get("step", options.step)(engine, invalid)
                if invalid():
                    raise InterruptedError()
                return store.complete_workflow_run(
                    rid,
                    actor,
                    {
                        "score": report["score"],
                        "result": result,
                        "attempts": attempt + 1,
                    },
                )
            except InterruptedError:
                raise
            except Exception:
                if attempt == options.retries:
                    raise
    except Exception as exc:
        if store.get_workflow_run(rid)["status"] == "running":
            return store._set_run_status(
                rid, "failed", actor, {"error": type(exc).__name__}
            )
        return store.get_workflow_run(rid)


def trigger(event, actor):
    key = "auto-event:" + hashlib.sha256(event.encode()).hexdigest()
    with lock, engine.store.transaction():
        previous = engine.store.get_meta(key)
        if previous:
            return store.get_workflow_run(previous)
        workflow = store.ensure_workflow("Graph quality and reindex", actor)
        payload = {
            "event": event,
            "config": config().model_dump(),
            "plugins": registry().describe(),
        }
        run = store.start_workflow_run(workflow["id"], actor, "admin", payload)
        rid = run["run_id"]
        engine.store.set_meta(key, rid)
        engine.store.set_meta("auto-run:" + rid, "1")
    return execute(rid, actor)


@operations.post("/automation")
def manual(key: str, request: Request):
    if not 1 <= len(key) <= 128:
        raise HTTPException(422)
    return trigger("manual:" + key, caller_actor(request))


@operations.post("/automation/{rid}/{action}")
def decide(
    rid: str, action: Literal["approve", "reject", "retry", "cancel"], request: Request
):
    return decide_run(rid, action, caller_actor(request))


def decide_run(rid, action, actor):
    revision = None
    with lock:
        run = store.get_workflow_run(rid)
        if not run or not engine.store.get_meta("auto-run:" + rid):
            raise HTTPException(404)
        if action == "cancel" and run["status"] in ("running", "suspended"):
            if run["status"] == "suspended":
                store.decide_approval(run["approval_id"], "rejected", actor, "Canceled")
            return store.cancel_workflow_run(rid, actor, {})
        if action in ("approve", "reject") and run["status"] == "suspended":
            store.decide_approval(
                run["approval_id"],
                "approved" if action == "approve" else "rejected",
                actor,
                "",
            )
            if action == "reject":
                return store.cancel_workflow_run(rid, actor, {})
            revision = run["suspend_payload"]["revision"]
        elif action != "retry" or run["status"] != "failed":
            raise HTTPException(409, "Invalid transition")
        store.resume_workflow_run(rid, actor, {"action": action})
    return execute(rid, actor, revision)


def notify_ingested(doc, actor):
    try:
        if config().trigger == "ingest":
            workers.submit(trigger, "ingest:" + doc, actor)
    except Exception:
        log.exception("Could not enqueue post-ingestion automation")


async def schedule():
    while True:
        await asyncio.sleep(10)
        try:
            options = config()
            if options.trigger == "scheduled":
                slot = int(time.time()) // options.interval
                await asyncio.to_thread(
                    trigger, f"schedule:{options.interval}:{slot}", "scheduler"
                )
        except Exception:
            log.exception("Graph automation failed")
