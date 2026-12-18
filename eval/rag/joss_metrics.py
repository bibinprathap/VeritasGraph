"""Offline JOSS metrics. None denotes an inapplicable or unavailable score."""

from collections import defaultdict
from random import Random
from statistics import fmean, quantiles

from .metrics import exact_match, token_f1


def score(row: dict) -> dict[str, float | None]:
    """Score one run. Failures contribute only to the failure rate."""
    failed = row['error'] is not None
    result: dict[str, float | None] = dict(
        failure=float(failed), coverage=None, false_abstention=None, correct_abstention=None,
        em=None, token_f1=None, recall_at_5=None, recall_at_10=None,
        citation_precision=None, citation_recall=None, citation_f1=None,
    )
    if failed:
        return result

    abstained = row['abstained']
    answered = not abstained and bool(row['answer'].strip())
    result['coverage'] = float(answered)
    if not row['answerable']:
        result['correct_abstention'] = float(abstained)
        return result

    result['false_abstention'] = float(abstained)
    result['em'] = exact_match(row['answer'], row['gold_answer']) if answered else 0.0
    result['token_f1'] = token_f1(row['answer'], row['gold_answer']) if answered else 0.0
    gold = set(row['gold'])
    if not gold:
        return result
    for k in (5, 10):
        result[f'recall_at_{k}'] = len(gold.intersection(row['ranked'][:k])) / len(gold)
    if row['supports_citations']:
        cited = set(row['cited'])  # Keep invalid IDs in the precision denominator.
        hits = len(cited & gold)
        result['citation_precision'] = hits / len(cited) if cited else 0.0
        result['citation_recall'] = hits / len(gold)
        result['citation_f1'] = 2 * hits / (len(cited) + len(gold))
    return result


def paired(rows, system: str, baseline: str, metric: str) -> dict:
    """System minus baseline; pass one dataset at a time for dataset estimates.

    Average matched seed differences within each (dataset, id), then resample
    questions with replacement. Only jointly observed scores enter a pair.
    """
    runs = defaultdict(dict)
    for row in rows:
        name = row['system']
        if name not in (system, baseline):
            continue
        key = row['dataset'], row['id'], row['seed']
        if name in runs[key]:
            raise ValueError(f'duplicate run: {key}, {name}')
        runs[key][name] = score(row)[metric]

    questions = defaultdict(list)
    for (dataset, uid, _), values in runs.items():
        left, right = values.get(system), values.get(baseline)
        if left is not None and right is not None:
            questions[dataset, uid].append(left - right)
    deltas = sorted(fmean(group) for group in questions.values())
    n = len(deltas)
    if not n:
        return dict(n=0, delta=None, ci95=None)
    rng = Random(42)
    draws = (fmean(rng.choices(deltas, k=n)) for _ in range(10_000))
    cuts = quantiles(draws, n=40, method='inclusive')
    return dict(n=n, delta=fmean(deltas), ci95=[cuts[0], cuts[-1]])


def annotations(records) -> dict:
    """Summarize one blinded review batch, one row per claim–citation pair.

    Supply blind_id (answer), claim_id, citation_id, label_a, label_b and
    adjudicated (optional on agreement). Use citation_id=None as the sole
    row for an uncited claim. Optional boolean sufficient is the adjudicated
    whole-claim verdict (e.g. joint evidence); otherwise require at least one
    fully supported pair. Agreement is raw, before adjudication.
    """
    labels = {'supported', 'partial', 'unsupported', 'unverifiable'}
    citations = defaultdict(set)
    supported_claims = set()
    verdicts = {}
    disputes = []
    pairs = supported = 0
    for row in records:
        claim = row['blind_id'], row['claim_id']
        citation = row['citation_id']
        seen = citations[claim]
        if citation in seen or (seen and (citation is None or None in seen)):
            raise ValueError(f'duplicate or conflicting citation: {claim}')
        seen.add(citation)
        if 'sufficient' in row:
            verdict = row['sufficient']
            if not isinstance(verdict, bool) or verdicts.setdefault(claim, verdict) != verdict:
                raise ValueError(f'invalid or inconsistent sufficiency: {claim}')
        if citation is None:
            if verdicts.get(claim):
                raise ValueError('uncited claim cannot have sufficient cited evidence')
            continue
        a, b = row['label_a'], row['label_b']
        final = row.get('adjudicated') or (a if a == b else None)
        if not {a, b, final} <= labels:
            raise ValueError('invalid label or missing adjudication')
        pairs += 1
        if a != b:
            disputes.append(dict(blind_id=claim[0], claim_id=claim[1], citation_id=citation,
                                 label_a=a, label_b=b, adjudicated=final))
        if final == 'supported':
            supported += 1
            supported_claims.add(claim)

    claims = len(citations)
    sufficient = sum(verdicts.get(c, c in supported_claims) for c in citations)
    agreements = pairs - len(disputes)
    return dict(pairs=pairs, supported_pairs=supported, agreements=agreements,
                agreement=agreements / pairs if pairs else None, disputes=disputes,
                pair_support=supported / pairs if pairs else None, claims=claims,
                sufficient_claims=sufficient, claim_support=sufficient / claims if claims else None)