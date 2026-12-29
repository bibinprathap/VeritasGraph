"""Compare source-title Recall@10 on an existing HotpotQA snapshot without generating answers."""

import argparse
import hashlib
import json
import math
import statistics
import time
from collections import defaultdict
from pathlib import Path

from studio_api.graphrag_engine import GraphRAGEngine
from veritasgraph import hybrid
from veritasgraph.text import norm


class Snapshot(GraphRAGEngine):
    def _load(self):
        pass


def benchmark(root, seed):
    snapshot = (root / "veritasgraph/hotpotqa/graph.json").read_bytes()
    graph = json.loads(snapshot)
    engine = Snapshot()
    engine.sources = graph["sources"]
    engine.entities = graph["entities"]
    engine.relationships = graph["relationships"]
    engine._name_index = {
        norm(row["name"]): eid for eid, row in engine.entities.items()
    }
    questions = json.loads((root / "hotpotqa_questions.json").read_text())[seed]
    info = hybrid.rebuild(engine)
    records = defaultdict(list)
    for question in questions:
        gold = set(question["gold_titles"])
        for strategy in ("baseline", "lexical_vector", "hybrid"):
            start = time.perf_counter()
            result = hybrid.retrieve(engine, question["question"], 2, 25, strategy)
            elapsed = (time.perf_counter() - start) * 1000
            found = {s["title"] for s in result["sources"][:10]}
            row = (
                len(gold & found) / len(gold),
                elapsed,
                "fallback" in result["retrieval"],
                not result["seeds"],
            )
            for category in ("all", question["type"]):
                records[strategy + "/" + category].append(row)
    metrics = {}
    for name, rows in records.items():
        recall, ms, fallback, empty = zip(*rows)
        metrics[name] = dict(
            count=len(rows),
            recall_at_10=statistics.mean(recall),
            p95_ms=sorted(ms)[math.ceil(0.95 * len(ms)) - 1],
            fallbacks=sum(fallback),
            no_seeds=sum(empty),
        )
    return dict(
        index=info,
        graph_sha256=hashlib.sha256(snapshot).hexdigest(),
        seed=seed,
        metrics=metrics,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--seed", default="13")
    args = parser.parse_args()
    print(json.dumps(benchmark(args.root, args.seed), indent=2))
