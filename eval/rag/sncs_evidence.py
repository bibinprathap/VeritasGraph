"""Freeze the original SNCS evidence locally and rescore cached QA without a judge."""
import hashlib
import json
import shutil

import numpy as np

from . import experiment as x

ARCHIVE = x.ROOT / 'data/sncs-original'
REPORT = x.ROOT / 'results/sncs'
INDEX = ARCHIVE / 'data/eval_index'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + '\n')
    tmp.replace(path)


def freeze():
    manifest = ARCHIVE / 'sha256.json'
    if not manifest.exists():
        files = {}
        for pattern in ('results/rag/**/*', 'eval/rag/*.py', 'eval/rag/config.yaml',
                        'studio_api/graphrag_engine.py', 'data/eval_index/*.json',
                        'data/eval_index/*.npy', 'data/eval_index/veritasgraph/*/*.json',
                        'data/eval_index/msrag/hotpotqa/answers_raw.jsonl',
                        'data/eval_index/msrag/hotpotqa/queries.json'):
            for src in x.ROOT.glob(pattern):
                if not src.is_file():
                    continue
                key = str(src.relative_to(x.ROOT))
                dest = ARCHIVE / key
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.exists():
                    shutil.copyfile(src, dest)
                dest.chmod(0o444)
                files[key] = digest(src)
        write(manifest, files)
        manifest.chmod(0o444)
    for key, expected in json.loads(manifest.read_text()).items():
        if digest(ARCHIVE / key) != expected:
            raise ValueError(f'Frozen artifact differs: {key}')


def keyed(path, field):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    out = {r[field]: r for r in rows}
    if len(rows) != len(out):
        raise ValueError(f'Duplicate IDs in {path}')
    return out


def score():
    freeze()
    groups = json.loads((INDEX / 'hotpotqa_questions.json').read_text())
    questions = {q['id']: q for group in groups.values() for q in group}
    if len(questions) != 296 or set(groups) != {'13', '21', '42'}:
        raise ValueError('Unexpected sample')
    ms = INDEX / 'msrag/hotpotqa'
    queries = json.loads((ms / 'queries.json').read_text())
    if {q['id']: q['query'] for q in queries} != {k: q['question'] for k, q in questions.items()}:
        raise ValueError('MSRAG queries differ')
    original = keyed(ms / 'answers_raw.jsonl', 'id')
    summary = {'archive': digest(ARCHIVE / 'sha256.json'), 'systems': {}}
    for system in x.SYSTEMS:
        cached = keyed(ARCHIVE / f'results/rag/raw/answers/hotpotqa__{system}.jsonl', 'k')
        if set(cached) != set(questions) or set(original) != set(questions):
            raise ValueError('Unpaired cache')
        values = {}
        for qid, q in questions.items():
            r = cached[qid]['v']
            if system == 'msrag' and original[qid]['response'] != r['answer']:
                raise ValueError(f'Conflicting MSRAG output: {qid}')
            pred = x.clean_answer(r['answer']) if not r.get('error') else ''
            values[qid] = dict(em=x.metrics.exact_match(pred, q['answer']),
                               f1=x.metrics.token_f1(pred, q['answer']),
                               blank=not bool(pred), error=bool(r.get('error')))
        seeds = {}
        for seed, group in groups.items():
            rows = [values[q['id']] for q in group]
            seeds[seed] = {k: float(np.mean([r[k] for r in rows])) for k in ('em', 'f1')}
            if system != 'msrag':
                old = ARCHIVE / f'results/rag/metrics/hotpotqa__{system}__seed{seed}.json'
                for row in json.loads(old.read_text())['per_query']:
                    for k in ('em', 'f1'):
                        np.testing.assert_allclose(row[k], values[row['id']][k])
        result = {k: [float(fn([s[k] for s in seeds.values()])) for fn in (np.mean, np.std)]
                  for k in ('em', 'f1')}
        result.update(seeds=seeds, n=len(values), blank=sum(r['blank'] for r in values.values()),
                      errors=sum(r['error'] for r in values.values()))
        summary['systems'][system] = result
        write(REPORT / f'historical/{system}.json', values)
        print(system, result)
    write(REPORT / 'historical/summary.json', summary)


if __name__ == '__main__':
    score()