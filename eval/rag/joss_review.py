"""Generate or score an offline blinded citation review.

python -m eval.rag.joss_review RUN_DIR OUTPUT_DIR [--labels LABELS.json]

generate(run, out) reads rows.jsonl and passages.json. The first seed encountered
selects up to 50 common successful questions, proportionally by dataset and
answerability. Share only review.json (a shuffled array of blind_id, question,
raw_answer and citations). Each citation has its emitted citation_id and a
passage object or null for an unresolved reference. Keep mapping.json private;
use a fresh output directory for a new batch.

import_labels(run, out, labels) uses that same mapping and writes scores.json
keyed by system. LABELS.json is an array of joss_metrics.annotations records:
blind_id, claim_id (nonempty string or integer), citation_id (emitted ID),
label_a, label_b (supported, partial, unsupported or unverifiable), adjudicated
(required on disagreement), and optional boolean sufficient. Use citation_id
null without ratings for an uncited claim. For an answer with no factual claims
submit just {"blind_id": "..."}. Cover every answer and emitted reference;
no ratings or claim boundaries are inferred. Both functions take Path objects.
"""

import argparse
import json
from collections import defaultdict
from pathlib import Path
from random import Random, SystemRandom
from uuid import uuid4

from .joss_metrics import annotations


def _sample(rows):
    if not rows:
        raise ValueError('empty run')
    seed = rows[0]['seed']
    systems = sorted({r['system'] for r in rows})
    groups = defaultdict(dict)
    for row in rows:
        if row['seed'] != seed:
            continue
        group = groups[row['dataset'], row['id']]
        if row['system'] in group:
            raise ValueError('duplicate system response')
        group[row['system']] = row

    strata = defaultdict(list)
    for key, group in sorted(groups.items()):
        if len(group) != len(systems) or any(r['error'] is not None for r in group.values()):
            continue
        if len({(r['question'], r['answerable']) for r in group.values()}) != 1:
            raise ValueError('inconsistent question metadata')
        strata[key[0], group[systems[0]]['answerable']].append(key)

    total = sum(map(len, strata.values()))
    if not total:
        raise ValueError('no common successful questions at first seed')
    size = min(50, total)
    # Largest remainders keep the total exact, including small smoke batches.
    quotas = {k: size * len(v) // total for k, v in strata.items()}
    order = sorted(strata, key=lambda k: (-(size * len(strata[k]) % total), k))
    for k in order[:size - sum(quotas.values())]:
        quotas[k] += 1
    rng = Random(seed)
    for k in order:
        for key in rng.sample(strata[k], quotas[k]):
            for system in systems:
                yield groups[key][system]


def _batch(run: Path):
    with (run / 'rows.jsonl').open(encoding='utf-8') as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    passages = {}
    for p in json.loads((run / 'passages.json').read_text(encoding='utf-8')):
        if p['id'] in passages:
            raise ValueError('duplicate passage ID')
        passages[p['id']] = {k: p[k] for k in ('id', 'title', 'text')}
    for row in _sample(rows):
        citations = []
        for cid in dict.fromkeys(row['emitted']):
            pid = row['resolved'][cid]
            citations.append(dict(citation_id=cid, passage=None if pid is None else passages[pid]))
        item = dict(question=row['question'], raw_answer=row['raw_answer'], citations=citations)
        source = {k: row[k] for k in ('dataset', 'id', 'system', 'seed')}
        source['emitted'] = [c['citation_id'] for c in citations]
        yield item, source


def _write(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def generate(run: Path, out: Path) -> None:
    review, mapping = [], {}
    for item, source in _batch(run):
        blind_id = uuid4().hex
        review.append(dict(blind_id=blind_id, **item))
        mapping[blind_id] = source
    SystemRandom().shuffle(review)
    out.mkdir(parents=True, exist_ok=True)
    if (out / 'review.json').exists():
        raise ValueError('review already exists')
    private = out / 'mapping.json'
    private.touch(mode=0o600, exist_ok=False)
    _write(private, mapping)
    _write(out / 'review.json', review)


def import_labels(run: Path, out: Path, labels: Path) -> dict:
    mapping = json.loads((out / 'mapping.json').read_text(encoding='utf-8'))
    review = json.loads((out / 'review.json').read_text(encoding='utf-8'))
    def identity(source):
        return source['dataset'], source['id'], source['system'], source['seed']

    expected = {identity(source): (item, source) for item, source in _batch(run)}
    if len(review) != len(mapping) or {item['blind_id'] for item in review} != mapping.keys():
        raise ValueError('review does not match mapping')
    for item in review:
        source = mapping[item.pop('blind_id')]
        if expected.pop(identity(source), None) != (item, source):
            raise ValueError('review or mapping does not match run')
    if expected:
        raise ValueError('review or mapping does not match run')

    records = json.loads(labels.read_text(encoding='utf-8'))
    if not isinstance(records, list):
        raise ValueError('expected an array of labels')
    grouped = defaultdict(list)
    for record in records:
        if not isinstance(record, dict) or record.get('blind_id') not in mapping:
            raise ValueError('unknown blind_id')
        grouped[record['blind_id']].append(record)
    if grouped.keys() != mapping.keys():
        raise ValueError('missing blind_id')

    by_system = defaultdict(list)
    for blind_id, batch in grouped.items():
        source = mapping[blind_id]
        target = by_system[source['system']]
        cited = set()
        if batch != [{'blind_id': blind_id}]:
            for record in batch:
                claim = record.get('claim_id')
                if type(claim) not in (int, str) or not str(claim).strip() or 'citation_id' not in record:
                    raise ValueError('invalid claim or missing citation_id')
                cid = record['citation_id']
                if cid is None:
                    if {'label_a', 'label_b', 'adjudicated'} & record.keys():
                        raise ValueError('unexpected rating for uncited claim')
                else:
                    if not {'label_a', 'label_b'} <= record.keys():
                        raise ValueError('missing ratings')
                    cited.add(cid)
                target.append(record)
        if cited != set(source['emitted']):
            raise ValueError(f'citation IDs do not match mapping for {blind_id}')
    scores = {name: annotations(batch) for name, batch in sorted(by_system.items())}
    _write(out / 'scores.json', scores)
    return scores


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('run', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('--labels', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.labels is None:
            generate(args.run, args.out)
        else:
            import_labels(args.run, args.out, args.labels)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()