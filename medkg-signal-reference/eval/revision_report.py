"""Render the manuscript directly from aggregate data; no private rows required."""
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def render(report, paper):
    graphics = paper / 'graphics'
    graphics.mkdir(exist_ok=True)
    fig, axes = plt.subplots(2, 2, figsize=(7, 4.6), constrained_layout=True)
    rows, sizes, matched = [], [], []
    for col, name in enumerate(['PhysioNet', 'eICU']):
        cohort = report[name]
        sizes.append(name + ' & ' + ' & '.join(f'{n}/{d}' for n, d in cohort['splits'][0]['sizes']) + r' \\')
        ax, cal = axes[:, col]
        models = cohort['full']['models']
        for label, m in models.items():
            lo, hi = m['ci']
            f1 = cohort['splits'][0]['tuning'][label]['macro_f1']
            rows.append(f"{label} & {m['auc']:.4f} [{lo:.3f},{hi:.3f}] & {m['ap']:.3f} & {m['brier']:.3f} & {f1:.3f}" + r' \\')
        rows.insert(len(rows)-len(models), r'\midrule\multicolumn{5}{l}{\textit{' + name + r'}} \\')
        for label in ['Permuted', 'Graph', 'Interactions', 'Boosting']:
            m = models[label]
            ax.plot(m['paired'], [label, label], color='#21506b', lw=2)
            ax.plot(m['delta'], label, 'o', color='#b04823')
        ax.axvline(0, color='gray', linestyle=':')
        ax.set(title=name, xlabel='AUROC difference vs. reference')
        ax.margins(y=.18)
        cal.plot([0, 1], [0, 1], ':', color='gray')
        for label, marker in [('Reference', 'o-'), ('Graph', 'x--'), ('Boosting', '^:')]:
            cal.plot(*models[label]['calibration'], marker, label=label, markersize=4)
        cal.set(xlabel='Mean predicted risk', ylabel='Observed mortality', xlim=(0, .65), ylim=(0, .65))
        cal.legend(fontsize=7)
    for label, m in report['eICU']['matched']['models'].items():
        lo, hi = m['paired']
        delta = f"{m['delta']:+.4f} [{lo:+.3f},{hi:+.3f}]" if label != 'IVa' else '---'
        matched.append(f"{label} & {m['auc']:.4f} & {m['ap']:.3f} & {delta}" + r' \\')
    for stem, lines in [('scores', rows), ('sizes', sizes), ('matched', matched)]:
        (paper / f'_{stem}.tex').write_text('\n'.join(lines) + '\n')
    fig.savefig(graphics / 'analysis.pdf', metadata={'CreationDate': None})
    plt.close(fig)