"""
Offline unit tests for the HydraDB graph store backend.

These tests mock the Bolt driver and do not require a live HydraDB instance.
A live integration test runs only when HYDRADB_URI is set.
"""

import os
import unittest
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

from veritasreason.graph_store.config import GraphStoreConfig
from veritasreason.graph_store.graph_store import GraphStore
from veritasreason.graph_store.hydradb_store import (
    HYDRADB_UNWIND_CHUNK,
    HydraDBStore,
    hydradb_vertex_id,
)
from veritasreason.utils.exceptions import ProcessingError, ValidationError


class MockRecord(dict):
    def keys(self):
        return super().keys()


class MockResult:
    def __init__(self, records: Optional[List[Dict[str, Any]]] = None):
        self._records = [MockRecord(r) for r in (records or [])]

    def __iter__(self):
        return iter(self._records)

    def consume(self):
        summary = MagicMock()
        summary.bookmark = "sgk:1:test"
        return summary


class MockSession:
    def __init__(self, driver: "MockDriver"):
        self.driver = driver

    def run(self, query, parameters=None):
        text = getattr(query, "text", query)
        metadata = getattr(query, "metadata", None)
        params = parameters or {}
        self.driver.queries.append(text)
        self.driver.parameters.append(params)
        self.driver.metadata.append(metadata)
        return self.driver.handle(text, params)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class MockDriver:
    def __init__(self):
        self.queries: List[str] = []
        self.parameters: List[Dict[str, Any]] = []
        self.metadata: List[Any] = []
        self.nodes: Dict[int, Dict[str, Any]] = {}
        self.relationships: List[Dict[str, Any]] = []
        self.closed = False

    def session(self, database=None):
        self.last_database = database
        return MockSession(self)

    def verify_connectivity(self):
        return True

    def close(self):
        self.closed = True

    def handle(self, query: str, params: Dict[str, Any]) -> MockResult:
        q = " ".join(query.split())
        upper = q.upper()

        if "UNWIND $ROWS AS ROW MERGE (N {ID: ROW.ID})" in upper:
            for row in params.get("rows", []):
                self.nodes[row["id"]] = {
                    "id": row["id"],
                    "node_id": row.get("node_id"),
                    "vg_labels": row.get("vg_labels"),
                    "vg_props": row.get("vg_props"),
                }
            return MockResult([])

        if "DETACH DELETE" in upper or (
            "DELETE N" in upper and "MATCH (N {ID:" in upper
        ):
            node_id = params.get("id")
            self.nodes.pop(node_id, None)
            self.relationships = [
                rel
                for rel in self.relationships
                if rel["start_id"] != node_id and rel["end_id"] != node_id
            ]
            return MockResult([])

        if "MERGE (S)-[R:" in upper:
            for row in params.get("rows", []):
                self.relationships.append(
                    {
                        "id": row["rid"],
                        "start_id": row["src"],
                        "end_id": row["dst"],
                        "vg_props": row.get("vg_props"),
                        "query": q,
                    }
                )
            return MockResult([])

        if "DELETE R" in upper:
            rid = params.get("rid")
            self.relationships = [
                rel for rel in self.relationships if rel.get("id") != rid
            ]
            return MockResult([])

        if "SET N.VG_PROPS" in upper:
            node = self.nodes.get(params.get("id"))
            if node is not None:
                node["vg_props"] = params.get("vg_props")
            return MockResult([])

        if "MATCH (N {ID: $ID})" in upper and "RETURN N.ID AS ID" in upper:
            node = self.nodes.get(params.get("id"))
            return MockResult([node] if node else [])

        if "RETURN N.ID AS ID, N.NODE_ID AS NODE_ID" in upper:
            rows = list(self.nodes.values())
            return MockResult(rows)

        if "RETURN R.ID AS ID, A.ID AS START_ID" in upper or (
            "RETURN R.ID AS ID, B.ID AS START_ID" in upper
        ):
            node_id = params.get("id")
            rows = []
            incoming = "<-[" in q
            for rel in self.relationships:
                if node_id is None:
                    rows.append(
                        {
                            "id": rel["id"],
                            "start_id": rel["start_id"],
                            "end_id": rel["end_id"],
                            "vg_props": rel.get("vg_props"),
                        }
                    )
                elif incoming and rel["end_id"] == node_id:
                    rows.append(
                        {
                            "id": rel["id"],
                            "start_id": rel["start_id"],
                            "end_id": rel["end_id"],
                            "vg_props": rel.get("vg_props"),
                        }
                    )
                elif not incoming and rel["start_id"] == node_id:
                    rows.append(
                        {
                            "id": rel["id"],
                            "start_id": rel["start_id"],
                            "end_id": rel["end_id"],
                            "vg_props": rel.get("vg_props"),
                        }
                    )
            return MockResult(rows)

        if "NEIGHBOR.ID AS ID" in upper:
            start_id = params.get("id")
            incoming = "<-[" in q
            rows = []
            seen = set()
            for rel in self.relationships:
                neighbor_id = None
                if incoming and rel["end_id"] == start_id:
                    neighbor_id = rel["start_id"]
                elif not incoming and rel["start_id"] == start_id:
                    neighbor_id = rel["end_id"]
                if neighbor_id is None or neighbor_id in seen:
                    continue
                seen.add(neighbor_id)
                node = self.nodes.get(neighbor_id)
                if node:
                    rows.append(node)
            return MockResult(rows)

        if "ALGO.SPPATHS" in upper:
            return MockResult(
                [
                    {
                        "path": {
                            "nodes": [
                                {"id": params.get("source")},
                                {"id": params.get("target")},
                            ],
                            "relationships": [{"id": 1, "type": "KNOWS"}],
                        },
                        "pathWeight": 1,
                        "pathCost": 1,
                    }
                ]
            )

        if "COUNT(*) AS COUNT" in upper:
            return MockResult([{"count": len(self.nodes)}])

        if "N.VG_LABELS AS VG_LABELS" in upper:
            return MockResult(
                [{"vg_labels": node.get("vg_labels")} for node in self.nodes.values()]
            )

        return MockResult([])


def _connected_store(driver: Optional[MockDriver] = None) -> HydraDBStore:
    store = HydraDBStore(
        uri="bolt://127.0.0.1:7687",
        user="neo4j",
        token="test-token",
        database="default",
        cell_id="cell-0",
    )
    store._driver = driver or MockDriver()
    return store


class TestHydradbVertexId(unittest.TestCase):
    def test_preserves_non_negative_ints(self):
        self.assertEqual(hydradb_vertex_id(0), 0)
        self.assertEqual(hydradb_vertex_id(42), 42)

    def test_string_ids_are_deterministic_60_bit(self):
        first = hydradb_vertex_id("person:alice")
        second = hydradb_vertex_id("person:alice")
        other = hydradb_vertex_id("person:bob")
        self.assertEqual(first, second)
        self.assertNotEqual(first, other)
        self.assertGreaterEqual(first, 0)
        self.assertLess(first, 1 << 60)

    def test_rejects_negative_and_bool(self):
        with self.assertRaises(ValidationError):
            hydradb_vertex_id(-1)
        with self.assertRaises(ValidationError):
            hydradb_vertex_id(True)


class TestHydraDBConfigAndFactory(unittest.TestCase):
    def test_env_resolution_prefers_graph_store_prefix(self):
        env = {
            "GRAPH_STORE_HYDRADB_URI": "bolt://example:7687",
            "HYDRADB_URI": "bolt://fallback:7687",
            "GRAPH_STORE_HYDRADB_USER": "neo4j",
            "GRAPH_STORE_HYDRADB_TOKEN": "prefixed-token",
            "HYDRADB_TOKEN": "fallback-token",
            "GRAPH_STORE_HYDRADB_DATABASE": "default",
            "GRAPH_STORE_HYDRADB_CELL_ID": "cell-9",
        }
        with patch.dict(os.environ, env, clear=False):
            config = GraphStoreConfig()
            hydra = config.get_hydradb_config()
        self.assertEqual(hydra["uri"], "bolt://example:7687")
        self.assertEqual(hydra["token"], "prefixed-token")
        self.assertEqual(hydra["database"], "default")
        self.assertEqual(hydra["cell_id"], "cell-9")

    def test_env_fallbacks(self):
        env = {
            "HYDRADB_URI": "bolt://fallback:7687",
            "HYDRADB_USER": "neo4j",
            "HYDRADB_TOKEN": "fallback-token",
        }
        with patch.dict(os.environ, env, clear=False):
            # Ensure prefixed vars do not leak from the host environment.
            for key in (
                "GRAPH_STORE_HYDRADB_URI",
                "GRAPH_STORE_HYDRADB_USER",
                "GRAPH_STORE_HYDRADB_TOKEN",
                "GRAPH_STORE_HYDRADB_PASSWORD",
            ):
                os.environ.pop(key, None)
            config = GraphStoreConfig()
            hydra = config.get_hydradb_config()
        self.assertEqual(hydra["uri"], "bolt://fallback:7687")
        self.assertEqual(hydra["token"], "fallback-token")

    def test_password_fallback(self):
        env = {"GRAPH_STORE_HYDRADB_PASSWORD": "pw-token"}
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("GRAPH_STORE_HYDRADB_TOKEN", None)
            os.environ.pop("HYDRADB_TOKEN", None)
            config = GraphStoreConfig()
            hydra = config.get_hydradb_config()
        self.assertEqual(hydra["token"], "pw-token")

    def test_graph_store_factory_wires_hydradb(self):
        with patch(
            "veritasreason.graph_store.hydradb_store.HydraDBStore"
        ) as store_cls:
            store_cls.return_value = MagicMock()
            graph = GraphStore(backend="hydradb", uri="bolt://127.0.0.1:7687")
            store_cls.assert_called_once()
            kwargs = store_cls.call_args.kwargs
            self.assertEqual(kwargs.get("uri"), "bolt://127.0.0.1:7687")
            self.assertEqual(graph.backend, "hydradb")


class TestHydraDBStoreCrud(unittest.TestCase):
    def setUp(self):
        self.driver = MockDriver()
        self.store = _connected_store(self.driver)

    def test_connect_uses_token_as_password(self):
        store = HydraDBStore(uri="bolt://127.0.0.1:7687", token="secret")
        mock_driver = MockDriver()
        with patch(
            "veritasreason.graph_store.hydradb_store.NEO4J_AVAILABLE", True
        ), patch(
            "veritasreason.graph_store.hydradb_store.GraphDatabase"
        ) as gdb:
            gdb.driver.return_value = mock_driver
            self.assertTrue(store.connect())
            gdb.driver.assert_called_once()
            args, kwargs = gdb.driver.call_args
            self.assertEqual(args[0], "bolt://127.0.0.1:7687")
            self.assertEqual(kwargs["auth"], ("neo4j", "secret"))
        store.close()
        self.assertTrue(mock_driver.closed)

    def test_context_manager_closes(self):
        store = HydraDBStore(token="secret")
        mock_driver = MockDriver()
        with patch(
            "veritasreason.graph_store.hydradb_store.NEO4J_AVAILABLE", True
        ), patch(
            "veritasreason.graph_store.hydradb_store.GraphDatabase"
        ) as gdb:
            gdb.driver.return_value = mock_driver
            with store as opened:
                self.assertIs(opened, store)
            self.assertTrue(mock_driver.closed)

    def test_create_get_update_delete_node(self):
        created = self.store.create_node(
            ["Person"], {"id": "alice", "name": "Alice"}
        )
        self.assertEqual(created["id"], hydradb_vertex_id("alice"))
        self.assertEqual(created["properties"]["name"], "Alice")

        fetched = self.store.get_node("alice")
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["properties"]["name"], "Alice")

        updated = self.store.update_node("alice", {"name": "Alicia"})
        self.assertEqual(updated["properties"]["name"], "Alicia")

        self.assertTrue(self.store.delete_node("alice", detach=True))
        self.assertIsNone(self.store.get_node("alice"))
        self.assertTrue(
            any("DETACH DELETE" in q.upper() for q in self.driver.queries)
        )

    def test_create_nodes_chunks_unwind_batches(self):
        nodes = [
            {"labels": ["Person"], "properties": {"id": f"n{i}", "name": f"N{i}"}}
            for i in range(HYDRADB_UNWIND_CHUNK + 1)
        ]
        created = self.store.create_nodes(nodes)
        self.assertEqual(len(created), HYDRADB_UNWIND_CHUNK + 1)
        unwind_calls = [
            params
            for query, params in zip(self.driver.queries, self.driver.parameters)
            if "UNWIND $rows AS row MERGE (n {id: row.id})" in query
        ]
        self.assertEqual(len(unwind_calls), 2)
        self.assertEqual(len(unwind_calls[0]["rows"]), HYDRADB_UNWIND_CHUNK)
        self.assertEqual(len(unwind_calls[1]["rows"]), 1)
        for call in unwind_calls:
            self.assertLessEqual(len(call["rows"]), 1000)
            query = next(
                q
                for q in self.driver.queries
                if "UNWIND $rows AS row MERGE (n {id: row.id})" in q
            )
            self.assertIn("SET n:Person", query)
            self.assertNotIn("ON CREATE SET", query.upper())

    def test_directed_relationships_and_both_merge(self):
        self.store.create_node(["Person"], {"id": "alice", "name": "Alice"})
        self.store.create_node(["Person"], {"id": "bob", "name": "Bob"})
        rel = self.store.create_relationship(
            "alice", "bob", "KNOWS", {"since": 2020}
        )
        self.assertEqual(rel["type"], "KNOWS")

        outgoing = self.store.get_relationships(
            node_id="alice", rel_type="KNOWS", direction="out"
        )
        incoming = self.store.get_relationships(
            node_id="bob", rel_type="KNOWS", direction="in"
        )
        both = self.store.get_relationships(
            node_id="alice", rel_type="KNOWS", direction="both"
        )
        self.assertEqual(len(outgoing), 1)
        self.assertEqual(len(incoming), 1)
        self.assertEqual(len(both), 1)

        rel_queries = [
            q for q in self.driver.queries if "KNOWS" in q and "MATCH" in q.upper()
        ]
        self.assertTrue(rel_queries)
        for query in rel_queries:
            compact = query.replace(" ", "")
            self.assertTrue("->" in compact or "<-" in compact, query)
            self.assertNotRegex(compact, r"(?<!<)-\[:?KNOWS[^\]]*\]-(?!>)")

        self.assertTrue(
            self.store.delete_relationship(
                rel["id"],
                rel_type="KNOWS",
                start_node_id="alice",
                end_node_id="bob",
            )
        )

    def test_execute_query_autocommit_and_metadata(self):
        result = self.store.execute_query(
            "MATCH (n {id: $id}) RETURN n.id AS id",
            {"id": 1},
            consistency="causal",
            bookmark="sgk:1:prev",
            cell_id="cell-0",
        )
        self.assertTrue(result["success"])
        self.assertEqual(result["metadata"]["cell_id"], "cell-0")
        last_meta = self.driver.metadata[-1]
        self.assertEqual(last_meta["consistency"], "causal")
        self.assertEqual(last_meta["bookmark"], "sgk:1:prev")
        self.assertEqual(last_meta["cell_id"], "cell-0")
        joined = "\n".join(self.driver.queries).upper()
        self.assertNotIn("APOC", joined)
        self.assertNotIn("CREATE INDEX", joined)
        self.assertNotIn("ON CREATE SET", joined)
        self.assertNotIn("BEGIN", joined)

    def test_neighbors_shortest_path_stats_and_index_noop(self):
        self.store.create_node(["Person"], {"id": "alice"})
        self.store.create_node(["Person"], {"id": "bob"})
        self.store.create_relationship("alice", "bob", "KNOWS")

        neighbors = self.store.get_neighbors(
            "alice", rel_type="KNOWS", direction="out", depth=1
        )
        self.assertEqual(len(neighbors), 1)
        neighbor_queries = [
            q for q in self.driver.queries if "neighbor.id AS id" in q
        ]
        self.assertTrue(neighbor_queries)
        for query in neighbor_queries:
            self.assertIn("{id: $id}", query)
            self.assertTrue("->" in query or "<-" in query)
            self.assertNotIn("*]", query)
            self.assertNotIn("*1..]", query)

        path = self.store.shortest_path(
            "alice", "bob", rel_type="KNOWS", max_depth=3
        )
        self.assertIsNotNone(path)
        self.assertEqual(path["length"], 1)
        self.assertTrue(
            any("algo.SPpaths" in q for q in self.driver.queries)
        )

        stats = self.store.get_stats()
        self.assertEqual(stats["node_count"], 2)
        self.assertIn("Person", stats["label_counts"])

        with patch.object(self.store.logger, "info") as log_info:
            self.assertTrue(self.store.create_index("Person", "name"))
            log_info.assert_called()
        self.assertFalse(
            any("CREATE INDEX" in q.upper() for q in self.driver.queries)
        )

    def test_missing_rel_type_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.store.get_relationships(node_id=1, rel_type=None)

    def test_connect_requires_driver(self):
        store = HydraDBStore()
        with patch(
            "veritasreason.graph_store.hydradb_store.NEO4J_AVAILABLE", False
        ):
            with self.assertRaises(ProcessingError):
                store.connect()


@unittest.skipUnless(os.getenv("HYDRADB_URI"), "HYDRADB_URI is not set")
class TestHydraDBLiveIntegration(unittest.TestCase):
    def test_live_round_trip(self):
        store = HydraDBStore(
            uri=os.environ["HYDRADB_URI"],
            user=os.getenv("HYDRADB_USER", "neo4j"),
            token=os.getenv("HYDRADB_TOKEN")
            or os.getenv("GRAPH_STORE_HYDRADB_TOKEN")
            or "",
        )
        store.connect()
        try:
            node = store.create_node(
                ["HydraSmoke"], {"id": "hydradb-smoke", "ok": True}
            )
            fetched = store.get_node(node["id"])
            self.assertIsNotNone(fetched)
            store.delete_node(node["id"], detach=True)
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
