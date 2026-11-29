import json
import re
from typing import Any, Optional, Tuple

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def extract_json_object(text: str) -> Optional[dict[str, Any]]:
    """Best-effort extraction of a single JSON object from model text."""
    if not text:
        return None
    cleaned = _FENCE_RE.sub("", text.strip())
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end <= start:
        return None
    candidate = cleaned[start : end + 1]
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def split_thinking_and_content(text: str) -> Tuple[Optional[str], str]:
    """Return reasoning text (if present) and final assistant content.

    Supports both complete <think>...</think> and partial '</think>' only output.
    """
    if not text:
        return None, ""
    think_match = re.search(r"<think>(.*?)</think>", text, re.DOTALL)
    if think_match:
        reasoning = think_match.group(1).strip() or None
        content = re.sub(r"<think>.*?</think>\s*", "", text, flags=re.DOTALL).strip()
        return reasoning, content
    if "</think>" in text:
        left, _, right = text.partition("</think>")
        reasoning = left.strip() or None
        return reasoning, right.strip()
    return None, text.strip()
