import json
from pathlib import Path

import pytest

from eval.rag import joss
from eval.rag.contract import evidence


def test_retrieval_is_not_a_citation():
    assert evidence('uncited', ['doc_a#0'])['cited'] == []
    trace = evidence('answer [doc_a#0, doc_b#0] [doc_a#0]', ['doc_a#0'])
    assert trace['answer'] == 'answer'
    assert trace['cited'] == ['doc_a#0', 'invalid:doc_b#0']
    assert trace['resolved']['doc_b#0'] is None


def test_invalid_model_pin(monkeypatch):
    response = joss.httpx.Response(200, json={'models': [{'name': 'm', 'digest': 'other'}]},
                                   request=joss.httpx.Request('GET', 'http://localhost'))
    monkeypatch.setattr(joss.httpx, 'get', lambda *args, **kwargs: response)
    with pytest.raises(ValueError, match='digest'):
        joss.verify_models({'model': 'm', 'model_digest': 'expected'})


def test_failed_retrieval_is_not_abstention():
    row = joss.query(lambda _: ['unknown'], {}, {'question': 'q'}, {}, 'graph', 13)
    assert row['error'] == 'ValueError' and not row['abstained']
    assert joss.resources.summarize([row])['queries_per_second'] is None


def test_rebuild_and_tamper(tmp_path, monkeypatch):
    out = tmp_path / 'run'
    monkeypatch.setenv('STUDIO_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('VERITASGRAPH_DB', str(tmp_path / 'db'))
    monkeypatch.setattr(joss.joss_backends, '_post', lambda *a, **kw: pytest.fail('network'))
    assert not joss.run(Path(joss.__file__).with_name('joss.yaml'), out)
    assert len((out / 'rows.jsonl').read_text().splitlines()) == 27
    report = out / 'report.json'
    expected = report.read_bytes()
    assert json.loads(expected)['smoke']
    monkeypatch.setattr(joss.joss_backends, 'build', lambda *a: pytest.fail('reindex'))
    assert not joss.report(out)
    assert expected == report.read_bytes()
    (out / 'rows.jsonl').write_text('')
    with pytest.raises(ValueError, match='changed artifact'):
        joss.report(out)