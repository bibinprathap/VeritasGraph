"""Small-model runtime parsing and streaming helpers.

These utilities intentionally avoid model-loading code and focus on protocol-level
message parsing for tool calls, thinking traces, and streaming deltas.
"""

from .messages import extract_json_object, split_thinking_and_content
from .parsing import extract_tool_calls_from_text, normalize_tool_calls
from .streaming import StreamState, apply_delta

__all__ = [
    "StreamState",
    "apply_delta",
    "extract_json_object",
    "split_thinking_and_content",
    "extract_tool_calls_from_text",
    "normalize_tool_calls",
]
