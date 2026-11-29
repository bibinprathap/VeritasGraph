from dataclasses import dataclass, field
from typing import Any


@dataclass
class StreamState:
    """Accumulator for OpenAI-style chat completion deltas."""

    content: str = ""
    reasoning_content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)


def _ensure_tool_call(state: StreamState, index: int) -> dict[str, Any]:
    while len(state.tool_calls) <= index:
        state.tool_calls.append(
            {
                "id": "",
                "type": "function",
                "function": {"name": "", "arguments": ""},
            }
        )
    return state.tool_calls[index]


def apply_delta(state: StreamState, delta: dict[str, Any]) -> StreamState:
    """Apply one delta chunk into the accumulator state."""
    if not delta:
        return state

    content = delta.get("content")
    if isinstance(content, str):
        state.content += content

    reasoning = delta.get("reasoning_content")
    if isinstance(reasoning, str):
        state.reasoning_content += reasoning

    tool_calls = delta.get("tool_calls")
    if isinstance(tool_calls, list):
        for raw in tool_calls:
            if not isinstance(raw, dict):
                continue
            idx = raw.get("index")
            if not isinstance(idx, int):
                idx = len(state.tool_calls)
            current = _ensure_tool_call(state, idx)

            raw_id = raw.get("id")
            if isinstance(raw_id, str):
                current["id"] += raw_id

            function = raw.get("function")
            if isinstance(function, dict):
                name = function.get("name")
                if isinstance(name, str):
                    current["function"]["name"] += name
                args = function.get("arguments")
                if isinstance(args, str):
                    current["function"]["arguments"] += args

    return state
