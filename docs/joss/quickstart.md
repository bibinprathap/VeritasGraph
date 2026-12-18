# Review VeritasGraph offline

Use CPython **3.10–3.12**. One CPU core and 256 MiB of available RAM are a
practical budget for this three-passage run, not for installation or a local
model. No GPU, Studio server, credentials, Ollama or model downloads are needed.
Installation needs a package index or a populated wheelhouse; execution is offline.

## Install a wheel from the revision under review

From the repository root in a POSIX shell, select the desired Python interpreter.
Build in a fresh directory so tracked build products cannot enter the wheel.

```sh
work=$(mktemp -d)
cp -r pyproject.toml LICENSE veritasgraph veritasgraph_mcp studio_api examples/joss "$work/"
cd "$work"
python3 -m venv env
. env/bin/activate
python -m pip wheel --no-deps . -w dist
wheel=$(realpath dist/*.whl)
cd joss
python -m pip install "${wheel}[joss]"
python -m pip check
veritasgraph --help
veritasgraph-mcp --help
python -I run.py
```

The base wheel also runs this example. The optional `joss` extra pins the
evaluation dependencies, including the HTTP client. The runner rejects socket
connections and DNS lookups. Run without `-O` so its assertions are active.

```text
Fixture answer: Riverton [doc_orbit#0] [doc_cedar#0].
Resolved: doc_cedar#0, doc_orbit#0
Engine abstention: no_matching_entities
```

The [synthetic corpus and replies](../../examples/joss/corpus.json) are dedicated
to the public domain under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).
The [runner](../../examples/joss/run.py) supplies fixed extraction and answer
replies, **not live generation**. The engine parses the replies, merges entities,
traverses Orbit → Cedar Lab → Riverton, excludes Luna, and checks citation IDs.
The runner compares each cited title and passage with its original record.
The Zephyr question has no matching entity, so the engine abstains before
generation. These checks do not measure answer accuracy or prove entailment.

## Python API

From the same `joss` directory, start `python` (without `-I` to import the local
fixture helper). Set writable paths **before** importing the research module:
the underlying Studio module initializes its own SQLite singleton at import.
Each `ResearchGraph` uses separate in-memory data and does not persist receipts.

```python
import os
from pathlib import Path
from run import CASE, fixture_chat

os.environ["STUDIO_DATA_DIR"] = str(Path.cwd())
os.environ["VERITASGRAPH_DB"] = str(Path.cwd() / "review.db")
from veritasgraph.research import ResearchGraph

graph = ResearchGraph(chat=fixture_chat)
for row in CASE["sources"]:
    graph.index(row["id"], row["title"], row["text"])
result = graph.query(CASE["supported"], max_depth=2, max_nodes=25)
print(result["reasoning_path"])
for citation in result["citations"]:
    print(graph.source(citation["id"])["text"])
print(graph.query(CASE["unsupported"])["abstain_reason"])
```

- `retrieve(question, max_depth=2, max_nodes=25)` returns a detached graph context without generation; inspect `sources` for original passages.
- `ResearchGraph(*, chat=None, model=None)` requires exactly one backend.
  `chat(messages)` takes a list of role/content dictionaries and returns a
  string (extraction JSON or answer text). For **live** extraction and generation,
  use `ResearchGraph(model="your-installed-model")` with a running Ollama service
  instead. Live results can vary and may send passages to the configured endpoint.
- `index(source_id, title, text) -> None` takes one nonempty passage. Use a
  unique ID like `doc_orbit#0`; malformed or duplicate IDs raise `ValueError`.
- `query(question, *, max_depth=2, max_nodes=25) -> dict` returns `answer`,
  `abstained`, `grounded`, `citations`, `unknown_citations`, `retrieved_source_ids`,
  `reasoning_path` and `subgraph`, with `abstain_reason` on abstention.
- `source(source_id) -> dict` returns a copy including `id`, `doc_id`, `title`
  and `text`; an unknown ID raises `KeyError`.

If an import fails, check the activated environment and rebuild from the same
revision as the example. If NumPy cannot install, check the interpreter version
and platform wheel availability. For SQLite permission errors, use the temporary
directory runner or set both paths above before starting a fresh interpreter.