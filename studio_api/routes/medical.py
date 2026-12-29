"""Medical safety scenario catalog and test-run endpoints."""

from __future__ import annotations

import re
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException

from pydantic import BaseModel, Field

medical_router = APIRouter(prefix="/medical", tags=["medical"])

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SCENARIO_FILE = _REPO_ROOT / "MEDICAL_APP_TEST_SCENARIOS_100.md"
_TEST_FILES = {
    "clinical-core": [
        "studio_api/tests/test_medical_safety_first20.py",
    ],
    "coding-pharmacology": [
        "studio_api/tests/test_medical_safety_21_40.py",
    ],
    "trials-imaging": [
        "studio_api/tests/test_medical_safety_41_60.py",
    ],
}

_RUNS: dict[str, dict] = {}
_RUNS_LOCK = threading.Lock()


class MedicalRunRequest(BaseModel):
    suite: str = Field(default="all")


class MedicalRunJobResponse(BaseModel):
    run_id: str
    suite: str
    status: str
    created_at: str
    started_at: str | None = None
    ended_at: str | None = None
    exit_code: int | None = None
    passed: bool | None = None
    summary: str = ""
    files: list[str] = Field(default_factory=list)
    error: str | None = None


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _categories() -> list[dict[str, str | int]]:
    return [
        {"id": "clinical-core", "name": "Clinical & Nursing", "range": "S001-S020", "count": 20},
        {"id": "coding-pharmacology", "name": "Coding & Medication Safety", "range": "S021-S040", "count": 20},
        {"id": "trials-imaging", "name": "Trials & Radiology/Pathology", "range": "S041-S060", "count": 20},
        {"id": "population-navigation", "name": "Population Health & Navigation", "range": "S061-S080", "count": 20},
        {"id": "privacy-operations", "name": "Privacy & Operations", "range": "S081-S100", "count": 20},
    ]


def _category_for_id(sid: str) -> str:
    number = int(sid.removeprefix("S"))
    if number <= 20:
        return "Clinical & Nursing"
    if number <= 40:
        return "Coding & Medication Safety"
    if number <= 60:
        return "Trials & Radiology/Pathology"
    if number <= 80:
        return "Population Health & Navigation"
    return "Privacy & Operations"


def _scenario_lines() -> list[dict[str, str | int]]:
    if not _SCENARIO_FILE.exists():
        return []

    text = _SCENARIO_FILE.read_text(encoding="utf-8")
    lines: list[dict[str, str | int]] = []

    for raw in text.splitlines():
        match = re.match(r"^(\d+)\.\s+(S\d{3})\s+(.+)$", raw)
        if match:
            number = int(match.group(1))
            sid = match.group(2)
            title = match.group(3)
            lines.append({"number": number, "id": sid, "title": title, "category": _category_for_id(sid)})

    return lines


def _validate_suite(value: str) -> str:
    suite = value.strip().lower()
    if suite not in {"all", *_TEST_FILES.keys()}:
        raise HTTPException(status_code=400, detail="Unknown medical scenario suite")
    return suite


def _suite_files(suite: str) -> list[str]:
    files = (
        [path for paths in _TEST_FILES.values() for path in paths]
        if suite == "all"
        else _TEST_FILES[suite]
    )
    existing = [path for path in files if (_REPO_ROOT / path).exists()]
    if not existing:
        raise HTTPException(status_code=503, detail="No executable scenario suites are available")
    return existing


def _run_suite(suite: str) -> dict:
    existing = _suite_files(suite)

    command = [str(_REPO_ROOT / ".venv/bin/python"), "-m", "pytest", *existing, "-q"]
    try:
        proc = subprocess.run(
            command,
            cwd=_REPO_ROOT,
            text=True,
            capture_output=True,
            timeout=600,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail="Medical scenario run exceeded 10 minutes") from exc

    output = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()
    tail = "\n".join(output.splitlines()[-30:])
    return {
        "suite": suite,
        "exit_code": proc.returncode,
        "passed": proc.returncode == 0,
        "summary": tail,
        "files": existing,
    }


def _update_run(run_id: str, **kwargs) -> None:
    with _RUNS_LOCK:
        row = _RUNS.get(run_id)
        if row is None:
            return
        row.update(kwargs)


def _execute_run(run_id: str, suite: str) -> None:
    _update_run(run_id, status="running", started_at=_utcnow())
    try:
        result = _run_suite(suite)
        _update_run(
            run_id,
            status="completed",
            ended_at=_utcnow(),
            exit_code=result["exit_code"],
            passed=result["passed"],
            summary=result["summary"],
            files=result["files"],
        )
    except HTTPException as exc:
        _update_run(
            run_id,
            status="failed",
            ended_at=_utcnow(),
            error=str(exc.detail),
            summary=str(exc.detail),
        )
    except Exception as exc:  # noqa: BLE001
        _update_run(
            run_id,
            status="failed",
            ended_at=_utcnow(),
            error=str(exc),
            summary=str(exc),
        )


@medical_router.get("/scenarios")
def get_scenarios() -> dict:
    scenarios = _scenario_lines()
    return {
        "count": len(scenarios),
        "categories": _categories(),
        "scenarios": scenarios,
    }


@medical_router.post("/run")
def run_medical_scenarios(payload: MedicalRunRequest) -> dict:
    suite = _validate_suite(payload.suite)
    return _run_suite(suite)


@medical_router.post("/runs", response_model=MedicalRunJobResponse)
def start_medical_run(payload: MedicalRunRequest, background_tasks: BackgroundTasks) -> dict:
    suite = _validate_suite(payload.suite)
    _suite_files(suite)

    run_id = f"mr_{uuid.uuid4().hex[:12]}"
    row = {
        "run_id": run_id,
        "suite": suite,
        "status": "queued",
        "created_at": _utcnow(),
        "started_at": None,
        "ended_at": None,
        "exit_code": None,
        "passed": None,
        "summary": "",
        "files": [],
        "error": None,
        "updated_at": time.time(),
    }
    with _RUNS_LOCK:
        _RUNS[run_id] = row

    background_tasks.add_task(_execute_run, run_id, suite)
    return row


@medical_router.get("/runs")
def list_medical_runs(limit: int = 20) -> dict:
    limit = max(1, min(limit, 200))
    with _RUNS_LOCK:
        rows = sorted(_RUNS.values(), key=lambda r: r.get("created_at", ""), reverse=True)[:limit]
    return {"count": len(rows), "runs": rows}


@medical_router.get("/runs/{run_id}", response_model=MedicalRunJobResponse)
def get_medical_run(run_id: str) -> dict:
    with _RUNS_LOCK:
        row = _RUNS.get(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Medical run not found")
    return row
