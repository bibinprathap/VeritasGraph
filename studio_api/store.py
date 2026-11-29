"""In-memory studio store with JSON persistence.

This is the studio equivalent of the ``data_adapter`` singleton used by the
surrounding services: a single object that owns all state and exposes synchronous
methods. Controllers call these methods through ``asyncio.to_thread`` so the event
loop is never blocked.

State is held in memory and snapshotted to a JSON file so a saved draft survives
a restart. The evaluation and fine-tune simulations advance deterministically
when :meth:`advance` is called and also auto-advance based on wall-clock time so
the UI shows progress without polling an advance endpoint.
"""

from __future__ import annotations

import json
import math
import os
import random
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from studio_api.models import (
    ACTIVE_STATUS,
    DEFAULT_STATUS,
    EvaluationRun,
    EvaluationRunRequest,
    EvaluationStatus,
    FINE_TUNE_PROGRESSION,
    FineTuneJob,
    FineTuneJobRequest,
    FineTuneStatus,
    ResourceCreateRequest,
    ResourceRecord,
    ResourceUpdateRequest,
    Section,
    WorkspaceDraft,
)

_DATA_DIR = Path(os.getenv("STUDIO_DATA_DIR", str(Path(__file__).resolve().parent / "data")))
_SNAPSHOT = _DATA_DIR / "workspace.json"

# Seconds of wall-clock time per simulated progression step.
_EVAL_STEP_SECONDS = float(os.getenv("STUDIO_EVAL_STEP_SECONDS", "2"))
_FT_STEP_SECONDS = float(os.getenv("STUDIO_FT_STEP_SECONDS", "3"))


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class StudioStore:
    """Single owner of all studio state."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._collections: Dict[str, Dict[str, ResourceRecord]] = {
            s.value: {} for s in Section
        }
        self._evaluations: Dict[str, EvaluationRun] = {}
        self._finetunes: Dict[str, FineTuneJob] = {}
        self._guardrail_blocks: int = 0
        self._draft = WorkspaceDraft()
        self._deploy_history: List[Dict[str, Any]] = []
        self._workflows: Dict[str, Dict[str, Any]] = {}
        self._workflow_runs: Dict[str, Dict[str, Any]] = {}
        self._workflow_events: Dict[str, List[Dict[str, Any]]] = {}
        self._approvals: Dict[str, Dict[str, Any]] = {}
        self._traces: Dict[str, Dict[str, Any]] = {}
        # Per-agent conversation memory and interaction data logs, used by the
        # orchestration pipeline to wire Memory and Data into agent runs.
        self._agent_memory: Dict[str, List[Dict[str, Any]]] = {}
        self._agent_data: Dict[str, List[Dict[str, Any]]] = {}
        self._loaded = self._load()
        if not self._loaded:
            self._seed()
        # Keep the default catalog in sync for existing persisted snapshots.
        self._ensure_default_catalog()

    # ------------------------------------------------------------------ #
    # Collection CRUD
    # ------------------------------------------------------------------ #
    def list_resources(self, section: str) -> List[ResourceRecord]:
        self._auto_advance()
        with self._lock:
            items = list(self._collections[section].values())
        return sorted(items, key=lambda r: r.created_at)

    def get_resource(self, section: str, resource_id: str) -> Optional[ResourceRecord]:
        with self._lock:
            return self._collections[section].get(resource_id)

    def create_resource(
        self, section: str, payload: ResourceCreateRequest
    ) -> ResourceRecord:
        record = ResourceRecord(
            id=_new_id(section[:3]),
            section=section,
            name=payload.name,
            kind=payload.kind,
            status=payload.status or DEFAULT_STATUS[section],
            description=payload.description,
            config=payload.config,
        )
        with self._lock:
            self._collections[section][record.id] = record
        self._persist()
        return record

    def update_resource(
        self, section: str, resource_id: str, payload: ResourceUpdateRequest
    ) -> Optional[ResourceRecord]:
        with self._lock:
            record = self._collections[section].get(resource_id)
            if record is None:
                return None
            updates = payload.model_dump(exclude_none=True)
            for key, value in updates.items():
                setattr(record, key, value)
            record.updated_at = time.time()
        self._persist()
        return record

    def delete_resource(self, section: str, resource_id: str) -> bool:
        with self._lock:
            existed = self._collections[section].pop(resource_id, None) is not None
        if existed:
            self._persist()
        return existed

    # ------------------------------------------------------------------ #
    # Agent conversation memory (wires the Memory section into agent runs)
    # ------------------------------------------------------------------ #
    def append_memory(self, agent_id: str, role: str, content: str) -> None:
        with self._lock:
            turns = self._agent_memory.setdefault(agent_id, [])
            turns.append({"role": role, "content": content, "at": time.time()})
            # Keep memory bounded so the snapshot stays small.
            self._agent_memory[agent_id] = turns[-50:]
        self._persist()

    def get_memory(self, agent_id: str, limit: int = 6) -> List[Dict[str, Any]]:
        with self._lock:
            turns = list(self._agent_memory.get(agent_id, []))
        return turns[-limit:] if limit > 0 else turns

    def clear_memory(self, agent_id: str) -> None:
        with self._lock:
            self._agent_memory.pop(agent_id, None)
        self._persist()

    # ------------------------------------------------------------------ #
    # Agent interaction data log (wires the Data section into agent runs)
    # ------------------------------------------------------------------ #
    def log_interaction(self, agent_id: str, record: Dict[str, Any]) -> None:
        entry = {"id": _new_id("intxn"), "at": time.time(), **record}
        with self._lock:
            log = self._agent_data.setdefault(agent_id, [])
            log.append(entry)
            self._agent_data[agent_id] = log[-200:]
        self._persist()

    def get_interactions(self, agent_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            log = list(self._agent_data.get(agent_id, []))
        return log[-limit:] if limit > 0 else log

    # ------------------------------------------------------------------ #
    # Guardrails — block counter
    # ------------------------------------------------------------------ #
    def record_guardrail_block(self, count: int = 1) -> int:
        with self._lock:
            self._guardrail_blocks += max(count, 0)
            total = self._guardrail_blocks
        self._persist()
        return total

    # ------------------------------------------------------------------ #
    # Evaluation simulation
    # ------------------------------------------------------------------ #
    def list_evaluations(self) -> List[EvaluationRun]:
        self._auto_advance()
        with self._lock:
            return sorted(self._evaluations.values(), key=lambda r: r.created_at)

    def get_evaluation(self, run_id: str) -> Optional[EvaluationRun]:
        self._auto_advance()
        with self._lock:
            return self._evaluations.get(run_id)

    def start_evaluation(self, payload: EvaluationRunRequest) -> EvaluationRun:
        run = EvaluationRun(
            id=_new_id("eval"),
            name=payload.name or f"{payload.suite} run",
            suite=payload.suite,
            target_agent=payload.target_agent,
            total_cases=payload.total_cases,
            threshold=payload.threshold,
            status=EvaluationStatus.RUNNING.value,
        )
        with self._lock:
            self._evaluations[run.id] = run
        self._persist()
        return run

    def _advance_evaluation(self, run: EvaluationRun) -> None:
        if run.status not in (
            EvaluationStatus.QUEUED.value,
            EvaluationStatus.RUNNING.value,
        ):
            return
        run.status = EvaluationStatus.RUNNING.value
        step = max(1, math.ceil(run.total_cases / 5))
        done = int(round(run.progress * run.total_cases)) + step
        done = min(done, run.total_cases)
        # Stable per-run quality target so the trend converges smoothly.
        rng = random.Random(run.id)
        target = 0.78 + rng.random() * 0.2
        passed = int(round(done * target))
        run.passed_cases = passed
        run.failed_cases = done - passed
        run.progress = done / run.total_cases
        run.pass_rate = passed / done if done else 0.0
        run.trend.append({"completed": done, "pass_rate": round(run.pass_rate, 4)})
        run.updated_at = time.time()
        if done >= run.total_cases:
            run.status = (
                EvaluationStatus.PASSED.value
                if run.pass_rate >= run.threshold
                else EvaluationStatus.FAILED.value
            )

    # ------------------------------------------------------------------ #
    # Fine-tune simulation
    # ------------------------------------------------------------------ #
    def list_finetunes(self) -> List[FineTuneJob]:
        self._auto_advance()
        with self._lock:
            return sorted(self._finetunes.values(), key=lambda j: j.created_at)

    def get_finetune(self, job_id: str) -> Optional[FineTuneJob]:
        self._auto_advance()
        with self._lock:
            return self._finetunes.get(job_id)

    def queue_finetune(self, payload: FineTuneJobRequest) -> FineTuneJob:
        job = FineTuneJob(
            id=_new_id("ft"),
            name=payload.name or f"{payload.base_model} tune",
            base_model=payload.base_model,
            dataset=payload.dataset,
            epochs=payload.epochs,
        )
        with self._lock:
            self._finetunes[job.id] = job
        self._persist()
        return job

    def _advance_finetune(self, job: FineTuneJob) -> None:
        if job.status not in FINE_TUNE_PROGRESSION[:-1]:
            return
        idx = FINE_TUNE_PROGRESSION.index(job.status)
        job.status = FINE_TUNE_PROGRESSION[idx + 1]
        rng = random.Random(job.id)
        if job.status == FineTuneStatus.RUNNING.value:
            job.progress = 0.5
            job.loss = round(0.9 - rng.random() * 0.2, 4)
        elif job.status == FineTuneStatus.READY.value:
            job.progress = 1.0
            job.loss = round((job.loss or 0.7) * 0.45, 4)
        job.updated_at = time.time()

    # ------------------------------------------------------------------ #
    # Manual + automatic progression
    # ------------------------------------------------------------------ #
    def advance(self) -> Dict[str, int]:
        """Advance every in-flight evaluation and fine-tune by one step."""
        with self._lock:
            evals = [
                r
                for r in self._evaluations.values()
                if r.status
                in (EvaluationStatus.QUEUED.value, EvaluationStatus.RUNNING.value)
            ]
            for run in evals:
                self._advance_evaluation(run)
            jobs = [
                j
                for j in self._finetunes.values()
                if j.status in FINE_TUNE_PROGRESSION[:-1]
            ]
            for job in jobs:
                self._advance_finetune(job)
        self._persist()
        return {"evaluations": len(evals), "finetunes": len(jobs)}

    def _auto_advance(self) -> None:
        """Advance simulations based on elapsed wall-clock time."""
        now = time.time()
        changed = False
        with self._lock:
            for run in self._evaluations.values():
                if run.status in (
                    EvaluationStatus.QUEUED.value,
                    EvaluationStatus.RUNNING.value,
                ):
                    steps = int((now - run.updated_at) // _EVAL_STEP_SECONDS)
                    for _ in range(steps):
                        self._advance_evaluation(run)
                        changed = True
                        if run.status not in (
                            EvaluationStatus.QUEUED.value,
                            EvaluationStatus.RUNNING.value,
                        ):
                            break
            for job in self._finetunes.values():
                if job.status in FINE_TUNE_PROGRESSION[:-1]:
                    steps = int((now - job.updated_at) // _FT_STEP_SECONDS)
                    for _ in range(steps):
                        self._advance_finetune(job)
                        changed = True
                        if job.status not in FINE_TUNE_PROGRESSION[:-1]:
                            break
        if changed:
            self._persist()

    # ------------------------------------------------------------------ #
    # KPIs
    # ------------------------------------------------------------------ #
    def kpis(self) -> Dict[str, Any]:
        self._auto_advance()
        with self._lock:
            active_agents = sum(
                1
                for r in self._collections[Section.AGENTS.value].values()
                if r.status in ACTIVE_STATUS[Section.AGENTS.value]
            )
            connected_tools = sum(
                1
                for r in self._collections[Section.TOOLS.value].values()
                if r.status in ACTIVE_STATUS[Section.TOOLS.value]
            )
            finished = [
                r
                for r in self._evaluations.values()
                if r.status
                in (EvaluationStatus.PASSED.value, EvaluationStatus.FAILED.value)
            ]
            eval_pass_rate = (
                sum(r.pass_rate for r in finished) / len(finished) if finished else 0.0
            )
            guardrail_blocks = self._guardrail_blocks
        return {
            "active_agents": active_agents,
            "tools_connected": connected_tools,
            "eval_pass_rate": round(eval_pass_rate, 4),
            "guardrail_blocks": guardrail_blocks,
        }

    # ------------------------------------------------------------------ #
    # Workspace draft + deploy
    # ------------------------------------------------------------------ #
    def get_draft(self) -> WorkspaceDraft:
        with self._lock:
            return self._draft.model_copy(deep=True)

    def save_draft(self, draft: WorkspaceDraft) -> WorkspaceDraft:
        with self._lock:
            self._draft = draft
        self._persist()
        return draft

    def deploy(self, workspace: str, environment: str, notes: str) -> Dict[str, Any]:
        self._auto_advance()
        kpis = self.kpis()
        record = {
            "id": _new_id("deploy"),
            "workspace": workspace,
            "environment": environment,
            "notes": notes,
            "status": "succeeded",
            "deployed_at": time.time(),
            "snapshot": kpis,
        }
        with self._lock:
            self._deploy_history.insert(0, record)
            self._deploy_history = self._deploy_history[:50]
        self._persist()
        return record

    def deploy_history(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._deploy_history)

    # ------------------------------------------------------------------ #
    # Workflows, approvals, traces
    # ------------------------------------------------------------------ #
    def list_workflows(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = list(self._workflows.values())
        return sorted(rows, key=lambda r: r.get("created_at", 0.0), reverse=True)

    def get_workflow(self, workflow_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._workflows.get(workflow_id)
        return dict(row) if row else None

    def ensure_workflow(self, name: str, actor: str, description: str = "") -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            for row in self._workflows.values():
                if str(row.get("name", "")).strip().lower() == name.strip().lower():
                    return dict(row)
            wid = _new_id("wf")
            row = {
                "id": wid,
                "name": name,
                "description": description,
                "owner": actor,
                "status": "active",
                "created_at": now,
                "updated_at": now,
            }
            self._workflows[wid] = row
        self._persist()
        return dict(row)

    def list_workflow_runs(self, workflow_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            rows = list(self._workflow_runs.values())
        if workflow_id:
            rows = [r for r in rows if r.get("workflow_id") == workflow_id]
        return sorted(rows, key=lambda r: r.get("started_at", 0.0), reverse=True)

    def get_workflow_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._workflow_runs.get(run_id)
        return dict(row) if row else None

    def _append_workflow_event(self, run_id: str, event_type: str, actor: str, detail: Dict[str, Any]) -> Dict[str, Any]:
        evt = {
            "id": _new_id("wev"),
            "run_id": run_id,
            "type": event_type,
            "actor": actor,
            "at": time.time(),
            "detail": detail,
        }
        self._workflow_events.setdefault(run_id, []).append(evt)
        return evt

    def list_workflow_events(self, run_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = list(self._workflow_events.get(run_id, []))
        return sorted(rows, key=lambda r: r.get("at", 0.0))

    def start_workflow_run(self, workflow_id: str, actor: str, role: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            workflow = self._workflows.get(workflow_id)
            if workflow is None:
                raise KeyError("Workflow not found")
            run_id = _new_id("wfr")
            trace_id = _new_id("trc")
            run = {
                "run_id": run_id,
                "workflow_id": workflow_id,
                "actor": actor,
                "role": role,
                "status": "running",
                "input": payload,
                "output": None,
                "started_at": now,
                "ended_at": None,
                "trace_id": trace_id,
                "suspend_payload": None,
                "resume_payload": None,
            }
            self._workflow_runs[run_id] = run
            self._workflow_events[run_id] = []
            self._append_workflow_event(run_id, "run_started", actor, {"status": "running"})
            self._traces[trace_id] = {
                "trace_id": trace_id,
                "run_id": run_id,
                "workflow_id": workflow_id,
                "status": "running",
                "started_at": now,
                "ended_at": None,
                "spans": [
                    {
                        "span_id": _new_id("spn"),
                        "name": "workflow.start",
                        "status": "ok",
                        "started_at": now,
                        "ended_at": now,
                        "attrs": {"actor": actor, "role": role},
                    }
                ],
            }
        self._persist()
        return dict(run)

    def _set_run_status(self, run_id: str, status: str, actor: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            run = self._workflow_runs.get(run_id)
            if run is None:
                raise KeyError("Workflow run not found")
            run["status"] = status
            if status in {"completed", "failed", "canceled"}:
                run["ended_at"] = now
            if status == "suspended":
                run["suspend_payload"] = payload or {}
                aid = _new_id("apr")
                self._approvals[aid] = {
                    "approval_id": aid,
                    "run_id": run_id,
                    "workflow_id": run.get("workflow_id"),
                    "action": "resume_workflow",
                    "risk_level": (payload or {}).get("risk_level", "high"),
                    "required_role": (payload or {}).get("required_role", "admin"),
                    "status": "pending",
                    "requested_by": actor,
                    "approver": None,
                    "decision": None,
                    "comment": "",
                    "timestamp": now,
                }
                run["approval_id"] = aid
            if status == "running" and payload is not None:
                run["resume_payload"] = payload
            self._append_workflow_event(run_id, f"run_{status}", actor, payload or {})
            trace_id = run.get("trace_id")
            trace = self._traces.get(trace_id) if trace_id else None
            if trace is not None:
                trace["status"] = status
                if status in {"completed", "failed", "canceled"}:
                    trace["ended_at"] = now
                trace.setdefault("spans", []).append(
                    {
                        "span_id": _new_id("spn"),
                        "name": f"workflow.{status}",
                        "status": "ok",
                        "started_at": now,
                        "ended_at": now,
                        "attrs": payload or {},
                    }
                )
        self._persist()
        return dict(run)

    def suspend_workflow_run(self, run_id: str, actor: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self._set_run_status(run_id, "suspended", actor, payload)

    def resume_workflow_run(self, run_id: str, actor: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self._set_run_status(run_id, "running", actor, payload)

    def cancel_workflow_run(self, run_id: str, actor: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self._set_run_status(run_id, "canceled", actor, payload)

    def complete_workflow_run(self, run_id: str, actor: str, output: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            run = self._workflow_runs.get(run_id)
            if run is None:
                raise KeyError("Workflow run not found")
            run["output"] = output
        return self._set_run_status(run_id, "completed", actor, {"output_keys": sorted(output.keys())})

    def list_approvals(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            rows = list(self._approvals.values())
        if status:
            rows = [r for r in rows if r.get("status") == status]
        return sorted(rows, key=lambda r: r.get("timestamp", 0.0), reverse=True)

    def decide_approval(self, approval_id: str, decision: str, approver: str, comment: str = "") -> Dict[str, Any]:
        if decision not in {"approved", "rejected"}:
            raise ValueError("Unsupported approval decision")
        now = time.time()
        with self._lock:
            row = self._approvals.get(approval_id)
            if row is None:
                raise KeyError("Approval not found")
            row["status"] = decision
            row["decision"] = decision
            row["approver"] = approver
            row["comment"] = comment
            row["timestamp"] = now
            run_id = row.get("run_id")
            run = self._workflow_runs.get(run_id) if run_id else None
            if run is not None:
                self._append_workflow_event(str(run_id), f"approval_{decision}", approver, {"approval_id": approval_id, "comment": comment})
        self._persist()
        return dict(row)

    def list_traces(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = list(self._traces.values())
        return sorted(rows, key=lambda r: r.get("started_at", 0.0), reverse=True)

    def get_trace(self, trace_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._traces.get(trace_id)
        return dict(row) if row else None

    def get_trace_spans(self, trace_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            trace = self._traces.get(trace_id)
            spans = list((trace or {}).get("spans", []))
        return sorted(spans, key=lambda s: s.get("started_at", 0.0))

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #
    def _persist(self) -> None:
        snapshot = {
            "collections": {
                section: [r.model_dump(mode="json") for r in items.values()]
                for section, items in self._collections.items()
            },
            "evaluations": [r.model_dump(mode="json") for r in self._evaluations.values()],
            "finetunes": [j.model_dump(mode="json") for j in self._finetunes.values()],
            "guardrail_blocks": self._guardrail_blocks,
            "draft": self._draft.model_dump(mode="json"),
            "deploy_history": self._deploy_history,
            "agent_memory": self._agent_memory,
            "agent_data": self._agent_data,
            "workflows": list(self._workflows.values()),
            "workflow_runs": list(self._workflow_runs.values()),
            "workflow_events": self._workflow_events,
            "approvals": list(self._approvals.values()),
            "traces": list(self._traces.values()),
        }
        try:
            _DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = _SNAPSHOT.with_suffix(".tmp")
            tmp.write_text(json.dumps(snapshot, indent=2))
            tmp.replace(_SNAPSHOT)
        except OSError:
            # Persistence is best-effort; the in-memory state remains authoritative.
            pass

    def _load(self) -> bool:
        if not _SNAPSHOT.is_file():
            return False
        try:
            snapshot = json.loads(_SNAPSHOT.read_text())
        except (OSError, json.JSONDecodeError):
            return False
        with self._lock:
            for section, items in snapshot.get("collections", {}).items():
                if section in self._collections:
                    self._collections[section] = {
                        item["id"]: ResourceRecord(**item) for item in items
                    }
            self._evaluations = {
                item["id"]: EvaluationRun(**item)
                for item in snapshot.get("evaluations", [])
            }
            self._finetunes = {
                item["id"]: FineTuneJob(**item)
                for item in snapshot.get("finetunes", [])
            }
            self._guardrail_blocks = snapshot.get("guardrail_blocks", 0)
            if snapshot.get("draft"):
                self._draft = WorkspaceDraft(**snapshot["draft"])
            self._deploy_history = snapshot.get("deploy_history", [])
            self._agent_memory = snapshot.get("agent_memory", {})
            self._agent_data = snapshot.get("agent_data", {})
            self._workflows = {
                item["id"]: item for item in snapshot.get("workflows", []) if isinstance(item, dict) and item.get("id")
            }
            self._workflow_runs = {
                item["run_id"]: item for item in snapshot.get("workflow_runs", []) if isinstance(item, dict) and item.get("run_id")
            }
            self._workflow_events = {
                key: value
                for key, value in snapshot.get("workflow_events", {}).items()
                if isinstance(key, str) and isinstance(value, list)
            }
            self._approvals = {
                item["approval_id"]: item for item in snapshot.get("approvals", []) if isinstance(item, dict) and item.get("approval_id")
            }
            self._traces = {
                item["trace_id"]: item for item in snapshot.get("traces", []) if isinstance(item, dict) and item.get("trace_id")
            }
        return True

    # ------------------------------------------------------------------ #
    # Seed data (first run only)
    # ------------------------------------------------------------------ #
    def _default_catalog(self) -> Dict[str, List[Dict[str, Any]]]:
        return {
            Section.AGENTS.value: [
                {
                    "name": "Research Orchestrator",
                    "kind": "orchestrator",
                    "status": "active",
                    "description": "Routes research questions across graph, web, and document tools.",
                    "config": {
                        "tags": "research, orchestration",
                        "prompt": "Plan, retrieve evidence, then synthesize with citations.",
                        "use_graph": True,
                        "use_tools": True,
                        "use_memory": True,
                        "use_guardrails": True,
                        "use_data": True,
                        "context_budget": 700,
                    },
                },
                {
                    "name": "Compliance Reviewer",
                    "kind": "reviewer",
                    "status": "active",
                    "description": "Evaluates policy and risk with guardrails enabled.",
                    "config": {
                        "tags": "compliance, risk",
                        "prompt": "Use policy sources first and explain any violations clearly.",
                        "use_graph": True,
                        "use_tools": True,
                        "use_memory": True,
                        "use_guardrails": True,
                        "use_data": True,
                        "context_budget": 650,
                    },
                },
                {
                    "name": "Draft Assistant",
                    "kind": "assistant",
                    "status": "draft",
                    "description": "General drafting assistant for iterative editing workflows.",
                    "config": {
                        "tags": "drafting",
                        "prompt": "Draft concise, structured responses and ask clarifying questions.",
                        "use_graph": False,
                        "use_tools": True,
                        "use_memory": True,
                        "use_guardrails": True,
                        "use_data": False,
                        "context_budget": 500,
                    },
                },
                {
                    "name": "General Tools Explorer",
                    "kind": "explorer",
                    "status": "active",
                    "description": "Sample explorer agent wired to the full general-purpose toolset.",
                    "config": {
                        "tags": "sample, explorer, tools",
                        "prompt": "Select the best tool for each task and explain tool choice briefly.",
                        "use_graph": True,
                        "use_tools": True,
                        "use_memory": True,
                        "use_guardrails": True,
                        "use_data": True,
                        "context_budget": 800,
                        "tool_profile": [
                            "Graph Retriever",
                            "Web Search",
                            "Email Assistant",
                            "Docs Workspace",
                            "Sheets Analyst",
                            "Task Planner",
                            "GitHub Repo",
                        ],
                    },
                },
                {
                    "name": "Data & BI Explorer",
                    "kind": "explorer",
                    "status": "active",
                    "description": "Sample explorer agent focused on data, dashboarding, and reporting.",
                    "config": {
                        "tags": "sample, explorer, data",
                        "prompt": "Use tabular tools first, then produce concise KPI summaries.",
                        "use_graph": True,
                        "use_tools": True,
                        "use_memory": True,
                        "use_guardrails": True,
                        "use_data": True,
                        "context_budget": 750,
                        "tool_profile": [
                            "Sheets Analyst",
                            "Power BI Connector",
                            "Tableau Connector",
                            "Cloud Drive",
                        ],
                    },
                },
            ],
            Section.TOOLS.value: [
                {
                    "name": "Graph Retriever",
                    "kind": "retrieval",
                    "status": "connected",
                    "description": "Graph-aware retrieval over indexed knowledge.",
                    "config": {"endpoint": "http://127.0.0.1:8200/graphrag/query"},
                },
                {
                    "name": "Web Search",
                    "kind": "search",
                    "status": "disabled",
                    "description": "Chrome DevTools MCP integration for live browser navigation, DOM inspection, screenshot capture, and console/network debugging.",
                    "config": {
                        "endpoint": "http://127.0.0.1:8765/chrome-devtools-mcp",
                        "method": "POST",
                        "mcp_command": "npx",
                        "mcp_args": ["-y", "chrome-devtools-mcp@latest", "--headless"],
                        "mcp_server_name": "chrome-devtools",
                    },
                },
               
                {
                    "name": "Design Board",
                    "kind": "design",
                    "status": "disabled",
                    "description": "Unity MCP integration for scene/object orchestration, script edits, asset workflows, and test automation from the Studio.",
                    "config": {
                        "endpoint": "http://127.0.0.1:8766/unity-mcp",
                        "method": "POST",
                        "mcp_command": "uvx",
                        "mcp_args": ["--from", "mcpforunityserver", "mcp-for-unity"],
                        "mcp_server_name": "unity-mcp",
                    },
                },
                
                # ---- Open-source / AI-native tool catalog ------------------
                # Web search & scraping (token-efficient, LLM-ready output).
                {
                    "name": "SearXNG Search",
                    "kind": "search",
                    "status": "disabled",
                    "description": "Privacy-respecting, self-hostable metasearch aggregating 70+ engines. Point at your local SearXNG instance.",
                    "config": {"endpoint": "http://localhost:8080/search", "method": "GET"},
                },
                {
                    "name": "Firecrawl",
                    "kind": "search",
                    "status": "disabled",
                    "description": "AI-native web search + site crawler returning clean LLM-ready Markdown/JSON. Set auth_header to 'Authorization: Bearer fc-...'.",
                    "config": {"endpoint": "https://api.firecrawl.dev/v1/search", "method": "POST", "auth_header": "Authorization: Bearer YOUR_FIRECRAWL_KEY"},
                },
                {
                    "name": "Tavily Search",
                    "kind": "search",
                    "status": "disabled",
                    "description": "Search engine built for AI agents with native citation support. Set auth_header to 'Authorization: Bearer tvly-...'.",
                    "config": {"endpoint": "https://api.tavily.com/search", "method": "POST", "auth_header": "Authorization: Bearer YOUR_TAVILY_KEY"},
                },
                {
                    "name": "Exa.ai Search",
                    "kind": "search",
                    "status": "disabled",
                    "description": "Neural search for deep research with citations. Set auth_header to 'x-api-key: ...'.",
                    "config": {"endpoint": "https://api.exa.ai/search", "method": "POST", "auth_header": "x-api-key: YOUR_EXA_KEY"},
                },
                # Code execution sandboxes (hardened isolation).
                {
                    "name": "E2B Sandbox",
                    "kind": "execution",
                    "status": "disabled",
                    "description": "MicroVM runtime for agents to safely run Python/JS, install packages, and return charts. Set auth_header to 'X-API-Key: e2b_...'.",
                    "config": {"endpoint": "https://api.e2b.dev/sandboxes", "method": "POST", "auth_header": "X-API-Key: YOUR_E2B_KEY"},
                },
                {
                    "name": "Piston Runner",
                    "kind": "execution",
                    "status": "disabled",
                    "description": "Container-isolated multi-language code execution over a simple HTTP API. Self-host or use the public emkc.org endpoint.",
                    "config": {"endpoint": "https://emkc.org/api/v2/piston/execute", "method": "POST"},
                },
                # Productivity & workspaces (unified automation + native connectors).
                {
                    "name": "n8n Workflows",
                    "kind": "automation",
                    "status": "disabled",
                    "description": "Self-hosted workflow automation (Zapier alternative). Expose one webhook to orchestrate Slack, Email, Sheets, Teams. Point at your local n8n webhook URL.",
                    "config": {"endpoint": "http://localhost:5678/webhook/veritasgraph", "method": "POST"},
                },
                {
                    "name": "GitHub MCP Server",
                    "kind": "development",
                    "status": "disabled",
                    "description": "Official GitHub MCP server — read repos, manage issues/PRs, inspect code in natural language. Set auth_header to 'Authorization: Bearer ghp_...'.",
                    "config": {"endpoint": "https://api.githubcopilot.com/mcp/", "method": "POST", "auth_header": "Authorization: Bearer YOUR_GITHUB_PAT"},
                },
                {
                    "name": "Google Workspace MCP",
                    "kind": "document",
                    "status": "disabled",
                    "description": "Bridge AI clients to Google Drive, Docs, and Sheets. Point at your local Google Workspace MCP server.",
                    "config": {"endpoint": "http://localhost:8000/mcp", "method": "POST"},
                },
                {
                    "name": "VeritasGraph MCP · Query",
                    "kind": "mcp",
                    "status": "connected",
                    "description": "Graph-grounded, multi-hop answer with citations via the local VeritasGraph MCP server.",
                    "config": {"endpoint": "http://127.0.0.1:8200/mcp/tools/veritasgraph_query"},
                },
                {
                    "name": "VeritasGraph MCP · Search",
                    "kind": "mcp",
                    "status": "connected",
                    "description": "Fast subgraph lookup (entities + relationships) via the local VeritasGraph MCP server.",
                    "config": {"endpoint": "http://127.0.0.1:8200/mcp/tools/veritasgraph_search_entities"},
                }, {
                    "name": "Code Runner",
                    "kind": "execution",
                    "status": "disabled",
                    "description": "Sandboxed code execution for deterministic snippets.",
                    "config": {"endpoint": "https://api.example.local/code-runner"},
                },
                {
                    "name": "Slack Connector",
                    "kind": "communication",
                    "status": "disabled",
                    "description": "Post updates and fetch channel context.",
                    "config": {"endpoint": "https://api.example.local/slack"},
                },
                {
                    "name": "Teams Connector",
                    "kind": "communication",
                    "status": "disabled",
                    "description": "Send and read Microsoft Teams messages.",
                    "config": {"endpoint": "https://api.example.local/teams"},
                },
                {
                    "name": "Email Assistant",
                    "kind": "email",
                    "status": "disabled",
                    "description": "Compose, classify, and route email actions.",
                    "config": {"endpoint": "https://api.example.local/email"},
                },
                {
                    "name": "Docs Workspace",
                    "kind": "document",
                    "status": "disabled",
                    "description": "Create and edit long-form docs.",
                    "config": {"endpoint": "https://api.example.local/docs"},
                },
                {
                    "name": "Sheets Analyst",
                    "kind": "spreadsheet",
                    "status": "disabled",
                    "description": "Tabular analysis and formula generation.",
                    "config": {"endpoint": "https://api.example.local/sheets"},
                },
                {
                    "name": "Slides Builder",
                    "kind": "presentation",
                    "status": "disabled",
                    "description": "Generate decks from structured outlines.",
                    "config": {"endpoint": "https://api.example.local/slides"},
                },
                {
                    "name": "Cloud Drive",
                    "kind": "storage",
                    "status": "disabled",
                    "description": "Search, upload, and share workspace files.",
                    "config": {"endpoint": "https://api.example.local/drive"},
                },
                {
                    "name": "Task Planner",
                    "kind": "project",
                    "status": "disabled",
                    "description": "Track tasks across boards and sprints.",
                    "config": {"endpoint": "https://api.example.local/tasks"},
                },{
                    "name": "GitHub Repo",
                    "kind": "development",
                    "status": "disabled",
                    "description": "Read issues, PRs, and repository metadata.",
                    "config": {"endpoint": "https://api.example.local/github"},
                },
                {
                    "name": "Postman API Runner",
                    "kind": "development",
                    "status": "disabled",
                    "description": "Execute and validate API collections.",
                    "config": {"endpoint": "https://api.example.local/postman"},
                },
                {
                    "name": "Power BI Connector",
                    "kind": "bi",
                    "status": "disabled",
                    "description": "Publish metrics to Power BI dashboards.",
                    "config": {"endpoint": "https://api.example.local/powerbi"},
                },
                {
                    "name": "Tableau Connector",
                    "kind": "bi",
                    "status": "disabled",
                    "description": "Sync curated datasets into Tableau workbooks.",
                    "config": {"endpoint": "https://api.example.local/tableau"},
                },
                {
                    "name": "AI Assistant Bridge",
                    "kind": "ai",
                    "status": "disabled",
                    "description": "Route requests to approved assistant providers.",
                    "config": {"endpoint": "https://api.example.local/ai-bridge"},
                }
            ],
            Section.KNOWLEDGE.value: [
                {
                    "name": "Policy Corpus",
                    "kind": "documents",
                    "status": "indexed",
                    "description": "Policy and compliance source corpus.",
                    "config": {},
                },
                {
                    "name": "Product Wiki",
                    "kind": "documents",
                    "status": "indexing",
                    "description": "Technical and product knowledge wiki.",
                    "config": {},
                },
            ],
            Section.GUARDRAILS.value: [
                {
                    "name": "PII Filter",
                    "kind": "pii",
                    "status": "enforcing",
                    "description": "Redacts emails, phones, and sensitive IDs.",
                    "config": {},
                },
                {
                    "name": "Toxicity Monitor",
                    "kind": "safety",
                    "status": "monitoring",
                    "description": "Flags harmful or unsafe output patterns.",
                    "config": {},
                },
            ],
            Section.MEMORY.value: [
                {
                    "name": "Session Memory",
                    "kind": "short_term",
                    "status": "active",
                    "description": "Conversation-level short-term context.",
                    "config": {},
                },
                {
                    "name": "Knowledge Notes",
                    "kind": "long_term",
                    "status": "active",
                    "description": "Persisted long-term notes and summaries.",
                    "config": {},
                },
            ],
            Section.DATA.value: [
                {
                    "name": "Support Tickets",
                    "kind": "table",
                    "status": "ready",
                    "description": "Operational support history and tags.",
                    "config": {},
                },
                {
                    "name": "Telemetry Stream",
                    "kind": "stream",
                    "status": "syncing",
                    "description": "Near-real-time events and metrics stream.",
                    "config": {},
                },
            ],
        }

    def _ensure_default_catalog(self) -> None:
        changed = False
        catalog = self._default_catalog()
        with self._lock:
            for section, rows in catalog.items():
                by_name = {r.name: r for r in self._collections[section].values()}
                for row in rows:
                    existing = by_name.get(row["name"])
                    if existing is None:
                        record = ResourceRecord(
                            id=_new_id(section[:3]),
                            section=section,
                            name=row["name"],
                            kind=row.get("kind"),
                            status=row.get("status") or DEFAULT_STATUS[section],
                            description=row.get("description", ""),
                            config=row.get("config", {}),
                        )
                        self._collections[section][record.id] = record
                        changed = True
                        continue

                    # Backfill descriptive defaults without overriding user edits.
                    if not existing.description and row.get("description"):
                        existing.description = row["description"]
                        existing.updated_at = time.time()
                        changed = True
                    if not existing.config and row.get("config"):
                        existing.config = row["config"]
                        existing.updated_at = time.time()
                        changed = True

            if self._guardrail_blocks <= 0:
                self._guardrail_blocks = 12
                changed = True

        if changed:
            self._persist()

    def _seed(self) -> None:
        seeds = self._default_catalog()
        with self._lock:
            for section, rows in seeds.items():
                for row in rows:
                    record = ResourceRecord(
                        id=_new_id(section[:3]),
                        section=section,
                        name=row["name"],
                        kind=row.get("kind"),
                        status=row.get("status") or DEFAULT_STATUS[section],
                        description=row.get("description", ""),
                        config=row.get("config", {}),
                    )
                    self._collections[section][record.id] = record
            self._guardrail_blocks = 12
        self._persist()


# Module-level singleton, mirroring the data_adapter pattern.
store = StudioStore()
