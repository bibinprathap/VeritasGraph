import json

from veritasgraph.vendor.smallmodel_runtime import (
    StreamState,
    apply_delta,
    extract_json_object,
    extract_tool_calls_from_text,
    normalize_tool_calls,
    split_thinking_and_content,
)


def test_extract_json_object_with_fence():
    text = """```json
    {"alpha": 1, "beta": "x"}
    ```"""
    assert extract_json_object(text) == {"alpha": 1, "beta": "x"}


def test_split_thinking_and_content_closed_tag():
    reasoning, content = split_thinking_and_content("<think>reasoning here</think>final answer")
    assert reasoning == "reasoning here"
    assert content == "final answer"


def test_split_thinking_and_content_partial_close_only():
    reasoning, content = split_thinking_and_content("intermediate chain</think>final")
    assert reasoning == "intermediate chain"
    assert content == "final"


def test_extract_tool_calls_from_text_multiple_calls():
    text = (
        "before "
        "<tool_call>{\"name\":\"search_patient\",\"arguments\":{\"id\":\"p1\"}}</tool_call>"
        " middle "
        "<tool_call>{\"name\":\"get_labs\",\"arguments\":{\"patient\":\"p1\"}}</tool_call>"
        " after"
    )
    cleaned, calls = extract_tool_calls_from_text(text)
    assert "tool_call" not in cleaned
    assert len(calls) == 2
    assert calls[0]["function"]["name"] == "search_patient"
    assert json.loads(calls[1]["function"]["arguments"]) == {"patient": "p1"}


def test_extract_tool_calls_from_text_ignores_invalid_json():
    cleaned, calls = extract_tool_calls_from_text("<tool_call>{bad json}</tool_call>plain")
    assert cleaned == "plain"
    assert calls == []


def test_normalize_tool_calls_from_dict_shape():
    raw = [{"id": "abc", "function": {"name": "resolve_guideline", "arguments": "{\"topic\":\"sepsis\"}"}}]
    out = normalize_tool_calls(raw)
    assert out[0]["id"] == "abc"
    assert out[0]["function"]["name"] == "resolve_guideline"
    assert json.loads(out[0]["function"]["arguments"]) == {"topic": "sepsis"}


def test_apply_delta_accumulates_content_reasoning_and_tool_calls():
    state = StreamState()

    apply_delta(state, {"reasoning_content": "Assessing evidence..."})
    apply_delta(state, {"content": "Plan: order repeat labs."})
    apply_delta(
        state,
        {
            "tool_calls": [
                {
                    "index": 0,
                    "id": "call_",
                    "function": {"name": "check", "arguments": "{\"a\":"},
                }
            ]
        },
    )
    apply_delta(
        state,
        {
            "tool_calls": [
                {
                    "index": 0,
                    "id": "123",
                    "function": {"name": "_orders", "arguments": "1}"},
                }
            ]
        },
    )

    assert state.reasoning_content == "Assessing evidence..."
    assert state.content == "Plan: order repeat labs."
    assert len(state.tool_calls) == 1
    assert state.tool_calls[0]["id"] == "call_123"
    assert state.tool_calls[0]["function"]["name"] == "check_orders"
    assert state.tool_calls[0]["function"]["arguments"] == '{"a":1}'
