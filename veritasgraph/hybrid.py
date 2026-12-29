"""Revision-bound local Ollama embeddings, lexical search and personalized PageRank."""

import math
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass

import httpx


def tokens(text):
    return Counter(re.findall(r"\w+", text.casefold()))


def embed(texts, model, timeout):
    host = os.getenv("VG_EMBED_HOST", "http://127.0.0.1:11434").rstrip("/")
    url = host + "/api/embed"
    socket = os.getenv("VG_OLLAMA_SOCKET")
    transport = httpx.HTTPTransport(uds=socket) if socket else None
    with httpx.Client(trust_env=False, timeout=timeout, transport=transport) as client:
        reply = client.post(url, json={"model": model, "input": texts})
        vectors = reply.raise_for_status().json()["embeddings"]
    if len(vectors) != len(texts):
        raise ValueError("Incomplete embeddings")
    return [unit(v) for v in vectors]


def unit(v):
    norm = math.hypot(*v)
    if not norm or not math.isfinite(norm):
        raise ValueError("Invalid vector")
    return tuple(x / norm for x in v)


@dataclass(frozen=True)
class Index:
    revision: int
    model: str
    postings: dict
    ids: list
    vectors: object
    links: dict


def rebuild(engine, cancel=lambda: False):
    model = os.getenv("VG_EMBED_MODEL", "nomic-embed-text")
    with engine._read():
        revision = engine._version
        documents = {k: s["text"] for k, s in sorted(engine.sources.items())}
        links = defaultdict(set)
        for eid, e in engine.entities.items():
            for sid in e.get("sources", []):
                links[sid].add(eid)
    import numpy as np

    postings = defaultdict(dict)
    for sid, text in documents.items():
        for word, count in tokens(text).items():
            postings[word][sid] = count
    vectors = []
    ids = list(documents)
    for i in range(0, len(ids), 32):
        if cancel():
            raise InterruptedError()
        batch = ids[i : i + 32]
        vectors.extend(embed([documents[k] for k in batch], model, 30))
    index = Index(
        revision, model, postings, ids, np.asarray(vectors, dtype=np.float32), links
    )
    with engine._read():
        if cancel():
            raise InterruptedError()
        if engine._version != revision:
            raise ValueError("Graph changed during indexing")
        engine._hybrid = index
    return {"revision": revision, "model": model, "sources": len(ids)}


def ranking(scores):
    return sorted(
        (k for k, v in scores.items() if v > 0), key=lambda k: (-scores[k], k)
    )[:100]


def pagerank(nodes, edges, seeds, deadline):
    adjacent = {n: set() for n in nodes}
    for edge in edges:
        a, b = edge["source"], edge["target"]
        if a in adjacent and b in adjacent:
            adjacent[a].add(b)
            adjacent[b].add(a)
    start = set(seeds) & set(nodes)
    if not start:
        return {}
    prior = {n: float(n in start) / len(start) for n in nodes}
    scores = prior
    for _ in range(24):
        if time.monotonic() > deadline:
            raise TimeoutError()
        lost = sum(scores[n] for n in nodes if not adjacent[n])
        new = {n: (0.15 + 0.85 * lost) * prior[n] for n in nodes}
        for n, neighbors in adjacent.items():
            for other in neighbors:
                new[other] += 0.85 * scores[n] / len(neighbors)
        scores = new
    return scores


def retrieve(engine, question, depth, limit, strategy):
    meta = {"requested": strategy, "strategy": "baseline", "ranks": {}}

    def baseline(reason=None):
        if reason:
            meta["fallback"] = reason
        with engine._read():
            result = engine.retrieve(question, depth, limit)
            meta["revision"] = engine._version
            return dict(result, retrieval=meta)

    if strategy == "baseline":
        return baseline()
    with engine._read():
        index = getattr(engine, "_hybrid", None)
        revision = engine._version
        if not index:
            return baseline("missing_index")
        if index.revision != revision or index.model != os.getenv(
            "VG_EMBED_MODEL", "nomic-embed-text"
        ):
            return baseline("stale_index")
        original = engine._seed_entities(question)
        if not original or not index.ids:
            return baseline("no_candidates")
    meta.update(model=index.model, index_revision=index.revision, revision=revision)
    deadline = time.monotonic() + 3
    try:
        import numpy as np

        query = np.asarray(embed([question], index.model, 2)[0], dtype=np.float32)
        lexical = Counter()
        for word, count in tokens(question).items():
            for sid, freq in index.postings.get(word, {}).items():
                lexical[sid] += min(freq, count)
        scores = np.einsum("ij,j->i", index.vectors, query)
        similarity = dict(zip(index.ids, scores.tolist()))
        lists = {"lexical": ranking(lexical), "vector": ranking(similarity)}
        with engine._read():
            if revision != engine._version:
                return baseline("concurrent_change")
            seeds = list(original[:limit])
            for ranked in lists.values():
                for sid in ranked[:5]:
                    for eid in sorted(index.links.get(sid, ())):
                        if len(seeds) < limit and eid not in seeds:
                            seeds.append(eid)
            nodes, edges = engine._expand(
                seeds if strategy == "hybrid" else original, depth, limit
            )
            if strategy == "hybrid":
                ranks = pagerank(
                    nodes, [engine.relationships[k] for k in edges], seeds, deadline
                )
                projected = Counter()
                for eid, rank in ranks.items():
                    for sid in engine.entities[eid].get("sources", []):
                        if sid in engine.sources:
                            projected[sid] += rank
                lists["graph"] = ranking(projected)
            fused = Counter()
            for method, ids in lists.items():
                for rank, sid in enumerate(ids, 1):
                    fused[sid] += 1 / (60 + rank)
                    meta["ranks"].setdefault(sid, {})[method] = rank
            if time.monotonic() > deadline:
                raise TimeoutError()
            chosen = ranking(fused)[: min(10, limit)]
            if not chosen:
                return baseline("empty_ranking")
            meta["strategy"] = strategy
            return dict(
                seeds=original,
                sources=[engine.sources[s] for s in chosen],
                nodes=[engine.entities[n] for n in nodes],
                edges=[engine.relationships[e] for e in edges],
                retrieval=meta,
            )
    except (TimeoutError, httpx.TimeoutException):
        return baseline("timeout")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return baseline("embedding_unavailable")
