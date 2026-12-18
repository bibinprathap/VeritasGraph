import hashlib
import json
import sys
from pathlib import Path

import pytest
import yaml

from eval.rag import joss_data

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / 'eval/rag/joss.yaml'


def test_offline(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg, passages, questions = joss_data.load(CONFIG)
    assert cfg['smoke'] is True
    assert {q['answerable'] for q in questions} == {True, False}
    assert set(questions[0]['gold']) <= {p['id'] for p in passages}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    policy = json.loads((ROOT / 'examples/joss/benchmark.json').read_text())
    policy['questions'] = [dict(policy['questions'][0 if i < 75 else 2], id=f'p{i}',
                                question=f'Policy {i}?') for i in range(100)]
    rows = [dict(_id=str(i), question=f'Fact {i}?', answer='yes',
                 context=[['A', ['One.', 'Two.']], ['B', ['Three.']], ['Other', ['Four.']]],
                 supporting_facts=[['A', 0], ['A', 1], ['B', 0]]) for i in range(202)]
    Path('hp').write_text(json.dumps(rows))
    Path('policy').write_text(json.dumps(policy))
    Path('dev').write_text(json.dumps([dict(id='0', question='  FACT   1?')]))
    Path('lock').write_text('PyYAML==6.0.2')
    argv = ['prep', '--hotpot', 'hp', '--policy', 'policy', '--dev', 'dev', '--seed', '13', '--out']
    monkeypatch.setattr(sys, 'argv', argv + ['data'])
    joss_data._main()
    cfg = dict(smoke=False, seeds=[13, 21, 42], model='test:g', embedding='test:e',
               msrag_commit=digest(b'test')[:40], model_digest='sha256:' + digest(b'g'),
               embedding_digest=digest(b'e'), sample_seed=13, data='data', lock='lock', dev='dev',
               hotpot='hp', policy='policy')
    for key in ('data', 'lock', 'dev', 'policy', 'hotpot'):
        cfg[key + '_sha256'] = digest(Path(cfg[key]).read_bytes())
    return cfg


def read(cfg):
    path = Path('config.yaml')
    path.write_text(yaml.safe_dump(cfg))
    return joss_data.load(path)


def test_full(prepared, monkeypatch):
    _, passages, questions = read(prepared)
    assert len(questions) == 300 and len(passages) == 6
    assert sum(not q['answerable'] for q in questions) == 25
    assert {q['id'] for q in questions if q['dataset'] == 'hotpotqa'} == {str(i) for i in range(2, 202)}
    titles = {p['id']: p['title'] for p in passages}
    assert [titles[i] for i in questions[-1]['gold']] == ['A', 'B']
    assert questions[-1]['supporting_facts'] == [['A', 0], ['A', 1], ['B', 0]]
    assert next(p for p in passages if p['title'] == 'A')['sentence_offsets'] == [[0, 4], [5, 9]]
    monkeypatch.setattr(sys, 'argv', sys.argv[:-1] + ['again'])
    joss_data._main()
    assert Path('again').read_bytes() == Path('data').read_bytes()
    assert read(dict(prepared, seeds=[1, 2, 3]))[2] == questions


def test_sentence_mapping():
    passages = {}
    sentences = ['  É.', '', ' É. ']
    row = dict(_id='q', question='Which?', answer='É.', context=[['A', sentences]],
               supporting_facts=[['A', 2]])
    q = joss_data._convert(row, passages)
    passage = passages[q['gold'][0]]
    assert passage['sentences'] == sentences
    assert passage['sentence_offsets'] == [[0, 2], [2, 2], [4, 6]]
    assert [passage['text'][a:b] for a, b in passage['sentence_offsets']] == ['É.', '', 'É.']
    with pytest.raises(ValueError, match='ambiguous sentence mapping'):
        joss_data._convert(dict(row, context=[['A', ['É.  É.']]]), passages)


@pytest.mark.parametrize('key,value', [
    ('model', 'llama3'), ('embedding', 'localhost:11434/team/embed'), ('embedding', 'embed:latest'),
    ('msrag_commit', 'PINNED_COMMIT_SHA'), ('model_digest', '0' * 64),
    ('embedding_digest', 'latest'), ('model', 'offline'), ('smoke', 'false'),
    ('seeds', [1, 1, 2]), ('sample_seed', 14),
    *((key + '_sha256', digest(b'wrong')) for key in ('data', 'dev', 'policy', 'hotpot', 'lock')),
])
def test_bad_pin(prepared, key, value):
    prepared[key] = value
    with pytest.raises(ValueError):
        read(prepared)


@pytest.mark.parametrize('change', [
    lambda qs: qs.pop(), lambda qs: qs.pop(0),
    lambda qs: qs[0].update(id='0'), lambda qs: qs[0].update(question='Fact 1?'),
    lambda qs: qs[0].update(gold=['doc_missing#0']), lambda qs: qs[0].pop('answerable'),
    lambda qs: qs[0].update(answerable=False, gold=[], gold_answer=''),
    lambda qs: qs[0].update(gold_answer=''), lambda qs: qs[0].update(id=qs[1]['id']),
])
def test_bad_split_or_labels(prepared, change):
    path = Path('data')
    data = json.loads(path.read_text())
    change(data['questions'])
    path.write_text(json.dumps(data))
    prepared['data_sha256'] = digest(path.read_bytes())
    with pytest.raises(ValueError):
        read(prepared)