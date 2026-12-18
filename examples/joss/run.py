"""Offline smoke test: only the model's replies are fixtures."""

import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

CASE = json.loads(Path(__file__).with_name("corpus.json").read_text(encoding="utf-8"))


def fixture_chat(messages):
    prompt = messages[-1]["content"]
    for row in CASE["sources"]:
        if prompt == row["text"]:
            return json.dumps({
                "entities": [{"name": row[key]} for key in ("source", "target")],
                "relationships": [{"source": row["source"], "target": row["target"],
                                   "description": row["relation"]}],
            })
    if prompt.endswith("QUESTION: " + CASE["supported"]):
        return CASE["reply"]
    raise AssertionError("Unexpected model request; unmatched questions must abstain")


def run():
    from veritasgraph.research import ResearchGraph

    graph = ResearchGraph(chat=fixture_chat)
    sources = {row["id"]: row for row in CASE["sources"]}
    for row in sources.values():
        graph.index(row["id"], row["title"], row["text"])

    result = graph.query(CASE["supported"])
    expected = sorted(CASE["expected_ids"])
    assert result["grounded"] and not result["abstained"] and not result["unknown_citations"]
    assert sorted(result["retrieved_source_ids"]) == expected
    assert sorted(c["id"] for c in result["citations"]) == expected
    assert len(result["reasoning_path"]) == 2
    for citation in result["citations"]:
        sid = citation["id"]
        record = graph.source(sid)
        for key in ("id", "title", "text"):
            assert citation[key] == record[key] == sources[sid][key]
    print("Fixture answer:", result["answer"])
    print("Resolved:", ", ".join(expected))

    missing = graph.query(CASE["unsupported"])
    assert missing["abstained"] and missing["abstain_reason"] == "no_matching_entities"
    assert not missing["citations"] and not missing["retrieved_source_ids"]
    print("Engine abstention:", missing["abstain_reason"])


def reject_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo"}:
        raise AssertionError(f"Unexpected network access: {event}")


if __name__ == "__main__":
    sys.addaudithook(reject_network)
    # Isolate the Studio singleton initialized when the engine module loads.
    with TemporaryDirectory() as directory:
        os.environ["STUDIO_DATA_DIR"] = directory
        os.environ["VERITASGRAPH_DB"] = str(Path(directory) / "studio.db")
        run()