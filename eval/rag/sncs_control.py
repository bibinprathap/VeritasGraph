"""Controlled, source-only generation over frozen HotpotQA retrieval lists."""
import argparse
import hashlib
import json
import re
import time
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path

import numpy as np
import tiktoken

from . import experiment as x
from .sncs_evidence import ARCHIVE, INDEX, REPORT, digest, freeze, keyed, write

ARMS = ('naive', 'veritasgraph', 'veritasgraph_dense')
WINDOW = 12288
OUTPUT = 512
SYSTEM = ('Use only the supplied sources. Answer with a short phrase, then cite each '
          'supporting source in square brackets using its exact identifier. '
          'If evidence is insufficient, reply INSUFFICIENT.')


def tokenizer(info):
    # Invert GGUF's GPT-2 byte-to-unicode alphabet; Llama 3 token IDs are BPE ranks.
    if info['tokenizer.ggml.pre'] != 'llama-bpe':
        raise ValueError('Expected Llama 3 BPE')
    visible = [*range(33, 127), *range(161, 173), *range(174, 256)]
    inverse = {chr(i): i for i in visible}
    inverse.update({chr(256 + j): i for j, i in enumerate(i for i in range(256) if i not in visible)})
    vocab = info['tokenizer.ggml.tokens']
    split = vocab.index('<|begin_of_text|>')
    enc = tiktoken.Encoding(
        name='llama3-sncs',
        pat_str=r"(?i:'s|'t|'re|'ve|'m|'ll|'d)|[^\r\n\p{L}\p{N}]?\p{L}+|\p{N}{1,3}| ?[^\s\p{L}\p{N}]+[\r\n]*|\s*[\r\n]+|\s+(?!\S)|\s+",
        mergeable_ranks={bytes(inverse[c] for c in s): i for i, s in enumerate(vocab[:split])},
        special_tokens={s: i for i, s in enumerate(vocab[split:], split)})

    @lru_cache(maxsize=4000)
    def count(text):
        return len(enc.encode(text, allowed_special='all'))
    return count


def render(question, blocks):
    def header(role):
        return f'<|start_header_id|>{role}<|end_header_id|>\n\n'
    return (header('system') + SYSTEM + '<|eot_id|>' + header('user') +
            'Sources:\n' + ''.join(blocks) + 'Question: ' + question + '<|eot_id|>' + header('assistant'))


def pack(question, sources, count, limit=WINDOW - OUTPUT):
    blocks, kept, dropped = [], [], []
    used = count(render(question, [])) + 1  # server inserts BOS
    if used > limit:
        raise ValueError('Question exceeds input budget')
    for sid, text in sources.items():
        block = f'[{sid}] {text}\n\n'
        n = count(block)
        if used + n <= limit:
            kept.append(sid)
            blocks.append(block)
            used += n
        else:
            dropped.append(sid)
    prompt = render(question, blocks)
    total = count(prompt) + 1
    if total > limit:
        raise ValueError('Rendered prompt exceeds input budget')
    return prompt, total, kept, dropped


def references(answer, kept, dropped):
    ids = set(re.findall(r'\bdoc_[\w-]+(?:#\w+)?', answer))
    return dict(valid=sorted(ids.intersection(kept)), removed=sorted(ids.intersection(dropped)),
                unknown=sorted(ids.difference(kept, dropped)))


def generate(prompt, expected):
    start = time.monotonic()
    response = x._client.post(x.OLLAMA + '/api/generate', json={
        'model': x.GEN_MODEL, 'raw': True, 'prompt': prompt, 'stream': False,
        'options': {'num_ctx': WINDOW, 'num_predict': OUTPUT, 'temperature': 0, 'seed': 42}})
    response.raise_for_status()
    data = response.json()
    if data.get('prompt_eval_count') != expected:
        raise ValueError(f"Token discrepancy: expected {expected}, server {data.get('prompt_eval_count')}")
    return dict(answer=data['response'], elapsed=time.monotonic() - start,
                tokens=data['eval_count'], stop=data.get('done_reason'), observed=expected)


def bind(folder, manifest):
    path = folder / 'manifest.json'
    if path.exists():
        if json.loads(path.read_text()) != manifest:
            raise ValueError('Run fingerprint changed; use a new run ID')
    elif folder.exists() and any(folder.iterdir()):
        raise ValueError('Unidentified cache')
    else:
        write(path, manifest)


def setup(run):
    if not re.fullmatch('[A-Za-z0-9_-]+', run):
        raise ValueError('Invalid run ID')
    freeze()
    show = x._client.post(x.OLLAMA + '/api/show', json={'model': x.GEN_MODEL, 'verbose': True})
    show.raise_for_status()
    tags = x._client.get(x.OLLAMA + '/api/tags').json()['models']
    folder = x.ROOT / 'data/sncs-runs' / run
    manifest = dict(model=next(m['digest'] for m in tags if m['name'] == x.GEN_MODEL + ':latest'),
                    server=x._client.get(x.OLLAMA + '/api/version').json(), endpoint=x.OLLAMA,
                    evidence=digest(ARCHIVE / 'sha256.json'), window=WINDOW, output=OUTPUT,
                    code={p.name: digest(p) for p in Path(__file__).parent.glob('*.py')},
                    prompt=SYSTEM, tokenizer=version('tiktoken'), numpy=np.__version__)
    bind(folder, manifest)
    return folder, tokenizer(show.json()['model_info'])


def run(name, stage):
    folder, count = setup(name)
    demo = {'doc_abc#0': 'The test lighthouse is called North Star.'}
    prompt, n, *_ = pack('What is the test lighthouse called?', demo, count)
    if stage == 'pilot':
        print(generate(prompt, n))
        return
    groups = json.loads((INDEX / 'hotpotqa_questions.json').read_text())
    qs = {q['id']: q for group in groups.values() for q in group}
    docs = json.loads((INDEX / 'hotpotqa_corpus.json').read_text())
    titles = {f"doc_{x._h(d['title'])}#0": d['title'] for d in docs}
    text = {sid: f"{d['title']}: {d['text']}" for sid, d in zip(titles, docs, strict=True)}
    caches = {s: keyed(ARCHIVE / f'results/rag/raw/answers/hotpotqa__{s}.jsonl', 'k') for s in ARMS}
    output = REPORT / name / stage
    bind(output, json.loads((folder / 'manifest.json').read_text()))
    rows = {s: {} for s in ARMS}
    for i, (qid, q) in enumerate(sorted(qs.items())):
        for arm in ARMS[i % 3:] + ARMS[:i % 3]:
            ids = caches[arm][qid]['v']['context']
            sources = {k: text[k] for k in ids}
            prompt, n, kept, dropped = pack(q['question'], sources, count)
            gold = q['gold_titles']
            row = dict(input_tokens=n, retrieved=len(sources), retained=len(kept),
                       before=x.metrics.citation_recall([titles[k] for k in sources], gold),
                       after=x.metrics.citation_recall([titles[k] for k in kept], gold))
            if stage == 'generate':
                path = folder / arm / f'{qid}.json'
                fingerprint = hashlib.sha256(prompt.encode()).hexdigest()
                if not path.exists():
                    result = generate(prompt, n)
                    write(path, dict(**result, fingerprint=fingerprint, kept=kept, dropped=dropped))
                record = json.loads(path.read_text())
                if record['fingerprint'] != fingerprint or record['observed'] != n:
                    raise ValueError(f'Cache mismatch {path}')
                refs = references(record['answer'], kept, dropped)
                p, r, f = x._prf([titles[k] for k in refs['valid']], gold)
                pred = x.clean_answer(record['answer'])
                row.update(em=x.metrics.exact_match(pred, q['answer']), f1=x.metrics.token_f1(pred, q['answer']),
                           cit_p=p, cit_r=r, cit_f1=f, cited_any=int(bool(refs['valid'])),
                           unknown=len(refs['unknown']), removed=len(refs['removed']),
                           abstain=int(pred.upper().startswith('INSUFFICIENT')), blank=int(not pred),
                           seconds=record['elapsed'], output_tokens=record['tokens'])
            rows[arm][qid] = row
        if i % 25 == 0:
            print(i + 1, '/', len(qs), flush=True)
    for arm, values in rows.items():
        write(output / f'{arm}.json', values)
        print(arm, {k: round(float(np.mean([r[k] for r in values.values()])), 5) for k in row})


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('stage', choices=['pilot', 'pack', 'generate'])
    parser.add_argument('name')
    args = parser.parse_args()
    run(args.name, args.stage)