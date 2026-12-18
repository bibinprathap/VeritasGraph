import json
from collections import Counter

import pytest

from eval.rag.joss_review import generate, import_labels, main


def row(i, system, seed=21):
    return dict(dataset='enterprise' if i < 40 else 'hotpotqa', id=str(i),
                system=system, seed=seed, answerable=i >= 10, question=f'Question {i}?',
                raw_answer='Answer [ref] [bad]', emitted=['ref', 'bad'],
                resolved={'ref': 'p', 'bad': None}, error=None, gold_answer='secret')


def write_run(run, rows):
    (run / 'rows.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    (run / 'passages.json').write_text(json.dumps([
        dict(id='p', title='Title', text='Evidence', extra='secret')]))


def read(path):
    return json.loads(path.read_text())


def test_stratified_paired_first_seed(tmp_path):
    rows = [row(i, system, seed) for seed in (21, 13) for i in range(100)
            for system in ('one', 'two')]
    write_run(tmp_path, rows)
    out = tmp_path / 'out'
    generate(tmp_path, out)
    mapping = read(out / 'mapping.json')
    assert len(mapping) == 100
    assert {r['seed'] for r in mapping.values()} == {21}
    first, second = [{int(r['id']) for r in mapping.values() if r['system'] == name}
                     for name in ('one', 'two')]
    assert first == second
    assert Counter((i < 40, i >= 10) for i in first) == {
        (True, False): 5, (True, True): 15, (False, True): 30}
    generate(tmp_path, tmp_path / 'again')
    again = read(tmp_path / 'again' / 'mapping.json')
    assert {int(r['id']) for r in again.values()} == first
    assert mapping.keys().isdisjoint(again)


@pytest.fixture
def smoke(tmp_path):
    out = tmp_path / 'out'
    write_run(tmp_path, [row(1, 'one'),
                         row(1, 'two') | dict(raw_answer='No answer', emitted=[], resolved={}),
                         row(2, 'one'), row(2, 'two') | dict(error='private error'),
                         row(3, 'two')])
    main([str(tmp_path), str(out)])
    mapping = read(out / 'mapping.json')
    keys = {r['system']: b for b, r in mapping.items()}
    records = [dict(blind_id=keys['one'], claim_id=1, citation_id='ref',
                    label_a='supported', label_b='partial', adjudicated='supported'),
               dict(blind_id=keys['one'], claim_id=1, citation_id='bad',
                    label_a='unverifiable', label_b='unverifiable'),
               dict(blind_id=keys['one'], claim_id=2, citation_id=None),
               dict(blind_id=keys['two'])]
    return out, records


def test_smoke_blind_export_and_import(tmp_path, smoke):
    out, records = smoke
    review = read(out / 'review.json')
    assert len(review) == 2
    assert {r['blind_id'] for r in review} == read(out / 'mapping.json').keys()
    assert all(set(r) == {'blind_id', 'question', 'raw_answer', 'citations'} for r in review)
    assert next(r for r in review if r['citations'])['citations'] == [
        dict(citation_id='ref', passage=dict(id='p', title='Title', text='Evidence')),
        dict(citation_id='bad', passage=None)]
    assert not (out / 'scores.json').exists()
    labels = tmp_path / 'labels.json'
    labels.write_text(json.dumps(records))
    main([str(tmp_path), str(out), '--labels', str(labels)])
    scores = read(out / 'scores.json')
    assert scores['one']['agreement'] == scores['one']['pair_support'] == 0.5
    assert scores['one']['claims'] == 2 and scores['one']['claim_support'] == 0.5
    assert scores['two']['claims'] == 0 and scores['two']['pair_support'] is None
    assert read(out / 'review.json') == review


@pytest.mark.parametrize('change', [
    lambda r: r.pop(), lambda r: r.pop(1), lambda r: r.append(r[0]),
    lambda r: r[0].update(blind_id='unknown'), lambda r: r[0].update(citation_id='p'),
    lambda r: r[0].pop('adjudicated'), lambda r: r[0].pop('label_b'),
    lambda r: r[0].update(label_a='invalid'), lambda r: r[2].pop('citation_id'),
])
def test_invalid_labels(tmp_path, smoke, change):
    out, records = smoke
    change(records)
    labels = tmp_path / 'labels.json'
    labels.write_text(json.dumps(records))
    with pytest.raises(ValueError):
        import_labels(tmp_path, out, labels)
    assert not (out / 'scores.json').exists()


def test_stale_mapping(tmp_path, smoke):
    out, records = smoke
    labels = tmp_path / 'labels.json'
    labels.write_text(json.dumps(records))
    mapping = read(out / 'mapping.json')
    mapping[records[0]['blind_id']]['system'] = 'other'
    (out / 'mapping.json').write_text(json.dumps(mapping))
    with pytest.raises(ValueError, match='mapping'):
        import_labels(tmp_path, out, labels)