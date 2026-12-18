"""Offline JOSS input preparation. See joss.yaml for the file contracts."""

import argparse
import hashlib
import json
import random
import re
from pathlib import Path

import yaml

__all__ = ["load"]


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _text(row, key):
    value = row.get(key) if isinstance(row, dict) else None
    _require(isinstance(value, str) and value.strip(), f"missing or invalid {key}")
    return value


def _pin(row, key, size=64):
    value = _text(row, key)
    if key.endswith('_digest'):
        value = value.removeprefix('sha256:')
    _require(re.fullmatch(rf"[a-fA-F0-9]{{{size}}}", value) and len(set(value.lower())) > 1,
             f"invalid pin: {key}")
    return value.lower()


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _identity(row):
    return _text(row, 'id').strip(), ' '.join(_text(row, 'question').casefold().split())


def _excluded(dev):
    _require(isinstance(dev, list), 'invalid dev list')
    pairs = [_identity(row) for row in dev]
    return {i for i, _ in pairs}, {q for _, q in pairs}


def _validate(data, dev, *, full):
    _require(isinstance(data, dict), 'invalid dataset')
    metadata = data.get('policy') if full else data
    _text(metadata, 'license')
    _text(metadata, 'version')
    _require(type(metadata.get('synthetic')) is bool, 'missing synthetic label')
    passages, questions = data.get('passages'), data.get('questions')
    _require(isinstance(passages, list) and passages, 'invalid passages')
    _require(isinstance(questions, list) and questions, 'invalid questions')
    ids = set()
    for p in passages:
        pid = _text(p, 'id')
        _require(re.fullmatch(r'doc_[\w-]+#0', pid, re.ASCII) and pid not in ids,
                 f'invalid or duplicate passage: {pid}')
        ids.add(pid)
        _text(p, 'title')
        _text(p, 'text')

    seen, prompts = _excluded(dev)
    enterprise = unsupported = 0
    for q in questions:
        uid, prompt = _identity(q)
        _require(uid not in seen and prompt not in prompts, f'duplicate or dev overlap: {uid}')
        seen.add(uid)
        prompts.add(prompt)
        dataset = _text(q, 'dataset')
        _require(dataset in ('enterprise', 'hotpotqa'), f'invalid dataset: {uid}')
        enterprise += dataset == 'enterprise'
        gold, answer = q.get('gold'), q.get('gold_answer')
        _require(isinstance(gold, list) and all(isinstance(g, str) and g in ids for g in gold)
                 and len(set(gold)) == len(gold), f'invalid gold: {uid}')
        if q.get('answerable') is True:
            _require(gold and isinstance(answer, str) and answer.strip(), f'missing labels: {uid}')
        else:
            _require(q.get('answerable') is False and dataset == 'enterprise' and not gold
                     and answer == '', f'invalid abstention: {uid}')
            unsupported += 1
    if full:
        _require((len(questions), enterprise, unsupported) == (300, 100, 25),
                 'expected 200 HotpotQA and 100 enterprise including 25 unanswerable')
    return passages, questions


def load(config_path: Path) -> tuple[dict, list[dict], list[dict]]:
    """Read one frozen split, independent of run seeds and working directory."""
    cfg = yaml.safe_load(config_path.read_text(encoding='utf-8'))
    _require(isinstance(cfg, dict) and type(cfg.get('smoke')) is bool, 'invalid smoke')
    seeds = cfg.get('seeds')
    _require(isinstance(seeds, list) and seeds and all(type(s) is int for s in seeds)
             and len(set(seeds)) == len(seeds), 'invalid seeds')
    full = not cfg['smoke']
    for key in ('model', 'embedding', 'model_digest', 'embedding_digest', 'msrag_commit'):
        value = _text(cfg, key)
        if full and key in ('model', 'embedding'):
            tagged = re.fullmatch(r'(?:[^/\s]+/)*[^/:\s]+:[^/:\s]+', value)
            placeholder = re.search(r'offline|placeholder|unknown|^tbd:|:latest$', value, re.I)
            _require(tagged and not placeholder, f'unpinned {key}')

    def read(key):
        raw = (config_path.parent / _text(cfg, key)).read_bytes()
        if full or key + '_sha256' in cfg:
            _require(raw.strip() and _sha(raw) == _pin(cfg, key + '_sha256'), f'{key} checksum mismatch')
        return raw

    if full:
        _require(len(seeds) == 3, 'expected three seeds')
        _pin(cfg, 'msrag_commit', 40)
        _pin(cfg, 'model_digest')
        _pin(cfg, 'embedding_digest')
        read('lock')
    dev = json.loads(read('dev')) if full or 'dev' in cfg else []
    data = json.loads(read('data'))
    if full:
        _require(isinstance(data, dict) and type(cfg.get('sample_seed')) is int, 'invalid sample_seed')
        for source in ('hotpot', 'policy'):
            read(source)
        for key in ('hotpot_sha256', 'policy_sha256', 'dev_sha256'):
            _require(data.get(key) == _pin(cfg, key), f'{key} mismatch')
        _require(data.get('sample_seed') == cfg['sample_seed'], 'sample_seed mismatch')
    passages, questions = _validate(data, dev, full=full)
    return cfg, passages, questions


def _convert(row, passages):
    contexts = {}
    for title, sentences in row['context']:
        _require(isinstance(sentences, list) and all(isinstance(s, str) for s in sentences),
                 'invalid Hotpot context')
        parts = [s.strip() for s in sentences]
        text = ' '.join(parts).strip()
        offsets = []
        cursor = 0
        for part in parts:
            start = text.index(part, cursor)
            cursor = start + len(part)
            offsets.append([start, cursor])
        pid = 'doc_hp_' + _sha((title + '\0' + text).encode()) + '#0'
        _require(title not in contexts, f'ambiguous context: {title}')
        contexts[title] = pid, len(sentences)
        passage = dict(id=pid, title=title, text=text, sentences=sentences, sentence_offsets=offsets)
        _require(passages.setdefault(pid, passage) == passage, f'ambiguous sentence mapping: {title}')
    gold = []
    for title, index in row['supporting_facts']:
        _require(title in contexts and type(index) is int and 0 <= index < contexts[title][1],
                 f'invalid supporting fact: {title}')
        pid = contexts[title][0]
        if pid not in gold:
            gold.append(pid)
    return dict(id=row['_id'], dataset='hotpotqa', question=row['question'],
                gold_answer=row['answer'], answerable=True, gold=gold,
                supporting_facts=row['supporting_facts'])


def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('hotpot', 'policy', 'dev', 'out'):
        parser.add_argument('--' + name, required=True, type=Path)
    parser.add_argument('--seed', required=True, type=int)
    args = parser.parse_args()
    hp, policy, development = (p.read_bytes() for p in (args.hotpot, args.policy, args.dev))
    data, dev = json.loads(policy), json.loads(development)
    passages, questions = _validate(data, dev, full=False)
    _require(all(q['dataset'] == 'enterprise' for q in questions), 'enterprise policy only')
    seen, prompts = _excluded(dev + questions)
    rows = sorted(json.loads(hp), key=lambda r: _text(r, '_id'))
    random.Random(args.seed).shuffle(rows)
    contexts = {}
    selected = []
    for row in rows:
        uid, prompt = _identity({'id': row['_id'], 'question': row.get('question')})
        if uid in seen or prompt in prompts:
            continue
        selected.append(_convert(row, contexts))
        seen.add(uid)
        prompts.add(prompt)
        if len(selected) == 200:
            break
    passages.extend(contexts.values())
    questions.extend(selected)
    # Never apply a policy collection's license or synthetic label to HotpotQA.
    data = dict(policy={k: data[k] for k in ('version', 'license', 'synthetic')},
                passages=passages, questions=questions, hotpot_sha256=_sha(hp),
                policy_sha256=_sha(policy), dev_sha256=_sha(development), sample_seed=args.seed)
    _validate(data, dev, full=True)
    with args.out.open('x', encoding='utf-8') as output:
        json.dump(data, output, ensure_ascii=False, sort_keys=True, indent=2)


if __name__ == '__main__':
    _main()