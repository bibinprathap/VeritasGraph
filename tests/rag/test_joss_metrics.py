import pytest

from eval.rag.joss_metrics import annotations, paired, score


def run(**changes):
    return dict(id='q', system='graph', seed=13, dataset='enterprise', answerable=True,
                gold_answer='The North Sea', answer='north sea!', gold=['p', 'q', 'q'],
                ranked=['p'] * 5 + ['q'], cited=['p', 'p', 'invalid', 'other'],
                supports_citations=True, abstained=False, error=None) | changes


def test_passage_scores():
    scores = score(run())
    assert scores['em'] == scores['token_f1'] == scores['coverage'] == 1
    assert scores['recall_at_5'] == 0.5
    assert scores['recall_at_10'] == 1
    assert scores['citation_precision'] == 1 / 3
    assert scores['citation_recall'] == 0.5
    assert scores['citation_f1'] == 0.4
    assert score(run(answer='sea'))['token_f1'] == pytest.approx(2 / 3)


def test_missing_vs_unsupported():
    missing = score(run(cited=[]))
    unsupported = score(run(supports_citations=False))
    for key in ('citation_precision', 'citation_recall', 'citation_f1'):
        assert missing[key] == 0
        assert unsupported[key] is None
    assert unsupported['recall_at_10'] == 1
    empty = score(run(gold=[]))
    assert empty['citation_f1'] is empty['recall_at_5'] is None


def test_abstentions_and_failures():
    withheld = run(abstained=True, answer='', cited=[])
    s = score(withheld)
    assert s['coverage'] == s['em'] == s['token_f1'] == s['citation_f1'] == 0
    assert s['false_abstention'] == s['recall_at_10'] == 1
    assert s['correct_abstention'] is None
    unknown = dict(withheld, answerable=False, gold=[], gold_answer='')
    s = score(unknown)
    assert s['correct_abstention'] == 1
    assert s['false_abstention'] is s['em'] is s['citation_f1'] is None
    assert score(dict(unknown, abstained=False))['correct_abstention'] == 0
    failed = score(dict(unknown, error='timeout'))
    assert failed.pop('failure') == 1
    assert all(value is None for value in failed.values())


def test_bootstrap_weights_questions_not_seeds():
    rows = [run(), run(system='base', answer='wrong'), run(seed=21),
            run(system='base', seed=21), run(dataset='hotpot', answer='wrong'),
            run(dataset='hotpot', system='base'), run(seed=42),
            run(system='base', seed=42, error='timeout')]
    expected = dict(n=2, delta=-0.25, ci95=[-1, 0.5])
    assert paired(rows, 'graph', 'base', 'em') == expected
    assert paired(reversed(rows), 'graph', 'base', 'em') == expected
    assert paired(rows[:2], 'graph', 'base', 'em') == dict(n=1, delta=1, ci95=[1, 1])


def test_no_matching_scores_or_duplicate_runs():
    rows = [run(), run(system='base', supports_citations=False), run(system='base', seed=21)]
    assert paired(rows, 'graph', 'base', 'citation_f1') == dict(n=0, delta=None, ci95=None)
    with pytest.raises(ValueError, match='duplicate'):
        paired([run(), run()], 'graph', 'base', 'em')


def test_blinded_agreement_and_adjudication():
    disputed = dict(blind_id='x', claim_id=1, citation_id='p', label_a='partial',
                    label_b='unsupported', adjudicated='supported')
    other = dict(blind_id='x', claim_id=1, citation_id='q', label_a='unverifiable',
                 label_b='unverifiable')
    uncited = dict(blind_id='y', claim_id=1, citation_id=None)
    result = annotations([disputed, other, uncited])
    assert result == dict(pairs=2, supported_pairs=1, agreements=1, agreement=0.5,
                          disputes=[disputed], pair_support=0.5, claims=2,
                          sufficient_claims=1, claim_support=0.5)
    assert annotations([dict(disputed, sufficient=False)])['claim_support'] == 0
    assert annotations([uncited])['pair_support'] is None
    assert annotations([])['claim_support'] is None
    assert annotations([])['agreement'] is None
    with pytest.raises(ValueError, match='adjudication'):
        annotations([dict(disputed, adjudicated=None)])
    with pytest.raises(ValueError, match='duplicate'):
        annotations([other, other])