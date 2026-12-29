"""Controllers for workflow runs, approvals, and traces."""

from __future__ import annotations

import asyncio

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from studio_api.store import StudioStore


async def list_workflows(store: StudioStore) -> JSONResponse:
    rows = await asyncio.to_thread(store.list_workflows)
    return JSONResponse(content={"message": "Workflows retrieved successfully", "items": rows, "count": len(rows)})


async def ensure_workflow(store: StudioStore, name: str, actor: str, description: str = "") -> JSONResponse:
    row = await asyncio.to_thread(store.ensure_workflow, name, actor, description)
    return JSONResponse(status_code=201, content={"message": "Workflow created", "item": row})


async def get_workflow(store: StudioStore, workflow_id: str) -> JSONResponse:
    row = await asyncio.to_thread(store.get_workflow, workflow_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return JSONResponse(content={"message": "Workflow retrieved successfully", "item": row})


async def list_runs(store: StudioStore, workflow_id: str | None = None) -> JSONResponse:
    rows = await asyncio.to_thread(store.list_workflow_runs, workflow_id)
    return JSONResponse(content={"message": "Workflow runs retrieved successfully", "items": rows, "count": len(rows)})


async def start_run(store: StudioStore, workflow_id: str, actor: str, role: str, payload: dict) -> JSONResponse:
    try:
        row = await asyncio.to_thread(store.start_workflow_run, workflow_id, actor, role, payload)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Workflow not found") from exc
    return JSONResponse(status_code=201, content={"message": "Workflow run started", "run": row})


async def get_run(store: StudioStore, run_id: str) -> JSONResponse:
    row = await asyncio.to_thread(store.get_workflow_run, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Workflow run not found")
    return JSONResponse(content={"message": "Workflow run retrieved successfully", "run": row})


async def set_run_status(store: StudioStore, run_id: str, actor: str, action: str, payload: dict) -> JSONResponse:
    try:
        if action == "suspend":
            row = await asyncio.to_thread(store.suspend_workflow_run, run_id, actor, payload)
        elif action == "resume":
            row = await asyncio.to_thread(store.resume_workflow_run, run_id, actor, payload)
        elif action == "cancel":
            row = await asyncio.to_thread(store.cancel_workflow_run, run_id, actor, payload)
        elif action == "complete":
            row = await asyncio.to_thread(store.complete_workflow_run, run_id, actor, payload)
        else:
            raise HTTPException(status_code=400, detail="Unsupported run action")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Workflow run not found") from exc
    return JSONResponse(content={"message": f"Workflow run {action}d", "run": row})


async def list_run_events(store: StudioStore, run_id: str) -> JSONResponse:
    run = await asyncio.to_thread(store.get_workflow_run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Workflow run not found")
    rows = await asyncio.to_thread(store.list_workflow_events, run_id)
    return JSONResponse(content={"message": "Workflow run events retrieved successfully", "items": rows, "count": len(rows)})


async def list_approvals(store: StudioStore, status: str | None = None) -> JSONResponse:
    rows = await asyncio.to_thread(store.list_approvals, status)
    return JSONResponse(content={"message": "Approvals retrieved successfully", "items": rows, "count": len(rows)})


async def decide_approval(store: StudioStore, approval_id: str, decision: str, actor: str, comment: str) -> JSONResponse:
    try:
        row = await asyncio.to_thread(store.decide_approval, approval_id, decision, actor, comment)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Approval not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(content={"message": "Approval decision recorded", "item": row})


async def list_traces(store: StudioStore) -> JSONResponse:
    rows = await asyncio.to_thread(store.list_traces)
    return JSONResponse(content={"message": "Traces retrieved successfully", "items": rows, "count": len(rows)})


async def get_trace(store: StudioStore, trace_id: str) -> JSONResponse:
    row = await asyncio.to_thread(store.get_trace, trace_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Trace not found")
    return JSONResponse(content={"message": "Trace retrieved successfully", "trace": row})


async def get_trace_spans(store: StudioStore, trace_id: str) -> JSONResponse:
    trace = await asyncio.to_thread(store.get_trace, trace_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="Trace not found")
    rows = await asyncio.to_thread(store.get_trace_spans, trace_id)
    return JSONResponse(content={"message": "Trace spans retrieved successfully", "items": rows, "count": len(rows)})
