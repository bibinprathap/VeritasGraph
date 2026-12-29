"""Workflow, approval, and trace routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from studio_api.controllers import workflows as ctrl
from studio_api.dependencies import get_store
from studio_api.security import caller_actor, caller_role, role_at_least
from studio_api.store import StudioStore

workflows_router = APIRouter(prefix="/workflows", tags=["workflows"])
approvals_router = APIRouter(prefix="/approvals", tags=["approvals"])
traces_router = APIRouter(prefix="/traces", tags=["traces"])


class WorkflowCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=4000)


class WorkflowRunRequest(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)


class WorkflowActionRequest(BaseModel):
    detail: dict[str, Any] = Field(default_factory=dict)


class ApprovalDecisionRequest(BaseModel):
    comment: str = Field(default="", max_length=2000)


@workflows_router.get("")
async def list_workflows(store: StudioStore = Depends(get_store)):
    return await ctrl.list_workflows(store)


@workflows_router.post("")
async def create_workflow(
    payload: WorkflowCreateRequest,
    request: Request,
    store: StudioStore = Depends(get_store),
):
    return await ctrl.ensure_workflow(store, payload.name, caller_actor(request), payload.description)


@workflows_router.get("/{workflow_id}")
async def get_workflow(workflow_id: str, store: StudioStore = Depends(get_store)):
    return await ctrl.get_workflow(store, workflow_id)


@workflows_router.get("/{workflow_id}/runs")
async def list_workflow_runs(workflow_id: str, store: StudioStore = Depends(get_store)):
    return await ctrl.list_runs(store, workflow_id)


@workflows_router.post("/{workflow_id}/runs")
async def start_workflow_run(
    workflow_id: str,
    payload: WorkflowRunRequest,
    request: Request,
    store: StudioStore = Depends(get_store),
):
    return await ctrl.start_run(store, workflow_id, caller_actor(request), caller_role(request), payload.input)


@workflows_router.get("/runs/{run_id}")
async def get_workflow_run(run_id: str, store: StudioStore = Depends(get_store)):
    return await ctrl.get_run(store, run_id)


@workflows_router.post("/runs/{run_id}/suspend")
async def suspend_workflow_run(
    run_id: str,
    payload: WorkflowActionRequest,
    request: Request,
    store: StudioStore = Depends(get_store),
):
    if not role_at_least(caller_role(request), "editor"):
        raise HTTPException(status_code=403, detail="Only editor or admin may suspend a workflow run")
    return await ctrl.set_run_status(store, run_id, caller_actor(request), "suspend", payload.detail)


@workflows_router.post("/runs/{run_id}/resume")
async def resume_workflow_run(
    run_id: str,
    payload: WorkflowActionRequest,
    request: Request,
    store: StudioStore = Depends(get_store),
):
    if not role_at_least(caller_role(request), "editor"):
        raise HTTPException(status_code=403, detail="Only editor or admin may resume a workflow run")
    return await ctrl.set_run_status(store, run_id, caller_actor(request), "resume", payload.detail)


@workflows_router.post("/runs/{run_id}/cancel")
async def cancel_workflow_run(
    run_id: str,
    payload: WorkflowActionRequest,
    request: Request,
    store: StudioStore = Depends(get_store),
):
    if not role_at_least(caller_role(request), "admin"):
        raise HTTPException(status_code=403, detail="Only admin may cancel a workflow run")
    return await ctrl.set_run_status(store, run_id, caller_actor(request), "cancel", payload.detail)


@workflows_router.post("/runs/{run_id}/complete")
async def complete_workflow_run(
    run_id: str,
    payload: WorkflowActionRequest,
    request: Request,
    store: StudioStore = Depends(get_store),
):
    if not role_at_least(caller_role(request), "editor"):
        raise HTTPException(status_code=403, detail="Only editor or admin may complete a workflow run")
    return await ctrl.set_run_status(store, run_id, caller_actor(request), "complete", payload.detail)


@workflows_router.get("/runs/{run_id}/events")
async def get_workflow_run_events(run_id: str, store: StudioStore = Depends(get_store)):
    return await ctrl.list_run_events(store, run_id)


@approvals_router.get("")
async def list_approval_items(status: str | None = None, store: StudioStore = Depends(get_store)):
    return await ctrl.list_approvals(store, status)


@approvals_router.post("/{approval_id}/approve")
async def approve(
    approval_id: str,
    payload: ApprovalDecisionRequest,
    request: Request,
    store: StudioStore = Depends(get_store),
):
    if not role_at_least(caller_role(request), "admin"):
        raise HTTPException(status_code=403, detail="Only admin may approve")
    return await ctrl.decide_approval(store, approval_id, "approved", caller_actor(request), payload.comment)


@approvals_router.post("/{approval_id}/reject")
async def reject(
    approval_id: str,
    payload: ApprovalDecisionRequest,
    request: Request,
    store: StudioStore = Depends(get_store),
):
    if not role_at_least(caller_role(request), "admin"):
        raise HTTPException(status_code=403, detail="Only admin may reject")
    return await ctrl.decide_approval(store, approval_id, "rejected", caller_actor(request), payload.comment)


@traces_router.get("")
async def list_trace_rows(store: StudioStore = Depends(get_store)):
    return await ctrl.list_traces(store)


@traces_router.get("/{trace_id}")
async def get_trace(trace_id: str, store: StudioStore = Depends(get_store)):
    return await ctrl.get_trace(store, trace_id)


@traces_router.get("/{trace_id}/spans")
async def get_trace_spans(trace_id: str, store: StudioStore = Depends(get_store)):
    return await ctrl.get_trace_spans(store, trace_id)
