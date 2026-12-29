"""Read-only graph diagnostics. Only identifiers leave the scorer."""

from collections import defaultdict

from veritasgraph.ontology import key

WEIGHTS = {"evidence": 40, "endpoints": 30, "ontology": 20, "connectivity": 10}


def score_graph(entities, relationships, sources, revision, vocabulary=None):
    """Score a stable graph view. Missing denominators contribute no weight."""
    metrics = {
        name: dict(
            weight=weight, numerator=0, denominator=0, excluded=0, affected_ids=[]
        )
        for name, weight in WEIGHTS.items()
    }
    findings = []
    connected = set()
    names = defaultdict(list)

    def check(metric, rid, passed):
        row = metrics[metric]
        if passed is None:
            row["excluded"] += 1
            return
        row["denominator"] += 1
        if passed:
            row["numerator"] += 1
        else:
            row["affected_ids"].append(rid)

    def inspect(rid, record, edge):
        refs = sorted(set(record.get("sources") or []))
        broken = [sid for sid in refs if sid not in sources]
        valid = [sid for sid in refs if sid in sources]
        entity = rid
        if edge:
            ends = [record.get("source"), record.get("target")]
            entity = next((eid for eid in ends if eid in entities), None)
        context = dict(id=rid, entity_id=entity, source_ids=refs)

        def flag(reason, **extra):
            findings.append(dict(context, reason=reason, **extra))

        check("evidence", rid, bool(valid))
        if not valid:
            flag("unsupported_edge" if edge else "missing_evidence")
        if broken:
            flag("broken_reference", missing=broken)

        conforms = None
        if edge:
            missing = [eid for eid in ends if eid not in entities]
            check("endpoints", rid, not missing)
            if missing:
                flag("invalid_endpoint", missing=missing)
            elif ends[0] != ends[1]:
                connected.update(ends)
            if vocabulary and vocabulary.predicate_names:
                raw = record.get("predicate") or record.get("description") or ""
                conforms = key(raw) in vocabulary.predicates
        else:
            name = key(record.get("name") or "")
            if name:
                names[name].append(rid)
            if vocabulary and vocabulary.type_names:
                conforms = key(record.get("type") or "") in vocabulary.types
        check("ontology", rid, conforms)
        if conforms is False:
            flag("uncertified_predicate" if edge else "uncertified_type")

    for rid in sorted(relationships):
        inspect(rid, relationships[rid], True)
    for rid in sorted(entities):
        record = entities[rid]
        inspect(rid, record, False)
        check("connectivity", rid, rid in connected)
        if rid not in connected:
            findings.append(
                dict(
                    id=rid,
                    entity_id=rid,
                    reason="isolated_entity",
                    source_ids=sorted(set(record.get("sources") or [])),
                )
            )
    for group in names.values():
        if len(group) > 1:
            findings.append(
                dict(
                    id=group[0],
                    entity_id=group[0],
                    reason="duplicate_candidate",
                    candidates=group,
                    source_ids=sorted(
                        {
                            sid
                            for eid in group
                            for sid in entities[eid].get("sources") or []
                        }
                    ),
                )
            )

    active = [m for m in metrics.values() if m["denominator"]]
    total = sum(m["weight"] for m in active)
    weighted = sum(m["weight"] * m["numerator"] / m["denominator"] for m in active)
    return dict(
        formula_version=1,
        graph_revision=revision,
        metrics=metrics,
        findings=findings,
        score=round(100 * weighted / total, 2) if total else None,
    )
