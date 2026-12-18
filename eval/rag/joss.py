"""Isolated passage-level experiments. Never reuse the legacy study caches."""

import argparse
import hashlib
import json
import os
import platform
import subprocess
from functools import partial
from importlib.metadata import version
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory

import httpx
import psutil

from . import joss_backends, joss_data, joss_metrics, resources
from .contract import evidence


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, obj):
    path.write_text(json.dumps(obj, sort_keys=True, indent=2, allow_nan=False) + '\n', encoding='utf8')


def verify_models(cfg):
    response = httpx.get('http://localhost:11434/api/tags', timeout=15, trust_env=False)
    response.raise_for_status()
    models = {m['name']: m['digest'].removeprefix('sha256:') for m in response.json()['models']}
    for key in ('model', 'embedding'):
        if models.get(cfg[key]) != cfg[key + '_digest'].removeprefix('sha256:'):
            raise ValueError(f'Local {key} missing or digest mismatch')


def query(rank, corpus, q, cfg, system, seed):
    row = dict(q, seed=seed, system=system, supports_citations=True, error=None,
               retrieval={}, generation={}, abstained=False, tokens=None, **evidence('', []))
    try:
        with resources.measure() as retrieval:
            row['retrieval'] = retrieval
            ids = rank(q['question'])[:10]
            if len(set(ids)) != len(ids) or not set(ids) <= corpus.keys():
                raise ValueError('Invalid ranked IDs')
            row['ranked'] = ids
            # Keep complete passages only. Budget includes IDs and delimiters.
            kept = []
            remaining = 12000
            for pid in ids:
                size = len(f"[{pid}] {corpus[pid]['text']}\n".encode())
                if size <= remaining:
                    kept.append(pid)
                    remaining -= size
            row['context'] = kept
            row['reports'] = {k: sorted(v) for k, v in getattr(rank, 'last_reports', {}).items()}
        with resources.measure() as generation:
            row['generation'] = generation
            text, row['tokens'] = joss_backends.generate(
                q['question'], [corpus[i] for i in kept], cfg, seed)
            row.update(evidence(text, kept), ranked=ids)
            row['abstained'] = text.strip() == 'ABSTAIN'
    except (httpx.HTTPError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        # Do not persist provider payloads, which may contain confidential inputs.
        row['error'] = type(exc).__name__
    return row


def run(config, out):
    cfg, passages, questions = joss_data.load(config)
    systems = ['bm25', 'graph', 'graph_off']
    if not cfg['smoke']:
        from . import joss_msrag
        verify_models(cfg)
        systems += ['dense', 'msrag']
    out.mkdir(parents=True, exist_ok=False)
    save(out / 'passages.json', passages)
    corpus = {p['id']: p for p in passages}
    git = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=False)
    manifest = dict(config_sha256=digest(config), passages_sha256=digest(out / 'passages.json'),
                    commit=git.stdout.strip() or None, python=platform.python_version(),
                    platform=platform.platform(), cpu=platform.processor(), cores=os.cpu_count(),
                    ram_bytes=psutil.virtual_memory().total, concurrency=1, top_k=10,
                    context_bytes=12000, num_ctx=16384, num_predict=512,
                    telemetry_scope='benchmark process tree only; external model servers excluded',
                    packages={p: version(p) for p in ('numpy', 'psutil', 'PyYAML', 'rank-bm25', 'httpx')},
                    systems=systems, questions=len(questions), indexes=[],
                    **{k: v for k, v in cfg.items() if k.endswith(('_sha256', '_digest')) or k in
                       ('smoke', 'seeds', 'model', 'embedding', 'msrag_commit', 'sample_seed')})
    save(out / 'manifest.json', manifest)
    with (out / 'rows.jsonl').open('x', encoding='utf8') as log:
        for turn, seed in enumerate(cfg['seeds']):
            shared_graph = None
            for system in systems[turn:] + systems[:turn]:
                phase = 'build'
                with resources.measure() as index:
                    if system == 'msrag':
                        phase = 'load'
                        rank = joss_msrag.build(passages, cfg, seed)
                        index['disk_bytes'] = sum(p.stat().st_size for p in
                                                  (Path(cfg['msrag_root']) / 'output').rglob('*') if p.is_file())
                    elif system in ('graph', 'graph_off'):
                        if shared_graph is None:
                            shared_graph = joss_backends.build('graph', passages, cfg, seed)
                            index['build_tokens'] = shared_graph.build_tokens
                        else:
                            phase = 'reuse'
                        rank = partial(shared_graph, max_depth=2 if system == 'graph' else 0)
                    else:
                        rank = joss_backends.build(system, passages, cfg, seed)
                manifest['indexes'].append(dict(system=system, seed=seed, measurement=index, phase=phase))
                for position, q in enumerate(questions):
                    row = query(rank, corpus, q, cfg, system, seed)
                    row['position'] = position
                    log.write(json.dumps(row, allow_nan=False) + '\n')
                    log.flush()
                del rank
    manifest['rows_sha256'] = digest(out / 'rows.jsonl')
    save(out / 'manifest.json', manifest)
    return report(out)


def report(out):
    """Rebuild derived results without loading models, configs or external corpora."""
    manifest = json.loads((out / 'manifest.json').read_text(encoding='utf8'))
    for name in ('rows.jsonl', 'passages.json'):
        if manifest.get(name.split('.')[0] + '_sha256') != digest(out / name):
            raise ValueError(f'Incomplete or changed artifact: {name}')
    rows = [json.loads(line) for line in (out / 'rows.jsonl').read_text(encoding='utf8').splitlines()]
    expected = len(manifest['systems']) * len(manifest['seeds']) * manifest['questions']
    if len(rows) != expected:
        raise ValueError('Incomplete run')
    results = dict(smoke=manifest['smoke'], run_id=manifest['rows_sha256'], datasets={})
    for dataset in sorted({r['dataset'] for r in rows}):
        subset = [r for r in rows if r['dataset'] == dataset]
        table = results['datasets'][dataset] = {}
        for system in manifest['systems']:
            group = [r for r in subset if r['system'] == system]
            scores = [joss_metrics.score(r) for r in group]
            quality = {}
            for metric in scores[0]:
                values = [s[metric] for s in scores if s[metric] is not None]
                by_seed = {}
                for seed in manifest['seeds']:
                    observed = [s[metric] for r, s in zip(group, scores)
                                if r['seed'] == seed and s[metric] is not None]
                    by_seed[seed] = fmean(observed) if observed else None
                quality[metric] = dict(n=len(values), mean=fmean(values) if values else None, per_seed=by_seed)
            table[system] = dict(quality=quality, resources=resources.summarize(group),
                                 per_seed={seed: resources.summarize([r for r in group if r['seed'] == seed])
                                           for seed in manifest['seeds']})
            if system != 'graph':
                table[system]['graph_minus_system'] = joss_metrics.paired(
                    subset, 'graph', system, 'citation_f1')
    save(out / 'report.json', results)
    return sum(r['error'] is not None for r in rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['run', 'report'])
    parser.add_argument('directory', type=Path)
    parser.add_argument('--config', type=Path, default=Path(__file__).with_name('joss.yaml'))
    args = parser.parse_args()
    if args.action == 'report':
        failures = report(args.directory)
    else:
        with TemporaryDirectory() as tmp:
            os.environ.update(STUDIO_DATA_DIR=tmp, VERITASGRAPH_DB=str(Path(tmp) / 'studio.db'))
            failures = run(args.config, args.directory)
    print(f'{args.directory / "report.json"}: {failures} failed queries')
    if failures:
        raise SystemExit(1)


if __name__ == '__main__':
    main()