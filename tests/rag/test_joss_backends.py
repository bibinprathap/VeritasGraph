import json
from pathlib import Path

import httpx
import pytest

from eval.rag.joss_backends import build, generate

DATA = json.loads((Path(__file__).resolve().parents[2] / 'examples/joss/benchmark.json').read_text())
PASSAGES = DATA['passages']
ORBIT, LEAVE, PARKING = [q['question'] for q in DATA['questions']]
SMOKE = {'smoke': True}
FULL = {'smoke': False, 'model': 'chat:test', 'embedding': 'embed:test'}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail('Unexpected HTTP request')

    monkeypatch.setattr(httpx, 'post', unexpected)


@pytest.mark.parametrize('system', ['bm25', 'graph', 'graph_off'])
def test_smoke(system):
    rank = build(system, PASSAGES, SMOKE, 13)
    assert rank(LEAVE)[0] == 'doc_leave#0'
    assert rank(ORBIT) == rank(ORBIT)
    if system == 'bm25':
        assert set(rank(ORBIT)[:2]) == {'doc_orbit#0', 'doc_cedar#0'}
    else:
        expected = ['doc_orbit#0', 'doc_cedar#0'] if system == 'graph' else ['doc_orbit#0']
        assert rank('Orbit') == expected
        assert rank(PARKING) == []


def test_smoke_generation_requires_actual_text():
    assert generate(ORBIT, PASSAGES, SMOKE, 13) == ('Riverton [doc_orbit#0] [doc_cedar#0]', None)
    assert generate(LEAVE, PASSAGES, SMOKE, 13) == ('the team lead [doc_leave#0]', None)
    for evidence in ([], PASSAGES[:1], PASSAGES[1:], [dict(PASSAGES[1], text='unrelated'), PASSAGES[0]]):
        assert generate(ORBIT, evidence, SMOKE, 13) == ('ABSTAIN', None)
    assert generate(PARKING, PASSAGES, SMOKE, 13) == ('ABSTAIN', None)
    assert generate(LEAVE, [], FULL, 13) == ('ABSTAIN', None)


def test_unsupported_modes():
    for system in ('dense', 'missing'):
        with pytest.raises(ValueError, match='Unsupported'):
            build(system, PASSAGES, SMOKE, 13)


def test_dense_cosine_and_stable_ties(monkeypatch):
    def post(url, *, json, **kwargs):
        assert url == 'http://localhost:11434/api/embed'
        assert json['model'] == FULL['embedding']
        if json['input'] == [LEAVE]:
            vectors = [[1, 0]]
        else:
            assert json['input'] == [p['text'] for p in PASSAGES]
            vectors = [[4, 4], [2, 2], [1, 0]]
        return httpx.Response(200, request=httpx.Request('POST', url), json={'embeddings': vectors})

    monkeypatch.setattr(httpx, 'post', post)
    rank = build('dense', PASSAGES, FULL, 13)
    assert rank(LEAVE) == ['doc_leave#0', 'doc_orbit#0', 'doc_cedar#0']


def test_live_contract_and_id_roundtrip(monkeypatch):
    passages = [dict(p, id=pid) for p, pid in zip(PASSAGES, ['doc_a-b#0', 'doc_a_b#0'])]
    extraction = json.dumps({'entities': [{'name': 'Cedar Lab'}], 'relationships': []})

    def post(url, *, json, **kwargs):
        assert url == 'http://localhost:11434/api/chat'
        assert json['model'] == FULL['model']
        assert json['options']['seed'] == 21
        prompt = json['messages'][-1]['content']
        if json.get('format') == 'json':
            assert prompt in [p['text'] for p in passages]
            content = extraction
        else:
            assert ORBIT in prompt and passages[0]['text'] in prompt
            assert passages[1]['text'] not in prompt and 'Riverton' not in prompt
            content = ' ABSTAIN\n'
        return httpx.Response(200, request=httpx.Request('POST', url),
                              json={'message': {'content': content}, 'eval_count': 3})

    monkeypatch.setattr(httpx, 'post', post)
    rank = build('graph', passages, FULL, 21)
    assert rank('Cedar Lab') == ['doc_a-b#0', 'doc_a_b#0']
    assert generate(ORBIT, passages[:1], FULL, 21) == ('ABSTAIN', 3)


def test_backend_errors_propagate(monkeypatch):
    def failed(url, **kwargs):
        return httpx.Response(503, request=httpx.Request('POST', url))

    monkeypatch.setattr(httpx, 'post', failed)
    for system in ('dense', 'graph', 'graph_off'):
        with pytest.raises(httpx.HTTPStatusError):
            build(system, PASSAGES, FULL, 13)
    with pytest.raises(httpx.HTTPStatusError):
        generate(LEAVE, PASSAGES, FULL, 13)