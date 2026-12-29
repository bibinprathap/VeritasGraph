"""Portable .vgk archives. Never extract files or execute archive contents."""

import hashlib
import io
import json
import re
import zipfile
import zlib
from copy import deepcopy

from veritasgraph import governance, pii
from veritasgraph.ontology import key
from veritasgraph.text import norm

LIMIT = 32 * 1024 * 1024
KINDS = ("sources", "entities", "relationships")
CONFIG = {
    "types": ("description", "parent"),
    "predicates": ("description", "domain_type", "range_type", "inverse"),
    "terms": ("definition",),
}


def encode(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def export(engine, media=()):
    with engine._read(), engine.store.read():
        data = engine.export_graph()
        data["ontology"] = engine.ontology.snapshot()
        data["ontology"]["terms"] = engine.ontology.list_terms(limit=10**9)
    assets = {s["digest"] for s in data["sources"].values() if "digest" in s}
    files = {"graph.json": encode(data)}
    for path in media:
        if path.stat().st_size > LIMIT:
            raise ValueError("Asset too large")
        raw = path.read_bytes()
        sha = digest(raw)
        if sha not in assets:
            raise ValueError("Asset does not match any source")
        files["media/" + sha] = raw
        assets.remove(sha)
    manifest = {
        "version": 1,
        "omitted_media": sorted(assets),
        "files": {k: digest(v) for k, v in files.items()},
    }
    files["manifest.json"] = encode(manifest)
    if sum(map(len, files.values())) > LIMIT:
        raise ValueError("Package too large")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in files.items():
            z.writestr(name, body)
    if out.tell() > LIMIT:
        raise ValueError("Package too large")
    return out.getvalue()


def unpack(raw):
    if len(raw) > LIMIT:
        raise ValueError("Package too large")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            names = z.namelist()
            if (
                len(names) > 128
                or len(set(names)) != len(names)
                or sum(i.file_size for i in z.infolist()) > LIMIT
            ):
                raise ValueError("Invalid package size or duplicate files")
            if any(
                n not in ("graph.json", "manifest.json")
                and not re.fullmatch("media/[a-f0-9]{64}", n)
                for n in names
            ):
                raise ValueError("Unexpected path")
            m = json.loads(z.read("manifest.json"))
            files = {n: z.read(n) for n in names if n != "manifest.json"}
            if m["version"] != 1 or m["files"] != {
                k: digest(v) for k, v in files.items()
            }:
                raise ValueError("Unsupported version or digest mismatch")
            data = json.loads(files.pop("graph.json"))
            if not all(isinstance(data[k], dict) for k in KINDS):
                raise ValueError("Invalid graph tables")
            if not all(isinstance(data["ontology"][k], list) for k in CONFIG):
                raise ValueError("Invalid ontology tables")
            for kind in KINDS:
                for rid, row in data[kind].items():
                    if row["id"] != rid or not re.fullmatch(
                        r"[A-Za-z0-9_-]{1,128}(?:#\d+)?", rid
                    ):
                        raise ValueError("Invalid identifier")
                    if not isinstance(row.get("pii_flags", []), list) or not all(
                        isinstance(f, str) for f in row.get("pii_flags", [])
                    ):
                        raise ValueError("Invalid PII flags")
                    if kind == "sources":
                        if not re.fullmatch(
                            r"[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9]+#\d+", rid
                        ):
                            raise ValueError("Invalid source reference")
                        if "digest" in row and not re.fullmatch(
                            "[0-9a-f]{64}", row["digest"]
                        ):
                            raise ValueError("Invalid source digest")
                        if not all(
                            isinstance(row[k], str) for k in ("text", "title", "doc_id")
                        ):
                            raise ValueError("Invalid source")
                        row["text"], flags = pii.prepare_chunk(row["text"])
                        if flags:
                            row["pii_flags"] = flags
                    else:
                        if (
                            not isinstance(row["sources"], list)
                            or not set(row["sources"]) <= data["sources"].keys()
                        ):
                            raise ValueError("Dangling source")
                        if not isinstance(row["description"], str):
                            raise ValueError("Bad description")
                        if kind == "entities":
                            if not row["name"].strip() or not isinstance(
                                row["type"], str
                            ):
                                raise ValueError("Invalid entity")
                        elif (
                            not {row["source"], row["target"]}
                            <= data["entities"].keys()
                        ):
                            raise ValueError("Dangling endpoint")
            for kind in CONFIG:
                for item in data["ontology"][kind]:
                    if not isinstance(item.get("synonyms", []), list) or not all(
                        isinstance(s, str) for s in item.get("synonyms", [])
                    ):
                        raise ValueError("Invalid synonyms")
                    if any(
                        item.get(k) is not None and not isinstance(item[k], str)
                        for k in CONFIG[kind]
                    ):
                        raise ValueError("Invalid ontology metadata")
                    if kind == "terms" and not isinstance(item.get("entity_ids"), list):
                        raise ValueError("Invalid term links")
                    if (
                        not item["name"].strip()
                        or not set(item.get("entity_ids", []))
                        <= data["entities"].keys()
                    ):
                        raise ValueError("Invalid ontology record")
            assets = {s.get("digest") for s in data["sources"].values()}
            if any(
                name != "media/" + digest(blob) or digest(blob) not in assets
                for name, blob in files.items()
            ):
                raise ValueError("Invalid media")
            return data, m
    except (
        AttributeError,
        KeyError,
        TypeError,
        RuntimeError,
        RecursionError,
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        NotImplementedError,
    ) as exc:
        raise ValueError("Malformed package") from exc


def transfer(engine, raw, apply=False, actor="cli"):
    data, manifest = unpack(raw)
    store = engine.store
    with engine._lock, store.transaction():
        engine._sync()
        current = engine.export_graph()
        mapping = {k: {} for k in KINDS}
        additions = {k: 0 for k in KINDS}
        conflicts = []
        names = {norm(e["name"]): i for i, e in current["entities"].items()}
        pairs = {
            (r["source"], r["target"]): i for i, r in current["relationships"].items()
        }
        for kind in KINDS:
            target = current[kind]
            for rid, original in data[kind].items():
                row = deepcopy(original)
                dest = rid
                if kind == "entities":
                    dest = names.setdefault(norm(row["name"]), rid)
                if kind == "relationships":
                    for field in ("source", "target"):
                        row[field] = mapping["entities"][row[field]]
                    dest = pairs.setdefault((row["source"], row["target"]), rid)
                if kind != "sources":
                    row["sources"] = [mapping["sources"][s] for s in row["sources"]]
                if dest in target and target[dest] != row:
                    old = target[dest]
                    conflicts.append(rid)
                    same = (
                        kind == "entities" and norm(old["name"]) == norm(row["name"])
                    ) or (
                        kind == "relationships"
                        and (old["source"], old["target"])
                        == (row["source"], row["target"])
                    )
                    if same:
                        old["sources"] = list(
                            dict.fromkeys(old["sources"] + row["sources"])
                        )
                        if row.get("pii_flags"):
                            old["pii_flags"] = sorted(
                                set(old.get("pii_flags", []) + row["pii_flags"])
                            )
                    else:
                        prefix = {
                            "sources": "doc",
                            "entities": "ent",
                            "relationships": "rel",
                        }[kind]
                        dest = (
                            prefix
                            + "_"
                            + digest(encode(row))[:24]
                            + ("#0" if kind == "sources" else "")
                        )
                        row.update(id=dest, origin_id=rid)
                        if kind == "sources":
                            row["doc_id"] = dest.split("#")[0]
                        if dest in target and target[dest] != row:
                            raise ValueError("Unresolved collision")
                if kind == "entities":
                    names[norm(row["name"])] = dest
                elif kind == "relationships":
                    pairs[row["source"], row["target"]] = dest
                mapping[kind][rid] = dest
                if dest not in target:
                    target[dest] = row
                    additions[kind] += 1
        ontology = engine.ontology
        existing = ontology.snapshot()
        existing["terms"] = ontology.list_terms(limit=10**9)
        pending = []
        for kind, fields in CONFIG.items():
            known = {key(item["name"]) for item in existing[kind]}
            for item in data["ontology"][kind]:
                if key(item["name"]) in known:
                    continue
                kwargs = {k: item.get(k) for k in fields}
                if kind == "terms":
                    kwargs["entity_ids"] = [
                        mapping["entities"][i] for i in item["entity_ids"]
                    ]
                pending.append((kind, item["name"], item.get("synonyms", []), kwargs))
                known.add(key(item["name"]))
        result = dict(
            additions=additions,
            conflicts=conflicts,
            id_map=mapping,
            proposals=len(pending),
            manifest=manifest,
            applied=False,
        )
        if not apply or (
            not pending and all(current[k] == getattr(engine, k) for k in KINDS)
        ):
            return result
        result["snapshot"] = governance.create_snapshot(
            store, "Before package import", actor
        )["id"]
        changed = {
            k: [
                row
                for rid, row in current[k].items()
                if getattr(engine, k).get(rid) != row
            ]
            for k in KINDS
        }
        if any(changed.values()):
            store.write_rows(**changed)
        for kind, name, synonyms, kwargs in pending:
            getattr(ontology, "upsert_" + kind[:-1])(name, synonyms=synonyms, **kwargs)
        governance.record_audit(store, actor, "package.import", digest(raw), additions)
        result["applied"] = True
    with engine._read():
        engine._hybrid = None
    return result
