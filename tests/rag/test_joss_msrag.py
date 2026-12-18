"""Offline contract tests plus an opt-in prepared Microsoft GraphRAG run."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from eval.rag import joss_msrag as ms


@pytest.fixture
def project(tmp_path, monkeypatch):
    pd = pytest.importorskip('pandas')
    pytest.importorskip('pyarrow')
    repo, root = tmp_path / 'checkout', tmp_path / 'isolated project'
    cli = repo / 'graphrag/cli'
    cli.mkdir(parents=True)
    (cli.parent / '__init__.py').touch()
    (cli / '__init__.py').touch()
    # A subprocess test double only: exercise the actual adapter's interpreter,
    # module selection, DataFrame serialization and CLI arguments without an LLM.
    (cli / 'query.py').write_text('''
from pathlib import Path
import pandas as pd

def run_local_search(*, root_dir, config_filepath, data_dir, community_level,
                     response_type, streaming, query, verbose):
    assert root_dir == Path.cwd() and config_filepath == root_dir / 'settings.yaml'
    assert data_dir is None and community_level == 2 and not streaming
    assert query == 'Where?\\n--root elsewhere'
    print('Generated answer cites doc_a#0 first')
    return 'ignore', {'sources': pd.DataFrame([
        {'id': '8', 'text': 'second'}, {'id': '4', 'text': 'first'},
        {'id': '6', 'text': 'part'}]), 'reports': pd.DataFrame([{'id': '7'}])}
''')
    (repo / '.venv').symlink_to(sys.prefix, target_is_directory=True)
    (repo / '.gitignore').write_text('.venv/\n')

    def git(*args):
        return subprocess.check_output(['git', *args], cwd=repo, text=True).strip()

    git('init', '-q')
    git('add', '.')
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.org',
        'commit', '-qm', 'CLI contract')
    cfg = dict(msrag_commit=git('rev-parse', 'HEAD'), msrag_repo=str(repo), msrag_root=str(root))
    root.mkdir()
    settings = dict(input=dict(file_type='text', storage=dict(type='file', base_dir='input')),
                    chunks=dict(group_by_columns=['id']), output=dict(type='file', base_dir='output'),
                    vector_store=dict(default_vector_store=dict(type='lancedb', db_uri='output/lancedb')))
    (root / 'settings.yaml').write_text(yaml.safe_dump(settings))
    passages = [dict(id='doc_a#0', text='first', title='Same'),
                dict(id='doc_b#0', text='second part', title='Same')]
    out = root / 'output'
    run = subprocess.run

    def index(args, **kwargs):
        if 'index' not in args:
            return run(args, **kwargs)
        assert kwargs['cwd'] == root and args[-3:] == ['index', '--root', root]
        out.mkdir()
        pd.DataFrame([dict(id=str(i), title=p['id'] + '.txt',
                           text=(root / 'input' / (p['id'] + '.txt')).read_text())
                      for i, p in enumerate(passages)]).to_parquet(out / 'documents.parquet')
        pd.DataFrame(dict(id=['a', 'b', 'c'], text=['first', 'second', 'part'],
                          document_ids=[['0'], ['1'], ['1']], human_readable_id=[8, 6, 4]),
                     index=[4, 8, 6]).to_parquet(out / 'text_units.parquet')
        pd.DataFrame([dict(community=7, text_unit_ids=['a', 'c', 'b'])]).to_parquet(
            out / 'communities.parquet')
        pd.DataFrame([dict(community=7)]).to_parquet(out / 'community_reports.parquet')

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, 'run', index)
        ms._prepare(passages, cfg)
    return passages, cfg, root, repo


def test_ranked_sources_not_generated_answer(project):
    passages, cfg, *_ = project
    rank = ms.build(passages, cfg, 13)
    assert rank('Where?\n--root elsewhere') == ['doc_b#0', 'doc_a#0']
    assert rank.last_reports == rank.report_mapping == {'7': ['doc_a#0', 'doc_b#0']}
    with pytest.raises(subprocess.CalledProcessError):
        rank('CLI failure')
    assert rank.last_reports == {}


def test_pins_and_isolation(project):
    passages, cfg, root, repo = project
    for invalid in [dict(msrag_commit='offline'), dict(msrag_commit='ab' * 20),
                    dict(msrag_root='.'), dict(msrag_repo='.'), dict(msrag_root=str(repo))]:
        with pytest.raises(ValueError):
            ms.build(passages, cfg | invalid, 13)
    with pytest.raises(ValueError, match='fresh'):
        ms._prepare(passages, cfg)
    (repo / 'graphrag/cli/query.py').write_text('changed')
    with pytest.raises(ValueError, match='Dirty'):
        ms.build(passages, cfg, 13)


def test_reject_drift_before_and_after_build(project):
    passages, cfg, root, _ = project
    rank = ms.build(passages, cfg, 13)
    with pytest.raises(ValueError, match='duplicate'):
        ms.build(passages * 2, cfg, 13)
    with pytest.raises(ValueError, match='Stale'):
        ms.build([passages[0] | {'text': 'new'}, passages[1]], cfg, 13)
    (root / 'output/text_units.parquet').write_bytes(b'changed')
    with pytest.raises(ValueError, match='Stale'):
        rank('Where?')
    with pytest.raises(ValueError, match='Stale'):
        ms.build(passages, cfg, 13)


def test_ambiguous_lineage(project):
    import pandas as pd

    passages, _, root, _ = project
    path = root / 'output/text_units.parquet'
    units = pd.read_parquet(path)
    units['document_ids'] = [['0', '1'], ['1'], ['1']]
    units.to_parquet(path)
    with pytest.raises(ValueError, match='Unmappable text unit'):
        ms._mapping(root, {p['id']: p['text'] for p in passages})


@pytest.mark.parametrize('sources,reports', [([dict(id='9', text='first')], []),
                                             ([dict(id='4', text='wrong')], []),
                                             ([], [dict(id='99')])])
def test_unknown_context_is_not_a_fallback(project, monkeypatch, sources, reports):
    passages, cfg, *_ = project
    rank = ms.build(passages, cfg, 42)
    monkeypatch.setattr(ms, '_checkout', lambda *_: None)
    result = subprocess.CompletedProcess([], 0, stdout=json.dumps(dict(sources=sources, reports=reports)))
    monkeypatch.setattr(subprocess, 'run', lambda *args, **kwargs: result)
    with pytest.raises(ValueError, match='Unmappable'):
        rank('Which?')


@pytest.mark.skipif(not os.getenv('JOSS_MSRAG_CONFIG'), reason='needs prepared upstream project')
def test_real_local_search():
    cfg, passages, questions = ms.load(Path(os.environ['JOSS_MSRAG_CONFIG']))
    rank = ms.build(passages, cfg, cfg['seeds'][0])
    result = rank(questions[0]['question'])
    assert result and result == list(dict.fromkeys(result))
    assert set(result) <= {p['id'] for p in passages}