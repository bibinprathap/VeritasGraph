"""Post-hoc diagnostic: VeritasGraph HotpotQA prompt size vs. context window.

Rebuilds each question's VeritasGraph generation prompt with the same retrieval
as the ``answer`` stage (no generation), counts tokens (cl100k; within ~0.3% of
the Llama-3 count measured through Ollama) and splits the already-scored
per-query metrics into prompts that fit ``num_ctx`` and prompts that overflow
it. Ollama truncates overflowing prompts (keeping only the tail), which drops
the system prompt and leading context. Naive RAG is split on the same question
subsets as a difficulty control. Exploratory analysis, not a planned metric.

Usage: RAG_OLLAMA_URL=... python -m eval.rag.overflow_analysis
Writes results/rag/analysis/hotpotqa_context_overflow.json
"""

from __future__ import annotations

import json
from typing import Dict, List

import numpy as np
import tiktoken

from . import experiment as X

NUM_CTX = 12288
SYSTEMS = ("veritasgraph", "veritasgraph_dense")
SYSTEM_PROMPT = (
    "You are VeritasGraph, a graph-grounded reasoning assistant. Answer the "
    "question using ONLY the provided knowledge-graph context and sources. "
    "Reason across multiple relationships when needed (multi-hop). Every "
    "factual claim must cite the source id(s) it came from in square brackets, "
    "e.g. [doc_xxx#0]. If the context is insufficient, say so explicitly."
)


def prompt_tokens(system: str) -> Dict[str, int]:
    enc = tiktoken.get_encoding("cl100k_base")
    eng = X._vg_engine("hotpotqa")
    if system == "veritasgraph_dense":
        eng.dense = X.DenseIndex("hotpotqa")
        src: Dict[str, List[str]] = {}
        for eid, e in eng.entities.items():
            for sid in e.get("sources", []):
                src.setdefault(sid, []).append(eid)
        eng.source_entities = src
    r = X.CFG.retrieval_for("veritasgraph")
    depth, nodes = int(r.get("max_depth", 2)), int(r.get("max_nodes", 25))
    out: Dict[str, int] = {}
    for it in X.query_items("hotpotqa"):
        ctx = eng.retrieve(it["query"], depth, nodes)
        names = {e["id"]: e["name"] for e in ctx["nodes"]}
        ents = [f"- {e['name']} ({e['type']}): {e['description']}" for e in ctx["nodes"]]
        rels = [f"{names.get(x['source'], '?')} --[{x.get('predicate') or x['description'] or 'related to'}]--> "
                f"{names.get(x['target'], '?')}" for x in ctx["edges"]]
        srcs = [f"[{s['id']}] {s['title']}: {s['text']}" for s in ctx["sources"]]
        context = ("ENTITIES:\n" + "\n".join(ents) + "\n\nRELATIONSHIPS:\n" + "\n".join(rels)
                   + "\n\nSOURCES:\n" + "\n\n".join(srcs))
        user = f"CONTEXT:\n{context}\n\nQUESTION: {X._qa_query(it['query'])}"
        out[it["id"]] = len(enc.encode(SYSTEM_PROMPT)) + len(enc.encode(user)) + 20
    return out


def _per_query(system: str) -> List[dict]:
    rows: List[dict] = []
    for seed in X.CFG.seeds:
        d = json.loads((X.ROOT / f"results/rag/metrics/hotpotqa__{system}__seed{seed}.json").read_text())
        rows += d["per_query"]
    return rows


def _summ(rows: List[dict]) -> Dict[str, float]:
    return {"n": len(rows),
            "em": float(np.mean([q["em"] for q in rows])),
            "f1": float(np.mean([q["f1"] for q in rows])),
            "cit_f1": float(np.mean([q["cit_f1"] for q in rows])),
            "ctx_recall": float(np.mean([q["ctx_recall"] for q in rows]))}


def main() -> None:
    report = {"num_ctx": NUM_CTX, "tokenizer": "cl100k_base", "commit": X._git_commit(),
              "unit": "question instances pooled over seeds", "splits": {}}
    naive = _per_query("naive")
    for system in SYSTEMS:
        toks = prompt_tokens(system)
        t = np.array(list(toks.values()))
        entry = {"prompt_tokens": {"median": float(np.median(t)), "p90": float(np.percentile(t, 90)),
                                   "overflow_frac": float((t > NUM_CTX).mean()), "n_questions": len(t)}}
        for name, rows in ((system, _per_query(system)), ("naive", naive)):
            entry[name] = {
                "fits": _summ([q for q in rows if toks[q["id"]] <= NUM_CTX]),
                "overflow": _summ([q for q in rows if toks[q["id"]] > NUM_CTX]),
            }
        report["splits"][system] = entry
        print(system, json.dumps(entry, indent=1))
    out = X.ROOT / "results/rag/analysis/hotpotqa_context_overflow.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True))
    print("wrote", out)


if __name__ == "__main__":
    main()
