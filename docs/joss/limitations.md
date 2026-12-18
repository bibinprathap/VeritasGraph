# Limitations and reproduction log

Scope: source review on 2026-12-17 at [37e7072](https://github.com/bibinprathap/VeritasGraph/commit/37e7072c0f871e72547cd61c28217f2b3c1e7df0). These are implementation observations and risks, not measured error rates. No independent rerun or verified corrective release is recorded here.

## Reproduction log

| ID | Expected vs observed at the reviewed revision | Status and verification needed |
| --- | --- | --- |
| R1 | Scoring emitted references requires model output. The [passage adapter](https://github.com/bibinprathap/VeritasGraph/blob/37e7072c0f871e72547cd61c28217f2b3c1e7df0/eval/rag/systems.py#L36-L74) constructs citations from retrieved chunks; the [global adapter](https://github.com/bibinprathap/VeritasGraph/blob/37e7072c0f871e72547cd61c28217f2b3c1e7df0/eval/rag/systems.py#L86-L114) uses report identifiers. Neither alone proves a passage was cited. | Open at baseline. Separate retrieval from emitted IDs, test uncited answers and invalid references, and map reports to gold units or mark unsupported. Recompute affected metrics. |
| R2 | A single reported version would be ambiguous: [distribution metadata](https://github.com/bibinprathap/VeritasGraph/blob/37e7072c0f871e72547cd61c28217f2b3c1e7df0/pyproject.toml#L5-L12) says 0.3.0; [core metadata](https://github.com/bibinprathap/VeritasGraph/blob/37e7072c0f871e72547cd61c28217f2b3c1e7df0/veritasgraph/__init__.py) says 0.2.0. | Open at baseline. Record both and the commit. Verify the installed wheel outside the checkout and document any deliberate difference. |

For each rerun append date, operator relationship, issue and original run links, environment differences, expected and observed counts, tolerances, affected tables and disposition. Link the corrective PR, commit, regression test and dated rerun before closing. Preserve failed outputs separately; never overwrite the baseline. No confirmed fix links are available for these entries yet.

## Failure modes to check

**Working-tree follow-up, 17 December 2026:** [adapter regression tests](../../tests/rag/test_systems.py) now separate retrieved context from emitted citations. The [JOSS runner](../../eval/rag/joss.py) uses a shared answer generator and verified passage IDs rather than treating global reports as evidence. The core and package both report 0.3.0; the [wheel job](../../.github/workflows/ci.yml) exercises a clean installation. These changes do not retroactively validate older results. Release links, full reruns and independent confirmation remain pending.

- **Extraction and identity:** missing relationships disconnect paths; merging namesakes creates false paths. Inspect the original passages, including dates and negation. Map generated chunk IDs to stable document revisions and offsets before comparing indexes.
- **Traversal:** depth and node limits can omit support; increasing them can introduce distractors and consume more context. Record both limits, chunking, prompt budget and truncation.
- **Grounding:** an in-scope identifier may refer to a passage that contradicts the answer. Review each factual claim against its cited text, not just identifier overlap.
- **Abstention:** incomplete certified vocabulary can block answerable questions. Report answer coverage, false refusals, correct refusals and execution errors separately. See the [query modes](../../studio_api/graphrag_engine.py).
- **Portability:** record model digests, backend actually used, seeds, hardware and cache state. Rebuilding tables from saved outputs is not a fresh inference run. Missing telemetry is not zero.

See [applications](applications.md) and the planned [quickstart](quickstart.md) and [reproduction guide](reproduction.md).