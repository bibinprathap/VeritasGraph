"""Microsoft GraphRAG 2.7 local-search adapter for the frozen JOSS corpus.

Setup (Linux, Python 3.12): clone https://github.com/microsoft/graphrag into
an absolute msrag_repo, checkout --detach the reviewed 40-hex msrag_commit
(target: fdb7e3835badc483f50605db476d8636aeea7156), then in that clean checkout
run `uv sync --frozen --no-dev` and `.venv/bin/graphrag init --root /abs/project`.
Use a new, separate absolute msrag_root (/abs/project). Configure its .env and
settings.yaml for the pinned model and embedding endpoints (literal model names,
default model IDs, text input, per-document chunks, file output, default LanceDB).
Install pandas, pyarrow and PyYAML in the benchmark environment. Add those three
msrag_* keys to the full JOSS YAML. From the benchmark repo run once:

    python -m eval.rag.joss_msrag full.yaml

This writes one UTF-8 <passage ID>.txt per passage, runs upstream index, then
seals settings, prompts, inputs and output hashes. Start fresh to reindex; keep
the project immutable except logs/cache. Checksums detect drift, not authorship.
Use `rank = build(passages, cfg, seed)` then `rank(question: str) -> list[str]`.
Each query runs the actual non-streaming `query --method local` CLI handler
(level 2) in the checkout venv: stdout alone lacks structured context. Discard
its generated answer; return first occurrences in Sources order for shared
generation. `rank.report_mapping` maps community IDs to original passage IDs;
`rank.last_reports` records selected reports, never extra ranked evidence.
Seed controls Python RNG, not remote inference or the already-built index.

Tests: offline Parquet/CLI boundary, rank and provenance, stale/ambiguous data,
checkout and failure handling. Set JOSS_MSRAG_CONFIG to a prepared full YAML
to run the optional real local-search test (invokes configured providers).
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

if __package__:
    import yaml

    from .joss_data import _pin, _require, _text, load


def _worker(repo: Path) -> None:
    # -I excludes both the project cwd and the benchmark's own graphrag tree.
    sys.path.insert(0, str(repo))
    request = json.load(sys.stdin)
    with redirect_stdout(sys.stderr):
        from graphrag.cli import query

        if Path(query.__file__).resolve() != repo / 'graphrag/cli/query.py':
            raise RuntimeError('GraphRAG imported outside pinned checkout')
        random.seed(request['seed'])
        _, context = query.run_local_search(
            config_filepath=Path.cwd() / 'settings.yaml', data_dir=None,
            root_dir=Path.cwd(), community_level=2, response_type='multiple paragraphs',
            streaming=False, query=request['question'], verbose=False,
        )
        if not isinstance(context, dict) or not context.keys() & {'sources', 'reports', 'entities', 'relationships'}:
            raise ValueError('Missing GraphRAG local context')
        records = {key: context[key].to_dict(orient='records') if key in context else []
                   for key in ('sources', 'reports')}
    print(json.dumps(records))


def _checkout(repo, commit):
    def git(*args):
        return subprocess.check_output(['git', '-C', repo, *args], text=True).strip()

    _require(git('rev-parse', '--show-toplevel') == str(repo)
             and git('rev-parse', 'HEAD') == commit, 'Wrong msrag_repo or msrag_commit')
    _require(not git('status', '--porcelain', '--untracked-files=all'), 'Dirty msrag_repo')


def _project(passages, cfg):
    commit = _pin(cfg, 'msrag_commit', 40)
    root, repo = (Path(cfg[key]) for key in ('msrag_root', 'msrag_repo'))
    for path in (root, repo):
        _require(path.is_absolute() and path.is_dir() and path == path.resolve(),
                 'Expected canonical absolute GraphRAG directories')
    _require(not root.is_relative_to(repo) and not repo.is_relative_to(root),
             'GraphRAG project must be isolated')
    _checkout(repo, commit)
    _require((repo / '.venv/bin/python').is_file(), 'Missing upstream .venv')
    for name in ('settings.yaml', 'input', 'output', 'cache', 'logs', 'prompts', 'joss-index.json'):
        _require(not (root / name).is_symlink(), 'External project path')
    settings = yaml.safe_load((root / 'settings.yaml').read_text(encoding='utf-8'))
    store = settings['vector_store']['default_vector_store']
    _require(not settings.get('outputs') and settings['input']['file_type'] == 'text'
             and settings['input']['storage']['base_dir'] == 'input'
             and settings['input']['storage']['type'] == 'file'
             and settings['chunks']['group_by_columns'] == ['id']
             and settings['output']['type'] == 'file' and settings['output']['base_dir'] == 'output'
             and list(settings['vector_store']) == ['default_vector_store']
             and store['type'] == 'lancedb' and store['db_uri'] == 'output/lancedb',
             'Expected isolated single-index GraphRAG defaults')
    for section, folder in [('cache', 'cache'), ('reporting', 'logs')]:
        storage = settings.get(section, {})
        _require(storage.get('type', 'file') == 'file' and storage.get('base_dir', folder) == folder,
                 f'Expected project-local {section}')
    for key, model in [('default_chat_model', 'model'), ('default_embedding_model', 'embedding')]:
        field = key.removeprefix('default_') + '_id'
        _require(settings.get('local_search', {}).get(field, key) == key, 'Wrong local model ID')
        if model in cfg:
            _require(settings['models'][key]['model'] == cfg[model], f'Wrong {model}')
    inputs = {}
    for passage in passages:
        pid = _text(passage, 'id')
        _require(re.fullmatch(r'doc_[\w-]+#0', pid, re.ASCII) and pid not in inputs,
                 'Invalid or duplicate passage ID')
        inputs[pid] = _text(passage, 'text')
    _require(inputs, 'Missing passages')
    return root, repo, commit, inputs


def _snapshot(root):
    settings = root / 'settings.yaml'
    _require(not settings.is_symlink(), 'External settings')
    files = [settings]
    for name in ('input', 'prompts', 'output'):
        folder = root / name
        _require(not folder.is_symlink(), 'External project directory')
        for path in folder.rglob('*'):
            _require(not path.is_symlink(), 'External project file')
            if path.is_file():
                files.append(path)
    snapshot = {}
    for path in files:
        stat = path.stat()
        snapshot[path] = stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
    return snapshot


def _manifest(root, commit, passages, files, cfg):
    hashes = {}
    for path in files:
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
        hashes[str(path.relative_to(root))] = digest.hexdigest()
    corpus = json.dumps(passages, sort_keys=True).encode()
    pins = {key: cfg.get(key) for key in ('model_digest', 'embedding_digest', 'lock_sha256')}
    return dict(commit=commit, corpus=hashlib.sha256(corpus).hexdigest(), files=hashes, pins=pins)


def _mapping(root, inputs):
    import pandas as pd

    def table(name):
        return pd.read_parquet(root / 'output' / f'{name}.parquet')

    docs = {}
    for doc in table('documents').itertuples():
        pid = doc.title.removesuffix('.txt')
        _require(doc.title == pid + '.txt' and pid in inputs and doc.text == inputs[pid]
                 and doc.id not in docs, 'Stale or unknown GraphRAG document')
        docs[doc.id] = pid
    _require(len(docs) == len(inputs) and set(docs.values()) == inputs.keys(),
             'Incomplete GraphRAG corpus')
    sources, units = {}, {}
    for unit in table('text_units').itertuples():
        # 2.7 read_text_units uses the DataFrame index, NOT human_readable_id.
        short = str(unit.Index)
        _require(len(unit.document_ids) == 1 and unit.document_ids[0] in docs
                 and unit.id not in units and short not in sources, 'Unmappable text unit')
        pid = docs[unit.document_ids[0]]
        _require(unit.text and unit.text in inputs[pid], 'Stale text unit')
        units[unit.id] = pid
        sources[short] = pid, unit.text
    _require(set(units.values()) == inputs.keys(), 'Missing text units')
    communities = {}
    for row in table('communities').itertuples():
        key = str(row.community)
        _require(key not in communities and len(row.text_unit_ids)
                 and all(uid in units for uid in row.text_unit_ids), 'Unmappable community')
        communities[key] = list(dict.fromkeys(units[uid] for uid in row.text_unit_ids))
    reports = {}
    for row in table('community_reports').itertuples():
        key = str(row.community)
        _require(key in communities and key not in reports, 'Unmappable report')
        reports[key] = communities[key]
    return sources, reports


def _prepare(passages, cfg):
    root, repo, commit, inputs = _project(passages, cfg)
    folder = root / 'input'
    folder.mkdir(exist_ok=True)
    _require(not folder.is_symlink() and not any(folder.iterdir())
             and not (root / 'joss-index.json').exists(), 'Expected fresh project')
    for name in ('output', 'cache'):
        path = root / name
        _require(not path.is_symlink() and not (path.exists() and any(path.iterdir())),
                 'Expected fresh project')
    for pid, text in inputs.items():
        (folder / f'{pid}.txt').write_bytes(text.encode())
    subprocess.run([repo / '.venv/bin/python', '-IB', '-c',
                    'import sys; sys.path.insert(0, sys.argv.pop(1)); '
                    'from graphrag.cli.main import app; app(prog_name="graphrag")',
                    repo, 'index', '--root', root], cwd=root, check=True)
    _checkout(repo, commit)
    _mapping(root, inputs)
    seal = _manifest(root, commit, passages, _snapshot(root), cfg)
    (root / 'joss-index.json').write_text(json.dumps(seal, sort_keys=True), encoding='utf-8')


class _Ranker:
    def __init__(self, root, repo, commit, seed, files, sources, reports):
        self.root, self.repo, self.commit, self.seed = root, repo, commit, seed
        self.files, self.sources, self.report_mapping = files, sources, reports
        self.last_reports = {}

    def __call__(self, question: str) -> list[str]:
        self.last_reports = {}
        _require(isinstance(question, str) and question.strip(), 'Invalid question')
        _checkout(self.repo, self.commit)
        _require(self.files == _snapshot(self.root), 'Stale GraphRAG project')
        result = subprocess.run(
            [self.repo / '.venv/bin/python', '-IB', Path(__file__).resolve(), self.repo],
            cwd=self.root, input=json.dumps(dict(question=question, seed=self.seed)),
            text=True, stdout=subprocess.PIPE, check=True,
        )
        context = json.loads(result.stdout)
        ranked = {}
        for row in context['sources']:
            key = str(row['id'])
            _require(key in self.sources and self.sources[key][1] == row['text']
                     and row.get('in_context', True) is True, 'Unmappable local source')
            ranked[self.sources[key][0]] = None
        selected = {}
        for row in context['reports']:
            key = str(row['id'])
            _require(key in self.report_mapping and row.get('in_context', True) is True,
                     'Unmappable local report')
            selected[key] = self.report_mapping[key]
        self.last_reports = selected
        return list(ranked)


def build(passages: list[dict], cfg: dict, seed: int) -> _Ranker:
    """Validate the prepared project once and return a callable passage ranker."""
    root, repo, commit, inputs = _project(passages, cfg)
    files = _snapshot(root)
    seal = json.loads((root / 'joss-index.json').read_text(encoding='utf-8'))
    _require(seal == _manifest(root, commit, passages, files, cfg), 'Stale GraphRAG index')
    return _Ranker(root, repo, commit, seed, files, *_mapping(root, inputs))


if __name__ == '__main__':
    if __package__:
        config, corpus, _ = load(Path(sys.argv[1]))
        _prepare(corpus, config)
    else:
        _worker(Path(sys.argv[1]))