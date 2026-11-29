"""OpenAI-compatible chat client (Ollama /v1, vLLM, llama.cpp server, TGI)."""

from __future__ import annotations

import logging
import random
import time
from typing import Any, Dict, List, Optional

import httpx

from veritasgraph.llm.config import Endpoint
from veritasgraph.llm.netpolicy import assert_local_endpoint
from veritasgraph.vendor.smallmodel_runtime.messages import split_thinking_and_content
from veritasgraph.vendor.smallmodel_runtime.parsing import (
    extract_tool_calls_from_text,
    normalize_tool_calls,
)

log = logging.getLogger("veritasgraph.llm")

RETRIES = 3
Message = Dict[str, str]


class LLMError(RuntimeError):
    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


class _Http:
    """Shared retrying POST for every role."""

    def __init__(self, ep: Endpoint, transport: Optional[httpx.BaseTransport] = None) -> None:
        assert_local_endpoint(ep.base_url)
        self.ep = ep
        headers = {"Authorization": f"Bearer {ep.api_key}"} if ep.api_key else {}
        self._http = httpx.Client(
            base_url=ep.base_url, headers=headers, timeout=ep.timeout_s, transport=transport
        )

    def post(self, path: str, body: Dict[str, Any]) -> httpx.Response:
        last: Exception | None = None
        for attempt in range(RETRIES):
            try:
                resp = self._http.post(path, json=body)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last = exc
            else:
                if resp.status_code != 429 and resp.status_code < 500:
                    return resp
                last = LLMError(f"{path} returned {resp.status_code}", resp.status_code)
            time.sleep(min(2**attempt, 8) + random.random() / 2)
        raise LLMError(f"{self.ep.role} endpoint failed after {RETRIES} attempts: {last}") from last

    def close(self) -> None:
        self._http.close()


class ChatClient(_Http):
    @staticmethod
    def _normalize_message_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
        choice = (payload.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        raw_content = (message.get("content") or "") if isinstance(message, dict) else ""

        reasoning_content, cleaned = split_thinking_and_content(raw_content)
        cleaned, embedded_tool_calls = extract_tool_calls_from_text(cleaned)

        direct_calls = []
        if isinstance(message, dict):
            direct_calls = normalize_tool_calls(message.get("tool_calls") or [])
        tool_calls = direct_calls or embedded_tool_calls

        direct_reasoning = ""
        if isinstance(message, dict):
            direct_reasoning = str(message.get("reasoning_content") or "").strip()

        return {
            "content": cleaned,
            "reasoning_content": direct_reasoning or reasoning_content,
            "tool_calls": tool_calls,
            "raw_content": raw_content,
        }

    def complete_message(
        self,
        messages: List[Message],
        *,
        temperature: float = 0.0,
        max_tokens: Optional[int] = None,
        response_format: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "model": self.ep.model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
            **self.ep.extra_body,
        }
        if max_tokens:
            body["max_tokens"] = max_tokens
        if response_format:
            body["response_format"] = response_format
        resp = self.post("/chat/completions", body)
        if resp.status_code >= 400:
            raise LLMError(f"chat completion rejected ({resp.status_code})", resp.status_code)
        return self._normalize_message_payload(resp.json())

    def complete(
        self,
        messages: List[Message],
        *,
        temperature: float = 0.0,
        max_tokens: Optional[int] = None,
        response_format: Optional[Dict[str, Any]] = None,
    ) -> str:
        parsed = self.complete_message(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
        )
        return parsed["raw_content"]
