"""Replay three citation outcomes with fixed model replies and real retrieval."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .run import CASE, fixture_chat, reject_network


def replay():
    from veritasgraph.research import ResearchGraph

    def chat(messages):
        reply = fixture_chat(messages)
        if scenario == "unknown" and reply == CASE["reply"]:
            return reply.replace("doc_cedar#0", "doc_missing#0")
        return reply

    scenario = "supported"
    graph = ResearchGraph(chat=chat)
    for row in CASE["sources"]:
        graph.index(row["id"], row["title"], row["text"])

    traces = {}
    for scenario in ("supported", "unknown", "unsupported"):
        question = CASE["unsupported" if scenario == "unsupported" else "supported"]
        result = graph.query(question)
        traces[scenario] = {
            "question": question,
            "answer": result["answer"],
            "grounded": result["grounded"],
            "abstained": result["abstained"],
            "reason": result.get("abstain_reason"),
            "unknown": result["unknown_citations"],
            "retrieved": sorted(result["retrieved_source_ids"]),
            "cited": sorted(c["id"] for c in result["citations"]),
        }
    assert traces["supported"]["grounded"]
    assert traces["unknown"]["unknown"] == ["doc_missing#0"]
    assert not traces["unknown"]["grounded"]
    assert traces["unsupported"]["reason"] == "no_matching_entities"
    return {"sources": CASE["sources"], "traces": traces}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check the browser replay for drift")
    args = parser.parse_args()
    sys.addaudithook(reject_network)
    with TemporaryDirectory() as directory:
        os.environ["STUDIO_DATA_DIR"] = directory
        os.environ["VERITASGRAPH_DB"] = str(Path(directory) / "studio.db")
        data = replay()
    if args.check:
        path = Path(__file__).resolve().parents[2] / "docs/trace/data.json"
        if json.loads(path.read_text(encoding="utf-8")) != data:
            sys.exit("Replay changed. Review python -m examples.joss.trace > docs/trace/data.json")
    else:
        print(json.dumps(data, indent=2))
