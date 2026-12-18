"""In-memory research API backed by the same graph engine as Studio and MCP."""

from collections.abc import Callable
from copy import deepcopy
from typing import Any

from studio_api.graphrag_engine import GraphRAGEngine, _SOURCE_ID_RE
from veritasgraph import pii

Chat = Callable[[list[dict[str, str]]], str]


class _MemoryEngine(GraphRAGEngine):
    def __init__(self, chat: Chat | None) -> None:
        self.chat = chat
        super().__init__()

    def _load(self) -> None:
        # The engine's subclass hook skips the shared SQLite store.
        pass

    def _chat(self, model: str, messages: list[dict[str, str]]) -> str:
        if self.chat is not None:
            return self.chat(messages)
        return super()._chat(model, messages)


class ResearchGraph:
    """Choose a chat callback (no built-in network calls) or a live Ollama model."""

    def __init__(self, *, chat: Chat | None = None, model: str | None = None) -> None:
        if (chat is None) == (model is None) or (model is not None and not model.strip()):
            raise ValueError("Provide exactly one of chat or a nonempty model")
        self._engine = _MemoryEngine(chat)
        self._model = model or "callback"

    def index(self, source_id: str, title: str, text: str) -> None:
        """Index one already chunked passage under a unique ID such as doc_a#0."""
        if not _SOURCE_ID_RE.fullmatch(source_id) or not text.strip():
            raise ValueError("Expected a source ID like doc_a#0 and nonempty text")
        chunk, flags = pii.prepare_chunk(text)
        parsed = self._engine.extract_chunk(chunk, self._model)
        with self._engine._write():
            if source_id in self._engine.sources:
                raise ValueError(f"Duplicate source ID: {source_id}")
            self._engine.merge_chunk(
                source_id, source_id.split('#')[0], title, chunk, parsed, pii_flags=flags
            )

    def retrieve(self, question: str, *, max_depth: int = 2, max_nodes: int = 25) -> dict[str, Any]:
        """Inspect the graph context without invoking the answer generator."""
        return deepcopy(self._engine.retrieve(question, max_depth, max_nodes))

    def query(self, question: str, *, max_depth: int = 2, max_nodes: int = 25) -> dict[str, Any]:
        """Return the engine answer, citations, retrieval trace and abstention status."""
        return self._engine.query(question, self._model, max_depth, max_nodes)

    def source(self, source_id: str) -> dict[str, Any]:
        """Resolve a citation to a detached source record; unknown IDs raise KeyError."""
        with self._engine._read():
            return deepcopy(self._engine.sources[source_id])