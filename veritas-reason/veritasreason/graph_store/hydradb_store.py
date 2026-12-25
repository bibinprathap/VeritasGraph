"""
HydraDB Store Module

This module provides HydraDB integration for property graph storage and
OpenCypher querying in the VeritasReason framework. HydraDB is an
object-store-native graph database that speaks the Bolt protocol, so this
backend reuses the optional Neo4j Python driver.

HydraDB implements a documented OpenCypher subset. It is not a drop-in Neo4j
replacement: vertices are keyed by non-negative integer ``id``, relationship
patterns must be directed and single-typed, writes auto-commit, and Neo4j
schema DDL / APOC procedures are not available.

Key Features:
    - Bolt connectivity via the optional ``neo4j`` driver
    - Deterministic 60-bit vertex ids for string keys
    - Node and relationship CRUD using HydraDB-supported Cypher
    - Chunked UNWIND upserts (at most 1000 rows per request)
    - Directed neighbor and path queries
    - Optional consistency / bookmark / cell_id Bolt metadata

Main Classes:
    - HydraDBStore: HydraDB store for graph operations

Example Usage:
    >>> from veritasreason.graph_store import HydraDBStore
    >>> store = HydraDBStore(
    ...     uri="bolt://127.0.0.1:7687",
    ...     user="neo4j",
    ...     token="local-development-token-32-bytes",
    ... )
    >>> store.connect()
    >>> node = store.create_node(labels=["Person"], properties={"name": "Alice"})
    >>> store.close()

Author: VeritasReason Contributors
License: MIT
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence, Union

from ..utils.exceptions import ProcessingError, ValidationError
from ..utils.logging import get_logger
from ..utils.progress_tracker import get_progress_tracker

# Optional Neo4j import — HydraDB speaks Bolt, so the same driver is reused.
try:
    from neo4j import GraphDatabase, Query
    from neo4j.exceptions import (
        AuthError,
        Neo4jError,
        ServiceUnavailable,
        TransactionError,
    )

    NEO4J_AVAILABLE = True
except (ImportError, OSError):
    NEO4J_AVAILABLE = False
    GraphDatabase = None
    Query = None
    Neo4jError = Exception
    AuthError = Exception
    ServiceUnavailable = Exception
    TransactionError = Exception


HYDRADB_UNWIND_CHUNK = 1000
HYDRADB_VERTEX_ID_BITS = 60
HYDRADB_VERTEX_ID_MASK = (1 << HYDRADB_VERTEX_ID_BITS) - 1
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_INTERNAL_PROPS = ("vg_props", "vg_labels", "node_id")


def hydradb_vertex_id(value: Union[int, str]) -> int:
    """
    Map a VeritasGraph node key to a HydraDB vertex id.

    Non-negative integers are preserved. Strings (and other values coerced
    through ``str``) are hashed with SHA-256 and reduced to a deterministic
    non-negative 60-bit integer. The original key is stored on the node as
    ``node_id``.

    Args:
        value: Integer or string node key.

    Returns:
        Non-negative integer vertex id.

    Raises:
        ValidationError: If ``value`` is a negative integer or a boolean.
    """
    if isinstance(value, bool):
        raise ValidationError("HydraDB vertex ids cannot be booleans")
    if isinstance(value, int):
        if value < 0:
            raise ValidationError(
                f"HydraDB vertex ids must be non-negative integers, got {value}"
            )
        return value
    if value is None:
        raise ValidationError("HydraDB vertex id source cannot be None")

    digest = hashlib.sha256(str(value).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") & HYDRADB_VERTEX_ID_MASK


def _sanitize_ident(name: str, kind: str) -> str:
    if not isinstance(name, str) or not _IDENT_RE.match(name):
        raise ValidationError(
            f"Invalid {kind} '{name}': must start with a letter or underscore "
            "and contain only alphanumeric characters and underscores."
        )
    return name


def _primary_label(labels: Optional[Sequence[str]]) -> str:
    if not labels:
        return "Node"
    return _sanitize_ident(labels[0], "label")


def _scalar_property(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return json.dumps(value, default=str, sort_keys=True)


def _chunked(items: Sequence[Any], size: int) -> Iterable[Sequence[Any]]:
    for index in range(0, len(items), size):
        yield items[index : index + size]


class HydraDBStore:
    """
    HydraDB store for property graph storage over Bolt.

    Uses auto-commit ``session.run`` statements. Explicit multi-statement
    transactions, APOC, and Neo4j schema DDL are not used.
    """

    def __init__(
        self,
        uri: Optional[str] = None,
        user: Optional[str] = None,
        password: Optional[str] = None,
        token: Optional[str] = None,
        database: Optional[str] = None,
        cell_id: Optional[str] = None,
        **config,
    ):
        """
        Initialize HydraDB store.

        Args:
            uri: Bolt URI (``bolt://127.0.0.1:7687`` locally)
            user: Username; HydraDB accepts any username, ``neo4j`` by convention
            password: Alias for the bearer token
            token: Bearer token sent in the password field
            database: Graph database name (HydraDB default is ``default``)
            cell_id: Optional cell partition id
            **config: Additional configuration options
        """
        self.logger = get_logger("hydradb_store")
        self.config = config
        self.progress_tracker = get_progress_tracker()
        if not self.progress_tracker.enabled:
            self.progress_tracker.enabled = True

        self.uri = uri or config.get("uri", "bolt://127.0.0.1:7687")
        self.user = user or config.get("user", "neo4j")
        self.token = (
            token
            or password
            or config.get("token")
            or config.get("password")
            or ""
        )
        self.database = database or config.get("database", "default")
        self.cell_id = cell_id or config.get("cell_id", "cell-0")
        self._driver = None
        self._last_bookmark: Optional[str] = None

        if not NEO4J_AVAILABLE:
            self.logger.warning(
                "Neo4j driver not available. HydraDB uses Bolt; "
                "install with: pip install neo4j"
            )

    def connect(
        self,
        uri: Optional[str] = None,
        user: Optional[str] = None,
        password: Optional[str] = None,
        token: Optional[str] = None,
        **options,
    ) -> bool:
        """
        Connect to a HydraDB Bolt endpoint.

        Args:
            uri: Bolt URI
            user: Username
            password: Bearer token alias
            token: Bearer token
            **options: Extra driver options

        Returns:
            True if connected successfully
        """
        if not NEO4J_AVAILABLE:
            raise ProcessingError(
                "HydraDB requires the neo4j driver. Install it with: pip install neo4j"
            )

        uri = uri or self.uri
        user = user or self.user
        auth_token = token or password or self.token

        try:
            driver = GraphDatabase.driver(uri, auth=(user, auth_token), **options)
            driver.verify_connectivity()
            self._driver = driver
            self.uri = uri
            self.user = user
            self.token = auth_token
            self.logger.info(f"Connected to HydraDB at {uri}")
            return True
        except AuthError as e:
            raise ProcessingError(f"HydraDB authentication failed: {str(e)}")
        except ServiceUnavailable as e:
            raise ProcessingError(f"HydraDB service unavailable: {str(e)}")
        except Exception as e:
            raise ProcessingError(f"Failed to connect to HydraDB: {str(e)}")

    def close(self) -> None:
        """Close the Bolt driver."""
        if self._driver is not None:
            self._driver.close()
            self._driver = None
        self.logger.info("Disconnected from HydraDB")

    def __enter__(self) -> "HydraDBStore":
        """Context manager entry."""
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        """Context manager exit."""
        self.close()

    def _ensure_driver(self) -> Any:
        if self._driver is None:
            self.connect()
        return self._driver

    def _run_metadata(self, **options) -> Dict[str, Any]:
        metadata: Dict[str, Any] = {}
        consistency = options.get("consistency")
        bookmark = options.get("bookmark", self._last_bookmark)
        cell_id = options.get("cell_id", self.cell_id)
        if consistency:
            metadata["consistency"] = consistency
        if bookmark:
            metadata["bookmark"] = bookmark
        if cell_id:
            metadata["cell_id"] = cell_id
        return metadata

    def _run(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
        **options,
    ) -> List[Dict[str, Any]]:
        driver = self._ensure_driver()
        metadata = self._run_metadata(**options)
        statement: Any = query
        if metadata and Query is not None:
            statement = Query(query, metadata=metadata)

        try:
            with driver.session(database=self.database) as session:
                result = session.run(statement, parameters or {})
                records = [self._record_to_dict(record) for record in result]
                summary = None
                consume = getattr(result, "consume", None)
                if callable(consume):
                    summary = consume()
                bookmark = self._extract_bookmark(summary)
                if bookmark:
                    self._last_bookmark = bookmark
                return records
        except (Neo4jError, TransactionError) as e:
            raise ProcessingError(f"HydraDB query failed: {str(e)}")
        except ProcessingError:
            raise
        except Exception as e:
            raise ProcessingError(f"HydraDB query failed: {str(e)}")

    def _record_to_dict(self, record: Any) -> Dict[str, Any]:
        if isinstance(record, dict):
            return dict(record)
        keys = list(record.keys()) if hasattr(record, "keys") else []
        row: Dict[str, Any] = {}
        for key in keys:
            row[key] = self._to_python(record[key])
        return row

    def _to_python(self, value: Any) -> Any:
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        if isinstance(value, dict):
            return {k: self._to_python(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._to_python(v) for v in value]
        if hasattr(value, "items"):
            try:
                return {k: self._to_python(v) for k, v in dict(value).items()}
            except Exception:
                pass
        if hasattr(value, "__iter__") and not isinstance(value, (str, bytes)):
            try:
                return [self._to_python(v) for v in list(value)]
            except Exception:
                pass
        return value

    def _extract_bookmark(self, summary: Any) -> Optional[str]:
        if summary is None:
            return None
        for attr in ("bookmark", "bookmarks"):
            value = getattr(summary, attr, None)
            if isinstance(value, str) and value:
                return value
            if isinstance(value, (list, tuple)) and value:
                first = value[0]
                if isinstance(first, str):
                    return first
        metadata = getattr(summary, "metadata", None)
        if isinstance(metadata, dict):
            bookmark = metadata.get("bookmark")
            if isinstance(bookmark, str):
                return bookmark
        return None

    def _node_from_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        props = self._decode_json_prop(row.get("vg_props"), default={})
        labels = self._decode_json_prop(row.get("vg_labels"), default=[])
        if not isinstance(props, dict):
            props = {}
        if not isinstance(labels, list):
            labels = [labels] if labels else []
        node_id = row.get("id")
        original = row.get("node_id")
        if original is not None and "id" not in props:
            props = dict(props)
            props.setdefault("node_id", original)
        return {
            "id": node_id,
            "labels": labels,
            "properties": props,
        }

    def _decode_json_prop(self, value: Any, default: Any) -> Any:
        if value is None:
            return default
        if isinstance(value, (dict, list)):
            return value
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (TypeError, ValueError):
                return default
        return default

    def _prepare_node_row(
        self,
        labels: List[str],
        properties: Dict[str, Any],
    ) -> Dict[str, Any]:
        properties = dict(properties or {})
        original_id = properties.get("id", properties.get("node_id"))
        if original_id is None:
            original_id = str(uuid.uuid4())
            properties["id"] = original_id
        vertex_id = hydradb_vertex_id(original_id)
        label = _primary_label(labels)
        clean_labels = [_sanitize_ident(lbl, "label") for lbl in (labels or [label])]
        stored_props = {
            key: _scalar_property(val)
            for key, val in properties.items()
            if key not in _INTERNAL_PROPS
        }
        return {
            "id": vertex_id,
            "label": label,
            "node_id": str(original_id),
            "vg_labels": json.dumps(clean_labels),
            "vg_props": json.dumps(stored_props, default=str, sort_keys=True),
            "labels": clean_labels,
            "properties": stored_props,
        }

    def _upsert_node_rows(self, rows: List[Dict[str, Any]], **options) -> None:
        by_label: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            by_label.setdefault(row["label"], []).append(row)

        for label, label_rows in by_label.items():
            query = (
                f"UNWIND $rows AS row MERGE (n {{id: row.id}}) "
                f"SET n:{label}, n.node_id = row.node_id, "
                f"n.vg_labels = row.vg_labels, n.vg_props = row.vg_props"
            )
            for chunk in _chunked(label_rows, HYDRADB_UNWIND_CHUNK):
                payload = [
                    {
                        "id": item["id"],
                        "node_id": item["node_id"],
                        "vg_labels": item["vg_labels"],
                        "vg_props": item["vg_props"],
                    }
                    for item in chunk
                ]
                self._run(query, {"rows": payload}, **options)

    def create_node(
        self,
        labels: List[str],
        properties: Dict[str, Any],
        **options,
    ) -> Dict[str, Any]:
        """
        Create or upsert a node.

        HydraDB keys vertices by integer ``id``. A string ``id`` / ``node_id``
        in ``properties`` is hashed with :func:`hydradb_vertex_id` and stored
        on the node as ``node_id``.
        """
        tracking_id = self.progress_tracker.start_tracking(
            module="graph_store",
            submodule="HydraDBStore",
            message=f"Creating node with labels {labels}",
        )
        try:
            row = self._prepare_node_row(labels, properties)
            self._upsert_node_rows([row], **options)
            node_data = {
                "id": row["id"],
                "labels": row["labels"],
                "properties": row["properties"],
            }
            self.progress_tracker.stop_tracking(
                tracking_id,
                status="completed",
                message=f"Created node with ID {row['id']}",
            )
            return node_data
        except (ValidationError, ProcessingError):
            self.progress_tracker.stop_tracking(
                tracking_id, status="failed", message="create_node failed"
            )
            raise
        except Exception as e:
            self.progress_tracker.stop_tracking(
                tracking_id, status="failed", message=str(e)
            )
            raise ProcessingError(f"Failed to create node: {str(e)}")

    def create_nodes(
        self,
        nodes: List[Dict[str, Any]],
        **options,
    ) -> List[Dict[str, Any]]:
        """Create multiple nodes using chunked UNWIND upserts."""
        tracking_id = self.progress_tracker.start_tracking(
            module="graph_store",
            submodule="HydraDBStore",
            message=f"Creating {len(nodes)} nodes in batch",
        )
        try:
            prepared = [
                self._prepare_node_row(
                    node.get("labels", []),
                    node.get("properties", {}),
                )
                for node in nodes
            ]
            if prepared:
                self._upsert_node_rows(prepared, **options)
            created = [
                {
                    "id": row["id"],
                    "labels": row["labels"],
                    "properties": row["properties"],
                }
                for row in prepared
            ]
            self.progress_tracker.stop_tracking(
                tracking_id,
                status="completed",
                message=f"Created {len(created)} nodes",
            )
            return created
        except (ValidationError, ProcessingError):
            self.progress_tracker.stop_tracking(
                tracking_id, status="failed", message="create_nodes failed"
            )
            raise
        except Exception as e:
            self.progress_tracker.stop_tracking(
                tracking_id, status="failed", message=str(e)
            )
            raise ProcessingError(f"Failed to create nodes: {str(e)}")

    def get_node(
        self,
        node_id: Union[int, str],
        **options,
    ) -> Optional[Dict[str, Any]]:
        """Get a node by integer vertex id or original string key."""
        try:
            vertex_id = hydradb_vertex_id(node_id)
            query = (
                "MATCH (n {id: $id}) "
                "RETURN n.id AS id, n.node_id AS node_id, "
                "n.vg_labels AS vg_labels, n.vg_props AS vg_props"
            )
            records = self._run(query, {"id": vertex_id}, **options)
            if not records:
                return None
            return self._node_from_row(records[0])
        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            raise ProcessingError(f"Failed to get node: {str(e)}")

    def get_nodes(
        self,
        labels: Optional[List[str]] = None,
        properties: Optional[Dict[str, Any]] = None,
        limit: int = 100,
        **options,
    ) -> List[Dict[str, Any]]:
        """Get nodes matching labels and optional property filters."""
        try:
            if labels:
                label = _primary_label(labels)
                query = (
                    f"MATCH (n:{label}) "
                    "RETURN n.id AS id, n.node_id AS node_id, "
                    "n.vg_labels AS vg_labels, n.vg_props AS vg_props "
                    f"LIMIT {int(limit)}"
                )
            else:
                query = (
                    "MATCH (n) WHERE n.id IS NOT NULL "
                    "RETURN n.id AS id, n.node_id AS node_id, "
                    "n.vg_labels AS vg_labels, n.vg_props AS vg_props "
                    f"LIMIT {int(limit)}"
                )
            records = self._run(query, {}, **options)
            nodes = [self._node_from_row(record) for record in records]
            if labels and len(labels) > 1:
                required = set(labels)
                nodes = [
                    n
                    for n in nodes
                    if required.issubset(set(n.get("labels") or []))
                ]
            if properties:
                filtered = []
                for node in nodes:
                    node_props = node.get("properties") or {}
                    if all(node_props.get(k) == v for k, v in properties.items()):
                        filtered.append(node)
                nodes = filtered
            return nodes[: int(limit)]
        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            raise ProcessingError(f"Failed to get nodes: {str(e)}")

    def update_node(
        self,
        node_id: Union[int, str],
        properties: Dict[str, Any],
        merge: bool = True,
        **options,
    ) -> Dict[str, Any]:
        """Update a node's properties. ``id`` itself cannot be changed."""
        try:
            existing = self.get_node(node_id, **options)
            if existing is None:
                raise ProcessingError(f"Node with ID {node_id} not found")

            current = dict(existing.get("properties") or {})
            incoming = {
                key: _scalar_property(val)
                for key, val in (properties or {}).items()
                if key not in ("id",) + _INTERNAL_PROPS
            }
            if merge:
                current.update(incoming)
            else:
                preserved_id = current.get("id")
                current = dict(incoming)
                if preserved_id is not None:
                    current["id"] = preserved_id

            vertex_id = hydradb_vertex_id(node_id)
            vg_props = json.dumps(current, default=str, sort_keys=True)
            # MATCH ... SET is a write; read the node back in a second statement.
            self._run(
                "MATCH (n {id: $id}) SET n.vg_props = $vg_props",
                {"id": vertex_id, "vg_props": vg_props},
                **options,
            )
            updated = self.get_node(vertex_id, **options)
            if updated is None:
                raise ProcessingError(f"Node with ID {node_id} not found")
            return updated
        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            raise ProcessingError(f"Failed to update node: {str(e)}")

    def delete_node(
        self,
        node_id: Union[int, str],
        detach: bool = True,
        **options,
    ) -> bool:
        """Delete a node. Detach delete is the supported HydraDB form."""
        try:
            vertex_id = hydradb_vertex_id(node_id)
            if detach:
                query = "MATCH (n {id: $id}) DETACH DELETE n"
            else:
                query = "MATCH (n {id: $id}) DELETE n"
            self._run(query, {"id": vertex_id}, **options)
            return True
        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            raise ProcessingError(f"Failed to delete node: {str(e)}")

    def _relationship_id(
        self,
        start_id: int,
        end_id: int,
        rel_type: str,
        properties: Dict[str, Any],
    ) -> int:
        if "id" in properties and properties["id"] is not None:
            return hydradb_vertex_id(properties["id"])
        seed = f"{start_id}:{rel_type}:{end_id}:{uuid.uuid4()}"
        return hydradb_vertex_id(seed)

    def create_relationship(
        self,
        start_node_id: Union[int, str],
        end_node_id: Union[int, str],
        rel_type: str,
        properties: Optional[Dict[str, Any]] = None,
        **options,
    ) -> Dict[str, Any]:
        """Create a directed relationship with a single type."""
        tracking_id = self.progress_tracker.start_tracking(
            module="graph_store",
            submodule="HydraDBStore",
            message=f"Creating relationship [{rel_type}]",
        )
        try:
            rel_type = _sanitize_ident(rel_type, "relationship type")
            properties = dict(properties or {})
            start_id = hydradb_vertex_id(start_node_id)
            end_id = hydradb_vertex_id(end_node_id)
            rel_id = self._relationship_id(start_id, end_id, rel_type, properties)
            stored_props = {
                key: _scalar_property(val)
                for key, val in properties.items()
                if key not in _INTERNAL_PROPS
            }
            vg_props = json.dumps(stored_props, default=str, sort_keys=True)

            merge_query = (
                "UNWIND $rows AS row "
                "MATCH (s {id: row.src}) MATCH (d {id: row.dst}) "
                f"MERGE (s)-[r:{rel_type} {{id: row.rid}}]->(d) "
                "SET r.vg_props = row.vg_props"
            )
            self._run(
                merge_query,
                {
                    "rows": [
                        {
                            "src": start_id,
                            "dst": end_id,
                            "rid": rel_id,
                            "vg_props": vg_props,
                        }
                    ]
                },
                **options,
            )
            rel_data = {
                "id": rel_id,
                "type": rel_type,
                "start_node_id": start_id,
                "end_node_id": end_id,
                "properties": stored_props,
            }
            self.progress_tracker.stop_tracking(
                tracking_id,
                status="completed",
                message=f"Created relationship with ID {rel_id}",
            )
            return rel_data
        except (ValidationError, ProcessingError):
            self.progress_tracker.stop_tracking(
                tracking_id, status="failed", message="create_relationship failed"
            )
            raise
        except Exception as e:
            self.progress_tracker.stop_tracking(
                tracking_id, status="failed", message=str(e)
            )
            raise ProcessingError(f"Failed to create relationship: {str(e)}")

    def _require_rel_type(self, rel_type: Optional[str]) -> str:
        if not rel_type:
            raise ValidationError(
                "HydraDB relationship queries require a single relationship type"
            )
        return _sanitize_ident(rel_type, "relationship type")

    def _relationship_from_row(
        self, row: Dict[str, Any], rel_type: str
    ) -> Dict[str, Any]:
        props = self._decode_json_prop(row.get("vg_props"), default={})
        if not isinstance(props, dict):
            props = {}
        return {
            "id": row.get("id"),
            "type": row.get("rel_type") or rel_type,
            "start_node_id": row.get("start_id"),
            "end_node_id": row.get("end_id"),
            "properties": props,
        }

    def _fetch_relationships(
        self,
        node_id: Optional[Union[int, str]],
        rel_type: str,
        direction: str,
        limit: int,
        **options,
    ) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {}
        if node_id is None:
            query = (
                f"MATCH (a)-[r:{rel_type}]->(b) "
                "RETURN r.id AS id, a.id AS start_id, b.id AS end_id, "
                "r.vg_props AS vg_props "
                f"LIMIT {int(limit)}"
            )
        elif direction == "in":
            params["id"] = hydradb_vertex_id(node_id)
            query = (
                f"MATCH (a {{id: $id}})<-[r:{rel_type}]-(b) "
                "RETURN r.id AS id, b.id AS start_id, a.id AS end_id, "
                "r.vg_props AS vg_props "
                f"LIMIT {int(limit)}"
            )
        else:
            params["id"] = hydradb_vertex_id(node_id)
            query = (
                f"MATCH (a {{id: $id}})-[r:{rel_type}]->(b) "
                "RETURN r.id AS id, a.id AS start_id, b.id AS end_id, "
                "r.vg_props AS vg_props "
                f"LIMIT {int(limit)}"
            )
        records = self._run(query, params, **options)
        return [self._relationship_from_row(record, rel_type) for record in records]

    def get_relationships(
        self,
        node_id: Optional[Union[int, str]] = None,
        rel_type: Optional[str] = None,
        direction: str = "out",
        limit: int = 100,
        **options,
    ) -> List[Dict[str, Any]]:
        """
        Get relationships using directed, single-type patterns.

        ``direction="both"`` runs outgoing and incoming queries separately
        and merges the rows in Python.
        """
        try:
            rel_type = self._require_rel_type(rel_type)
            if direction not in ("in", "out", "both"):
                raise ValidationError(
                    f"Invalid direction '{direction}': expected 'in', 'out', or 'both'"
                )
            if direction == "both" and node_id is not None:
                outgoing = self._fetch_relationships(
                    node_id, rel_type, "out", limit, **options
                )
                incoming = self._fetch_relationships(
                    node_id, rel_type, "in", limit, **options
                )
                merged: List[Dict[str, Any]] = []
                seen = set()
                for rel in outgoing + incoming:
                    key = (
                        rel.get("id"),
                        rel.get("start_node_id"),
                        rel.get("end_node_id"),
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    merged.append(rel)
                    if len(merged) >= limit:
                        break
                return merged
            fetch_direction = "out" if node_id is None else direction
            return self._fetch_relationships(
                node_id, rel_type, fetch_direction, limit, **options
            )
        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            raise ProcessingError(f"Failed to get relationships: {str(e)}")

    def delete_relationship(
        self,
        rel_id: Union[int, str],
        **options,
    ) -> bool:
        """
        Delete a relationship by id.

        HydraDB requires a directed typed pattern, so ``rel_type`` must be
        passed in ``options``. Optional ``start_node_id`` / ``end_node_id``
        narrow the match to the endpoints.
        """
        try:
            rel_type = self._require_rel_type(options.get("rel_type"))
            rel_vertex = hydradb_vertex_id(rel_id)
            start_node_id = options.get("start_node_id")
            end_node_id = options.get("end_node_id")
            params: Dict[str, Any] = {"rid": rel_vertex}
            if start_node_id is not None and end_node_id is not None:
                params["src"] = hydradb_vertex_id(start_node_id)
                params["dst"] = hydradb_vertex_id(end_node_id)
                query = (
                    f"MATCH (a {{id: $src}})-[r:{rel_type} {{id: $rid}}]->"
                    f"(b {{id: $dst}}) DELETE r"
                )
            else:
                query = (
                    f"MATCH (a)-[r:{rel_type} {{id: $rid}}]->(b) DELETE r"
                )
            self._run(query, params, **options)
            return True
        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            raise ProcessingError(f"Failed to delete relationship: {str(e)}")

    def execute_query(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
        **options,
    ) -> Dict[str, Any]:
        """
        Execute a single auto-commit Cypher statement.

        Optional ``consistency``, ``bookmark``, and ``cell_id`` values are
        forwarded as Bolt RUN metadata.
        """
        tracking_id = self.progress_tracker.start_tracking(
            module="graph_store",
            submodule="HydraDBStore",
            message="Executing Cypher query",
        )
        try:
            records = self._run(query, parameters or {}, **options)
            keys = list(records[0].keys()) if records else []
            self.progress_tracker.stop_tracking(
                tracking_id,
                status="completed",
                message=f"Query returned {len(records)} records",
            )
            metadata = {
                "query": query,
                "database": self.database,
                "cell_id": options.get("cell_id", self.cell_id),
            }
            if options.get("consistency"):
                metadata["consistency"] = options["consistency"]
            if self._last_bookmark:
                metadata["bookmark"] = self._last_bookmark
            return {
                "success": True,
                "records": records,
                "keys": keys,
                "metadata": metadata,
            }
        except (ValidationError, ProcessingError):
            self.progress_tracker.stop_tracking(
                tracking_id, status="failed", message="execute_query failed"
            )
            raise
        except Exception as e:
            self.progress_tracker.stop_tracking(
                tracking_id, status="failed", message=str(e)
            )
            raise ProcessingError(f"Query execution failed: {str(e)}")

    def _neighbor_query(
        self,
        vertex_id: int,
        rel_type: str,
        direction: str,
        depth: int,
    ) -> str:
        depth = max(1, int(depth))
        if direction == "in":
            # Incoming variable-length MATCH walks forward from the right-hand
            # node, so inbound neighbors always use a single directed hop.
            pattern = f"<-[r:{rel_type}]-"
        elif depth == 1:
            pattern = f"-[r:{rel_type}]->"
        else:
            pattern = f"-[r:{rel_type}*1..{depth}]->"
        return (
            f"MATCH (start {{id: $id}}){pattern}(neighbor) "
            "RETURN DISTINCT neighbor.id AS id, neighbor.node_id AS node_id, "
            "neighbor.vg_labels AS vg_labels, neighbor.vg_props AS vg_props"
        )

    def get_neighbors(
        self,
        node_id: Union[int, str],
        rel_type: Optional[str] = None,
        direction: str = "out",
        depth: int = 1,
        **options,
    ) -> List[Dict[str, Any]]:
        """Get neighboring nodes with a bounded, directed traversal."""
        try:
            rel_type = self._require_rel_type(rel_type)
            depth = max(1, int(depth))
            vertex_id = hydradb_vertex_id(node_id)

            def _one_hop(current_id: int, hop_direction: str) -> List[Dict[str, Any]]:
                query = self._neighbor_query(current_id, rel_type, hop_direction, 1)
                records = self._run(query, {"id": current_id}, **options)
                return [self._node_from_row(record) for record in records]

            if direction == "both":
                directions = ("out", "in")
            elif direction in ("in", "out"):
                directions = (direction,)
            else:
                raise ValidationError(
                    f"Invalid direction '{direction}': expected 'in', 'out', or 'both'"
                )

            if direction == "out" and depth > 1:
                query = self._neighbor_query(vertex_id, rel_type, "out", depth)
                records = self._run(query, {"id": vertex_id}, **options)
                return [self._node_from_row(record) for record in records]

            neighbors: List[Dict[str, Any]] = []
            seen = {vertex_id}
            frontier = [vertex_id]
            for _ in range(depth):
                next_frontier: List[int] = []
                for current in frontier:
                    for hop_direction in directions:
                        for neighbor in _one_hop(current, hop_direction):
                            nid = neighbor.get("id")
                            if nid in seen:
                                continue
                            seen.add(nid)
                            neighbors.append(neighbor)
                            if isinstance(nid, int):
                                next_frontier.append(nid)
                frontier = next_frontier
                if not frontier:
                    break
            return neighbors
        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            raise ProcessingError(f"Failed to get neighbors: {str(e)}")

    def shortest_path(
        self,
        start_node_id: Union[int, str],
        end_node_id: Union[int, str],
        rel_type: Optional[str] = None,
        max_depth: int = 5,
        **options,
    ) -> Optional[Dict[str, Any]]:
        """
        Find a shortest path with HydraDB ``algo.SPpaths``.

        ``rel_type`` is required because HydraDB path procedures take an
        explicit relationship type list.
        """
        try:
            rel_type = self._require_rel_type(rel_type)
            start_id = hydradb_vertex_id(start_node_id)
            end_id = hydradb_vertex_id(end_node_id)
            max_depth = max(1, int(max_depth))
            query = (
                "CALL algo.SPpaths({"
                "sourceNode: $source, targetNode: $target, "
                f"relTypes: ['{rel_type}'], maxLen: {max_depth}, "
                "relDirection: 'outgoing', pathCount: 1"
                "}) YIELD path, pathWeight, pathCost "
                "RETURN path, pathWeight, pathCost"
            )
            records = self._run(
                query, {"source": start_id, "target": end_id}, **options
            )
            if not records:
                return None
            path = records[0].get("path")
            nodes, relationships = self._parse_path(path)
            length = records[0].get("pathCost")
            if length is None:
                length = max(0, len(nodes) - 1) if nodes else 0
            return {
                "length": length,
                "nodes": nodes,
                "relationships": relationships,
            }
        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            raise ProcessingError(f"Failed to find shortest path: {str(e)}")

    def _parse_path(self, path: Any) -> tuple:
        nodes: List[Dict[str, Any]] = []
        relationships: List[Dict[str, Any]] = []
        if path is None:
            return nodes, relationships
        raw_nodes = getattr(path, "nodes", None)
        raw_rels = getattr(path, "relationships", None)
        if raw_nodes is not None:
            for node in raw_nodes:
                node_dict = (
                    dict(node)
                    if hasattr(node, "items") or isinstance(node, dict)
                    else {}
                )
                nodes.append(
                    {
                        "id": node_dict.get("id", getattr(node, "id", None)),
                        "labels": list(getattr(node, "labels", []) or []),
                        "properties": node_dict,
                    }
                )
        if raw_rels is not None:
            for rel in raw_rels:
                rel_dict = (
                    dict(rel)
                    if hasattr(rel, "items") or isinstance(rel, dict)
                    else {}
                )
                relationships.append(
                    {
                        "id": rel_dict.get("id", getattr(rel, "id", None)),
                        "type": getattr(rel, "type", rel_dict.get("type")),
                        "properties": rel_dict,
                    }
                )
        if isinstance(path, dict):
            nodes = path.get("nodes", nodes)
            relationships = path.get("relationships", relationships)
        return nodes, relationships

    def create_index(
        self,
        label: str,
        property_name: str,
        index_type: str = "btree",
        **options,
    ) -> bool:
        """
        No-op index hook.

        HydraDB indexes vertices by integer id and typed adjacency. It does
        not accept Neo4j ``CREATE INDEX`` / ``CREATE CONSTRAINT`` DDL.
        """
        self.logger.info(
            "HydraDB indexes vertices by integer id and typed adjacency; "
            f"skipping CREATE INDEX for {label}.{property_name} ({index_type})"
        )
        return True

    def get_stats(self) -> Dict[str, Any]:
        """Get graph statistics using HydraDB-supported aggregations."""
        try:
            stats: Dict[str, Any] = {
                "database": self.database,
                "cell_id": self.cell_id,
            }
            node_rows = self._run(
                "MATCH (n) WHERE n.id IS NOT NULL RETURN count(*) AS count"
            )
            stats["node_count"] = node_rows[0]["count"] if node_rows else 0

            # Relationship counts need a type on the legacy engine. Callers
            # that know their types can query them directly; here we report
            # the node total and leave typed counts empty unless a type list
            # was stored by the application.
            stats["relationship_count"] = 0
            stats["label_counts"] = {}
            stats["relationship_type_counts"] = {}

            labeled = self._run(
                "MATCH (n) WHERE n.vg_labels IS NOT NULL "
                "RETURN n.vg_labels AS vg_labels"
            )
            label_counts: Dict[str, int] = {}
            for row in labeled:
                labels = self._decode_json_prop(row.get("vg_labels"), default=[])
                if isinstance(labels, list):
                    for label in labels:
                        label_counts[str(label)] = label_counts.get(str(label), 0) + 1
            stats["label_counts"] = label_counts
            return stats
        except Exception as e:
            self.logger.warning(f"Failed to get stats: {str(e)}")
            return {"status": "error", "message": str(e)}
