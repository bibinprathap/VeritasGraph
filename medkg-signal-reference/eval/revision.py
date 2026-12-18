"""Revised, observed-outcome analysis. Run via run_evaluation.sh."""
import argparse
import hashlib
import json
import platform
from pathlib import Path

import numpy as np
import pandas as pd
import sklearn
from sklearn.calibration import calibration_curve
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, f1_score, roc_auc_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from revision_data import DATA, eicu, physionet

SEEDS = (42, 71, 103, 157, 211)
REPS = 2000
OUT = DATA.parent / 'results' / 'revision'
PAPER = DATA.parent.parent / 'LatexTemplate' / 'IEEE-confMedKG-Signal'


def split(y, seed):
    dev, test = train_test_split(np.arange(len(y)), test_size=.2, stratify=y, random_state=seed)
    train, val = train_test_split(dev, test_size=.25, stratify=y[dev], random_state=seed)
    if len(np.unique(np.concatenate([train, val, test]))) != len(y):
        raise ValueError('Overlapping or missing rows')
    return train, val, test


def graph_features(x, train, seed):
    """Average edge weight of each observed induced subgraph, with node-label control."""
    counts = x[train].T @ x[train]
    freq = np.diag(counts).copy()
    weights = counts / np.sqrt(np.maximum(1, np.outer(freq, freq)))
    np.fill_diagonal(weights, 0)
    perm = np.random.default_rng(seed).permutation(len(freq))
    n = x.sum(axis=1)

    def density(w):
        return ((x @ w) * x).sum(axis=1) / np.maximum(1, n * (n - 1))

    control = np.column_stack([n, x @ freq / (len(train) * np.maximum(1, n))])
    return control, density(weights), density(weights[np.ix_(perm, perm)])


def design(c, train, seed):
    control, edge, shuffled = graph_features(c.observed, train, seed)
    labs = np.column_stack([c.static, c.labs, c.observed, control])
    combined = np.column_stack([labs, c.vitals])
    base = np.column_stack([combined, c.phenotype])
    graph = np.column_stack([base, edge])
    return {'Static': c.static, 'Vitals': np.column_stack([c.static, c.vitals]),
            'Structured': labs, 'Combined': combined, 'Reference': base,
            'Permuted': np.column_stack([base, shuffled]), 'Graph': graph,
            'Interactions': np.column_stack([graph, edge[:, None] * c.phenotype]),
            'Boosting': base}


def predict(x, y, parts, tree=False):
    train, val, test = parts
    if tree:
        candidates = [HistGradientBoostingClassifier(max_leaf_nodes=k, max_iter=100,
                      learning_rate=.05, early_stopping=False, random_state=42) for k in (7, 15)]
    else:
        candidates = [make_pipeline(SimpleImputer(strategy='median', add_indicator=True,
                      keep_empty_features=True), StandardScaler(),
                      LogisticRegression(C=k, max_iter=3000)) for k in (.01, .1, 1.)]
    for model in candidates:
        model.fit(x[train], y[train])
    best = max(candidates, key=lambda m: roc_auc_score(y[val], m.decision_function(x[val])))
    scores = best.decision_function(x).reshape(-1, 1)
    # An explicit calibration fit: errors propagate, never substitute uncalibrated scores.
    cal = LogisticRegression(C=1e6, max_iter=2000).fit(scores[val], y[val])
    prob = cal.predict_proba(scores)[:, 1]
    grid = np.arange(.05, .96, .05)
    cutoff = max(grid, key=lambda t: f1_score(y[val], prob[val] >= t, average='macro'))
    return prob[test], float(cutoff), candidates.index(best)


def bootstrap(y, predictions, seed=42, reps=REPS):
    """Shared stratified bootstrap weights; average ranks for tied scores."""
    rng = np.random.default_rng(seed)
    groups = [np.flatnonzero(y == i) for i in (0, 1)]
    if min(map(len, groups)) == 0:
        raise ValueError('Both classes required for paired inference')
    weights = np.zeros((reps, len(y)), dtype=np.int32)
    for ids in groups:
        weights[:, ids] = rng.multinomial(len(ids), np.full(len(ids), 1 / len(ids)), reps)
    result = {}
    for name, p in predictions.items():
        if p.shape != y.shape or not np.isfinite(p).all():
            raise ValueError('Unaligned or missing scores')
        order = np.argsort(p)
        starts = np.r_[0, 1 + np.flatnonzero(np.diff(p[order]))]
        ranked = weights[:, order]
        neg, pos = [np.add.reduceat(ranked * (y[order] == i), starts, axis=1) for i in (0, 1)]
        pairs = pos * (np.cumsum(neg, axis=1) - .5 * neg)
        result[name] = pairs.sum(axis=1) / (len(groups[0]) * len(groups[1]))
    return result


def interval(samples):
    return np.percentile(samples, [2.5, 97.5]).tolist()


def summarize(y, preds, ref):
    draws = bootstrap(y, preds)
    auc = {k: float(roc_auc_score(y, v)) for k, v in preds.items()}
    rows = {}
    for k, p in preds.items():
        obs, est = calibration_curve(y, p, n_bins=5, strategy='quantile')
        rows[k] = dict(auc=auc[k], ci=interval(draws[k]), delta=auc[k]-auc[ref],
                       paired=interval(draws[k]-draws[ref]), ap=float(average_precision_score(y, p)),
                       brier=float(brier_score_loss(y, p)), calibration=[est.tolist(), obs.tolist()])
    return dict(n=len(y), deaths=int(y.sum()), reference=ref, models=rows)


def analyze(c, directory=None, name='cohort'):
    result = {'splits': []}
    for seed in SEEDS:
        parts = split(c.y, seed)
        train, val, test = parts
        y = c.y[test]
        preds, tuning = {}, {}
        for label, x in design(c, train, seed).items():
            p, t, choice = predict(x, c.y, parts, label == 'Boosting')
            preds[label] = p
            tuning[label] = dict(threshold=t, candidate=choice,
                                 macro_f1=float(f1_score(y, p >= t, average='macro')))
        scores = {k: float(roc_auc_score(y, v)) for k, v in preds.items()}
        result['splits'].append(dict(seed=seed, auc=scores, tuning=tuning,
                                     sizes=[[len(i), int(c.y[i].sum())] for i in parts]))
        if directory:
            table = pd.DataFrame({'record': c.ids[test], 'outcome': y, **preds})
            if c.apache is not None:
                table['IVa'] = c.apache[test]
            table.to_csv(directory / f'{name}-{seed}.csv', index=False)
        if seed == SEEDS[0]:
            result['full'] = summarize(y, preds, 'Reference')
            if c.apache is not None:
                ap = c.apache[test]
                ok = np.isfinite(ap)
                matched = {k: v[ok] for k, v in preds.items()}
                result['matched'] = summarize(y[ok], dict(matched, IVa=ap[ok]), 'IVa')
    return result


def fingerprint():
    files = list((DATA / 'physionet2012').glob('set-*/*.txt'))
    files.extend((DATA / 'physionet2012').glob('Outcomes-*.txt'))
    files.extend(DATA / 'eicu_demo' / f'{n}.csv.gz' for n in ['patient', 'lab', 'vitalPeriodic', 'apachePatientResult'])
    digest = hashlib.sha256()
    for file in sorted(files):
        digest.update(str(file.relative_to(DATA)).encode())
        digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


if __name__ == '__main__':
    from revision_report import render
    parser = argparse.ArgumentParser()
    parser.add_argument('--private-dir', type=Path, help='New restricted directory outside the repository')
    private = parser.parse_args().private_dir
    if private:
        if private.resolve().is_relative_to(DATA.parent.parent):
            parser.error('Store private predictions outside the repository')
        private.mkdir(mode=0o700, exist_ok=False)
    report = dict(python=platform.python_version(), sklearn=sklearn.__version__, numpy=np.__version__,
                  pandas=pd.__version__, bootstrap=REPS, data_sha256=fingerprint())
    for key, loader in [('PhysioNet', physionet), ('eICU', eicu)]:
        report[key] = analyze(loader(), private, key)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'summary.json').write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
    render(report, PAPER)