# Follow an answer through VeritasGraph

Run these commands from the repository root with Python 3.10–3.12.
Installation requires access to the dependencies. Both examples then run offline
with synthetic passages, temporary storage and fixed model replies.

```sh
python -m venv .venv
# On Windows PowerShell use .venv\Scripts\Activate.ps1
source .venv/bin/activate
python -m pip install -e .
python -m examples.joss.run
python -m examples.joss.trace
```

The [smoke test](joss/run.py) resolves both passages behind Riverton and
checks that an unrelated question stops before generation. The [JSON replay](joss/trace.py)
adds a third case. Compare the recorded results in [data.json](../docs/trace/data.json).

| Question or change | What to look for |
| --- | --- |
| Where is Orbit's team based? | The project register names Cedar Lab. Only the directory supplies the city. Both IDs appear in `cited`. |
| Replace the directory citation with `doc_missing#0` | Retrieval stays the same. The default query returns text with `grounded: false`. Check `unknown` before displaying it. |
| Who designed the Zephyr telescope? | The graph has no matching entity. Both `retrieved` and `cited` are empty and `abstained` is true. |

## Change one fact

In a scratch checkout, change Riverton to Brookfield **only in the directory
passage** in [corpus.json](joss/corpus.json). Run the replay again. The fixture
still answers Riverton and the IDs still resolve. This illustrates why checking
IDs alone cannot verify the answer. Undo your edit before checking the baseline.

## Preview the browser walkthrough

```sh
python -m examples.joss.trace --check
python -m http.server 8000 --bind 127.0.0.1 --directory docs/trace
```

Open [the local walkthrough](http://127.0.0.1:8000/). Select a case and copy
the URL to bookmark it. The browser reads a snapshot and makes no model calls.

For a custom chat callback or a live model, see the [Python API guide](../docs/joss/quickstart.md#python-api).
For larger experiments, see [benchmark reproduction](../docs/joss/reproduction.md).
