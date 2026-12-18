# Preparing the JOSS evaluation data

Run commands from the VeritasGraph root on Linux. The checked-in
[JOSS configuration](../../eval/rag/joss.yaml) is an offline smoke fixture,
not the full dataset or a published result. Use a separate `full.yaml` and a
fresh benchmark environment. Record the Python version and repository revision.

## Freeze the inputs

1. Download **HotpotQA distractor validation** (`hotpot_dev_distractor_v1.json`)
   from the [official site](https://hotpotqa.github.io/). Keep the original bytes,
   attribution and terms separate from the policy collection.
2. Supply `policy.json` following the [fixture schema](../../examples/joss/benchmark.json).
   Include nonblank `version` and `license`, boolean `synthetic`, and redistributable
   passages with unique `id` matching `doc_[A-Za-z0-9_-]+#0`, `title` and `text`.
   Supply **100** unique `enterprise` questions (`id`, `dataset`, `question`):
   75 with `answerable: true`, nonblank `gold_answer` and nonempty `gold` of distinct
   passage IDs; 25 with `answerable: false`, `gold_answer: ""` and `gold: []`.
   Include multi-document cases and conflicting revisions. Do not use confidential data.
3. Put all tuning questions in `dev.json` as an array of `{"id":"…","question":"…"}`
   (map Hotpot `_id` to `id`). Use `[]` only if none were used. The converter
   checks IDs and case-folded, whitespace-normalized prompts, not semantic or
   document overlap. Separate tuning documents where feasible.

Install the benchmark dependencies, including Parquet support for the adapter,
then freeze the **benchmark** environment, not the upstream GraphRAG environment:

```bash
python -m pip install '.[joss]' pandas pyarrow pytest
python -m pip check
python -m pip freeze > requirements.lock
python -m eval.rag.joss_data --hotpot hotpot_dev_distractor_v1.json \
  --policy policy.json --dev dev.json --seed 13 --out full.json
sha256sum full.json dev.json requirements.lock hotpot_dev_distractor_v1.json policy.json
```

Review the freeze for local paths and nonportable dependencies before archiving.
Preserve the exact source or wheel for local installs. Compare a reconstructed
environment with `python -m pip freeze | diff -u requirements.lock -`. Do not
regenerate the lock or refresh hashes to make a failed check pass.

The output must not exist. The converter sorts Hotpot rows by `_id`, shuffles
with **sample_seed 13**, skips dev, policy and already-selected ID or prompt
matches, and appends **200** eligible questions after the 100 policy questions.
Reuse those same 300 questions across systems and all three run seeds.

Each Hotpot paragraph, including distractors, becomes a passage keyed by a hash
of title, NUL and normalized text. `sentences` preserves the original strings;
`sentence_offsets[i]` is a zero-based, half-open character span in `text` for
the stripped sentence, not a byte offset into the download. Empty sentences retain
their index. Conflicting sentence mappings for one passage ID fail conversion.
Questions keep the original ID and ordered `supporting_facts` pairs `[title, index]`;
resolve the title among that question's `gold` passages. `gold` deduplicates
paragraphs in first-support order, not sentences. Reconvert older outputs lacking
these fields and create a new freeze and index.

## Configure and verify the split

Copy the active smoke keys into `full.yaml` beside the files. Set `smoke: false`,
`sample_seed: 13` and `seeds: [13, 21, 42]` (three distinct integers). Paths below
resolve relative to the YAML. Add each checksum as a quoted, raw 64-hex SHA-256
from the corresponding file above, without a `sha256:` prefix.

| Path key | Value | Checksum key |
| --- | --- | --- |
| `data` | `full.json` | `data_sha256` |
| `dev` | `dev.json` | `dev_sha256` |
| `lock` | `requirements.lock` | `lock_sha256` |
| `hotpot` | `hotpot_dev_distractor_v1.json` | `hotpot_sha256` |
| `policy` | `policy.json` | `policy_sha256` |

Both `model` and `embedding` **must include an explicit tag** (`name:tag`, never
`:latest`). Use exact installed names and their respective quoted `model_digest`
and `embedding_digest` (`sha256:` plus 64 hex digits). Inspect the local Ollama
inventory with `curl -fsS http://localhost:11434/api/tags`. Set `msrag_commit` to
the quoted full 40-hex checkout revision below. Verify the split offline:

```bash
python -c 'from pathlib import Path; from eval.rag.joss_data import load; cfg,p,q=load(Path("full.yaml")); print(len(p),len(q))'
```

Expect a corpus-dependent passage count and 300 questions. The loader checks all
five file hashes, embedded source hashes, sample seed, labels and split counts.
It does not verify installed packages, live model digests or source authenticity.

## Prepare Microsoft GraphRAG 2.7 separately

Use Git, uv and Python 3.12. Create a clean upstream checkout and a fresh sibling
project outside VeritasGraph. Use canonical absolute paths, not symlinks.

```bash
base=$(mktemp -d)
repo="$base/graphrag"
root="$base/project"
git clone https://github.com/microsoft/graphrag.git "$repo"
git -C "$repo" checkout --detach fdb7e3835badc483f50605db476d8636aeea7156
(cd "$repo" && uv sync --frozen --no-dev --python 3.12)
mkdir "$root"
"$repo/.venv/bin/graphrag" init --root "$root"
printf 'msrag_repo: %s\nmsrag_root: %s\n' "$repo" "$root"
```

Use durable storage instead of temporary space for archived runs. Add the printed
keys to `full.yaml`. Configure provider endpoints and credentials privately in the
project; never publish `.env`. In `settings.yaml` set literal model names matching
the benchmark under `models.default_chat_model` and `models.default_embedding_model`.
Keep those IDs for local search. Use text input with file storage in `input`,
`chunks.group_by_columns: [id]`, single file output in `output`, only
`default_vector_store` (LanceDB at `output/lancedb`), file cache in `cache` and
reporting in `logs`. Leave input, output and cache empty. From VeritasGraph:

```bash
python -m eval.rag.joss_msrag full.yaml
JOSS_MSRAG_CONFIG="$PWD/full.yaml" python -m pytest -q tests/rag/test_joss_msrag.py::test_real_local_search
```

Indexing and the optional test invoke providers and may incur charges. The adapter
writes one UTF-8 text file per passage, runs upstream indexing, checks Parquet
mappings and seals settings, prompts, inputs, outputs, corpus, commit and pins in
`joss-index.json`. Keep the checkout clean and the sealed project unchanged;
use a fresh project to retry or reindex. Logs and cache are not sealed.

This is **local search only**, non-streaming at community level 2. The adapter
discards the upstream answer but still pays its generation cost. It ranks unique
passages in Sources order; community reports record provenance, not extra hits.
Text units must map to one document and match its text. Native chunks need not
match benchmark passages. Python seeds do not control provider inference or
rebuild the shared index. Hashes detect drift, not authorship or provider behavior.