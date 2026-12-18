import pytest

from eval.rag import experiment as x
from eval.rag.sncs_control import bind, pack, references, render


def test_budget_includes_wrapper_and_bos():
    exact = len(render('Q', ['[a] title\n\n'])) + 1
    assert pack('Q', {'a': 'title'}, len, exact)[1:] == (exact, ['a'], [])
    assert pack('Q', {'a': 'title'}, len, exact - 1)[2:] == ([], ['a'])
    with pytest.raises(ValueError):
        pack('Q', {}, len, 1)


def test_skip_whole_oversized_source_and_keep_question():
    prompt, _, kept, dropped = pack('Test?', {'a': 'x' * 2000, 'b': 'short'}, len, 600)
    assert kept == ['b'] and dropped == ['a']
    assert '[a]' not in prompt and '[b] short' in prompt and 'Test?' in prompt
    assert pack('Q', {}, len)[2:] == ([], [])


def test_distinct_reference_categories():
    refs = references('[doc_a#0, doc_a#0] [doc_b#0] [doc_x]', ['doc_a#0'], ['doc_b#0'])
    assert refs == {'valid': ['doc_a#0'], 'removed': ['doc_b#0'], 'unknown': ['doc_x']}
    assert not any(references('INSUFFICIENT', [], []).values())


def test_reject_incompatible_resume(tmp_path):
    bind(tmp_path, {'model': 'A'})
    bind(tmp_path, {'model': 'A'})
    with pytest.raises(ValueError, match='fingerprint'):
        bind(tmp_path, {'model': 'B'})


def test_false_success_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(x, 'WORK', tmp_path)
    x._mark_stage_done('index', 'behindthetech', 'veritasgraph')
    with pytest.raises(ValueError, match='Invalid completed graph'):
        x.index_veritasgraph('behindthetech')