"""Roadmap tools shared by stdio, Studio HTTP and JSON-RPC. Lazy runtime imports."""

import base64
import logging
import os
from functools import wraps

from veritasgraph import pii

log = logging.getLogger(__name__)


def index_status(engine):
    with engine._read():
        index = getattr(engine, "_hybrid", None)
        model = os.getenv("VG_EMBED_MODEL", "nomic-embed-text")
        ready = (
            index is not None
            and index.revision == engine._version
            and index.model == model
        )
        return {
            "state": "ready" if ready else ("stale" if index else "missing"),
            "graph_revision": engine._version,
            "index_revision": index.revision if index else None,
            "model": model,
            "indexed_sources": len(index.ids) if index else 0,
            "sources": len(engine.sources),
        }


def _decode(encoded, limit):
    if len(encoded) > 4 * ((limit + 2) // 3):
        raise ValueError("File too large")
    raw = base64.b64decode(encoded, validate=True)
    if not 0 < len(raw) <= limit:
        raise ValueError("Invalid file size")
    return raw


def graph_tools(engine, role, actor, default_model):
    tools = []
    text = {"type": "string", "minLength": 1}
    file = {
        **text,
        "contentEncoding": "base64",
        "description": "Base64 bytes only, no file path or data URL.",
    }

    def tool(
        name,
        title,
        description,
        properties=None,
        required=(),
        *,
        tier="admin",
        readonly=False,
        destructive=False,
    ):
        props = properties or {}

        def register(fn):
            @wraps(fn)
            def call(args):
                try:
                    if set(args) - props.keys() or not set(required) <= args.keys():
                        raise ValueError(
                            "Invalid arguments. Check the tool input schema."
                        )
                    for k, v in args.items():
                        spec = props[k]
                        if spec["type"] == "string" and (
                            not isinstance(v, str) or not v.strip()
                        ):
                            raise ValueError(f"Expected a nonempty string for {k}")
                        if spec["type"] == "integer" and type(v) is not int:
                            raise ValueError(f"Expected an integer for {k}")
                        if "enum" in spec and v not in spec["enum"]:
                            raise ValueError(f"Invalid {k}")
                    return fn(**args)
                except ImportError:
                    return {"error": "Install the studio extra for graph operations."}
                except ValueError as exc:
                    return {"error": str(exc)}
                except Exception as exc:
                    log.exception("Graph operation %s failed", name)
                    return {
                        "error": str(getattr(exc, "detail", None) or type(exc).__name__)
                    }

            tools.append(
                {
                    "name": "veritasgraph_" + name,
                    "title": title,
                    "description": description,
                    "inputSchema": {
                        "type": "object",
                        "properties": props,
                        "required": list(required),
                        "additionalProperties": False,
                    },
                    "annotations": {
                        "readOnlyHint": readonly,
                        "destructiveHint": destructive,
                        "openWorldHint": False,
                    },
                    "_mode": tier,
                    "_handler": call,
                }
            )
            return call

        return register

    @tool(
        "quality",
        "Graph quality",
        "Read the graph score, metrics, affected IDs and review findings.",
        tier="read",
        readonly=True,
    )
    def quality():
        return pii.redact_payload(engine().quality(), role())

    @tool(
        "get_source",
        "Inspect source evidence",
        "Read a cited source and its page or timestamp under the caller's PII policy.",
        {"source_id": text},
        ["source_id"],
        tier="read",
        readonly=True,
    )
    def source(source_id):
        record = engine().quality_source(source_id)
        if not record:
            raise ValueError("Unknown source")
        return pii.redact_payload(record, role())

    @tool(
        "index_status",
        "Search index status",
        "Check whether this process can use hybrid retrieval.",
        tier="read",
        readonly=True,
    )
    def status():
        return index_status(engine())

    @tool(
        "reindex",
        "Rebuild search index",
        "Build local lexical and embedding indexes for the current graph revision.",
    )
    def reindex():
        from veritasgraph.hybrid import rebuild

        return rebuild(engine())

    @tool(
        "ingest_media",
        "Ingest media",
        "Queue a local media job. Poll media_status with the returned id. Maximum 24 MiB.",
        {"name": text, "content_base64": file, "model": text},
        ["name", "content_base64"],
    )
    def ingest(name, content_base64, model=None):
        from studio_api.routes.operations import enqueue_media
        from veritasgraph.media import LIMIT

        return enqueue_media(
            _decode(content_base64, LIMIT), name, model or default_model(), actor()
        )

    @tool(
        "media_status",
        "Media job status",
        "Get progress or outcome for a job in this process.",
        {"job_id": text},
        ["job_id"],
        readonly=True,
    )
    def job(job_id):
        from studio_api.routes.operations import status

        return status(job_id)

    @tool(
        "cancel_media",
        "Cancel media job",
        "Request cancellation at the next job checkpoint.",
        {"job_id": text},
        ["job_id"],
        destructive=True,
    )
    def cancel(job_id):
        from studio_api.routes.operations import cancel

        return cancel(job_id)

    @tool(
        "export_package",
        "Export knowledge package",
        "Return a sensitive .vgk archive as base64, excluding original files. Only export on explicit request.",
        readonly=True,
    )
    def export():
        from veritasgraph import packages

        raw = packages.export(engine())
        return {
            "filename": "knowledge.vgk",
            "bytes": len(raw),
            "content_base64": base64.b64encode(raw).decode("ascii"),
        }

    @tool(
        "inspect_package",
        "Preview knowledge package",
        "Validate a .vgk archive and preview additions and conflicts without writing.",
        {"content_base64": file},
        ["content_base64"],
        readonly=True,
    )
    def preview(content_base64):
        from veritasgraph import packages

        return packages.transfer(engine(), _decode(content_base64, packages.LIMIT))

    @tool(
        "import_package",
        "Apply knowledge package",
        "Import a previously inspected .vgk archive. Requires confirm=true. Preserves local records and snapshots before changes.",
        {"content_base64": file, "confirm": {"type": "boolean", "enum": [True]}},
        ["content_base64", "confirm"],
        destructive=True,
    )
    def apply(content_base64, confirm):
        from studio_api.routes.operations import import_package
        from veritasgraph.packages import LIMIT

        if confirm is not True:
            raise ValueError("Explicit confirmation required")
        return import_package(_decode(content_base64, LIMIT), True, actor())

    @tool(
        "automation_status",
        "Automation and plugins",
        "List local plugin versions, trigger configuration and recent graph workflow runs.",
        readonly=True,
    )
    def history():
        from studio_api.routes.operations import history

        result = history()
        result["config"] = result["config"].model_dump()
        return result

    @tool(
        "configure_automation",
        "Configure graph automation",
        "Replace the trigger and workflow settings. Scheduled triggers require a running Studio.",
        {
            "trigger": {"type": "string", "enum": ["manual", "ingest", "scheduled"]},
            "interval": {
                "type": "integer",
                "minimum": 60,
                "maximum": 86400,
                "default": 3600,
            },
            "retries": {"type": "integer", "minimum": 0, "maximum": 2, "default": 0},
            "rule": {**text, "default": "review"},
            "step": {**text, "default": "reindex"},
        },
        ["trigger"],
        destructive=True,
    )
    def configure(**args):
        from studio_api.routes.operations import Automation, configure_automation

        return configure_automation(Automation(**args), actor()).model_dump()

    @tool(
        "run_automation",
        "Run graph automation",
        "Score the graph, request review when flagged, and execute the configured step. Reuse key to deduplicate.",
        {"key": {**text, "maxLength": 128}},
        ["key"],
    )
    def run(key):
        from studio_api.routes.operations import trigger

        if len(key) > 128:
            raise ValueError("Key exceeds 128 characters")
        return trigger("manual:" + key, actor())

    @tool(
        "automation_action",
        "Review graph workflow",
        "Approve, reject, retry or cancel a managed run only on an explicit administrator decision.",
        {
            "run_id": text,
            "action": {
                "type": "string",
                "enum": ["approve", "reject", "retry", "cancel"],
            },
        },
        ["run_id", "action"],
        destructive=True,
    )
    def action(run_id, action):
        from studio_api.routes.operations import decide_run

        return decide_run(run_id, action, actor())

    return tools
