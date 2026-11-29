import json
import re
import time
from typing import Any

_TOOL_CALL_RE = re.compile(r"<tool_call>(.*?)</tool_call>", re.DOTALL)


def _coerce_arguments(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def normalize_tool_calls(tool_calls: Any) -> list[dict[str, Any]]:
    """Normalize tool-calls from typed objects or plain dict payloads."""
    normalized: list[dict[str, Any]] = []
    if not tool_calls:
        return normalized
    for index, item in enumerate(tool_calls):
        if hasattr(item, "function"):
            function = getattr(item, "function")
            name = getattr(function, "name", "") or ""
            arguments_raw = getattr(function, "arguments", "{}")
            call_id = getattr(item, "id", "") or f"call_{int(time.time())}_{index}"
        else:
            function = item.get("function", {}) if isinstance(item, dict) else {}
            name = function.get("name", "") if isinstance(function, dict) else ""
            arguments_raw = function.get("arguments", "{}") if isinstance(function, dict) else "{}"
            call_id = item.get("id", "") if isinstance(item, dict) else ""
            if not call_id:
                call_id = f"call_{int(time.time())}_{index}"

        arguments = _coerce_arguments(arguments_raw)
        normalized.append(
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(arguments, ensure_ascii=False),
                },
            }
        )
    return normalized


def extract_tool_calls_from_text(text: str) -> tuple[str, list[dict[str, Any]]]:
    """Extract embedded <tool_call> blocks and return cleaned content + calls."""
    calls: list[dict[str, Any]] = []
    if not text:
        return "", calls

    matches = _TOOL_CALL_RE.findall(text)
    for index, raw in enumerate(matches):
        try:
            payload = json.loads(raw.strip())
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        name = str(payload.get("name", "")).strip()
        if not name:
            continue
        arguments = _coerce_arguments(payload.get("arguments", {}))
        calls.append(
            {
                "id": f"call_{int(time.time())}_{index}",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(arguments, ensure_ascii=False),
                },
            }
        )

    cleaned = _TOOL_CALL_RE.sub("", text).strip()
    return cleaned, calls
