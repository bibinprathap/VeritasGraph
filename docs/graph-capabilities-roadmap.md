# VeritasGraph implementation roadmap

Deliver five independently releasable increments. The first release answers two questions. Which sources need repair, and what evidence explains each finding? The second measures whether retrieval improves on the same corpus. Later releases expand the supported inputs, move knowledge between installations, and automate repeatable work.

## Proposed schedule

Assume two full-time engineers covering backend and Studio, part-time domain review, and an existing local model deployment. These are planning estimates for a first release of each feature. Re-estimate after the baseline and media pilot.

| Weeks | Release | Dependency |
| --- | --- | --- |
| 1–3 | Graph quality report | Representative graph and reviewed defects |
| 4–7 | Hybrid document retrieval | Frozen baseline and source IDs |
| 8–11 | Multimodal ingestion | Evidence references and retrieval tests |
| 12–14 | Portable packages | Stable source and media metadata |
| 15–18 | Plugins and automation | Proven loader interface and import controls |

Each phase includes API, operator documentation, automated tests and a Studio demonstration. Keep new behavior opt-in until the release checks pass. Preserve the existing JSON and query interfaces throughout.

## 1. Graph quality scoring

- [ ] Week 1. Capture a synthetic fixture with a clean graph, missing source references, isolated entities, duplicate candidates, unsupported edges and a sparse but valid source. Have a reviewer label expected findings. Freeze the current retrieval results using [eval/rag](../eval/rag) before any graph repairs.
- [ ] Add a read-only scorer in `veritasgraph/quality.py` using a consistent graph snapshot from [the engine](../studio_api/graphrag_engine.py). Report evidence coverage, valid edge endpoints, ontology conformance where applicable, and connectivity. Show numerator, denominator, excluded records and affected IDs for every metric.
- [ ] Start with a 0–100 weighted mean using 40% evidence coverage, 30% endpoint integrity, 20% ontology conformance and 10% connectivity. Renormalize applicable weights, mark empty graphs unscored and surface broken references separately regardless of score. Treat duplicates as review suggestions. Version the formula and record the graph revision. Validate weights with reviewers before release.
- [ ] Add `veritasgraph quality`, `GET /graphrag/quality` and a Studio report sortable by source. Link findings to evidence and existing review actions. Keep scoring independent of answerability and certification.

**Release check.** Repeated runs on a fixed snapshot yield identical findings. All seeded integrity defects are identified. Empty graphs and missing optional fields have explicit results. A reviewer can repair one defect through an authorized action and see the change after rescoring. Scoring itself writes no graph data.

## 2. Personalized PageRank and hybrid retrieval

- [ ] Preserve [retrieve()](../studio_api/graphrag_engine.py#L1377) as the baseline. Add a strategy selector independent of exploratory and governed query modes. Build lexical and local embedding indexes over permitted source chunks. Track model version and graph revision. Invalidate on mutations and restore.
- [ ] Seed Personalized PageRank from entity matches and entities linked to matching chunks. Bound the candidate subgraph, iterations and elapsed time. Project node ranks onto source IDs before combining lexical, vector and graph rankings with reciprocal rank fusion. Review [structured search](../veritasgraph/structured/search.py) for reusable logic.
- [ ] Return the existing evidence shape. Record strategy, index revision, component ranks and fallback reason in answer receipts. Fall back to baseline for missing or stale indexes and timeouts. Apply the same access controls, citation validation and abstention checks to every path.
- [ ] Compare baseline, lexical plus vector, and all three components on at least 100 reviewed questions covering exact names, paraphrases, multi-hop reasoning and unanswerable cases. Separate tuning and held-out examples. Fix corpus, hardware, model and context budget.

**Proposed promotion criteria.** Improve held-out source Recall@10 by at least five percentage points over baseline, with no decline in citation precision or correct abstention rate. Keep p95 retrieval latency within 1.5 times baseline. Publish per-category results and retain baseline as default if any criterion fails. Test isolated nodes, cycles, empty seeds and unavailable embeddings.

## 3. Multimodal ingestion

- [ ] Define a loader interface returning normalized text, source digest, extraction method and a locator such as page, bounding box or time range. Preserve stable chunk IDs for repeat imports. Route extracted content through existing PII and governance checks before indexing.
- [ ] Pilot scanned PDFs and images with local OCR, then audio transcription and video audio tracks with timestamps. Add sampled video frame OCR for visual evidence. Document unsupported formats and optional dependencies. Defer broad archive and web crawling support.
- [ ] Add bounded background jobs with progress, cancellation, retry and per-file errors. Enforce file type, size, duration and processing limits. Keep original media access restricted. Show page and timestamp links in Studio citations.

**Release check.** A scanned page, image, recording and video each produce a correctly located citation on reviewed fixtures. Repeat ingestion creates no duplicate evidence. Test malformed media, interrupted jobs, PII redaction and offline execution. Confirm raw media stays local under local configuration.

## 4. Portable knowledge packages

- [ ] Extend [the CLI](../veritasgraph/cli.py) with package export, inspect and import with dry-run. Define a versioned manifest with file digests, graph records, ontology, provenance and locators. Include approved media only by explicit selection. Report omitted assets. Exclude credentials, access tokens, executable plugins and indexes.
- [ ] Validate paths, expanded size, schema, digests, references and conflicts before writing. Preview additions, merges and conflicts in Studio. Reuse existing merge policies. Require local review before accepting imported certifications.
- [ ] Stage the import, snapshot the target, commit atomically, append a local audit event and rebuild indexes. Retain origin IDs and an ID mapping for collisions. Keep local audit history intact.

**Release check.** Export and import into a clean instance, then compare graph records, evidence locators, ontology and quality results. Reimport without duplicates. Reject corrupted, oversized and incompatible archives without partial writes. Exercise rollback after a simulated failure. Defer public distribution and registry integration.

## 5. Plugin architecture and automation

- [ ] Extract versioned interfaces for loaders, quality rules and workflow steps. Ship one reference implementation of each with contract tests. Start with administrator-approved local plugins and explicit capabilities. Keep third-party code disabled by default.
- [ ] Extend [workflow routes](../studio_api/routes/workflows.py) and [controllers](../studio_api/controllers/workflows.py) with manual, scheduled and ingestion-complete triggers, conditional branches, bounded loops, retry limits and idempotency keys. Reuse approvals, cancellation and traces.
- [ ] Expose trigger configuration, run history and failed-step replay in Studio. Demonstrate ingestion, scoring, reviewer approval for flagged sources, and authorized reindexing. Record plugin versions and actor identity on each run.

**Release check.** A new loader registers without core edits. Duplicate events cause one write. Denied permissions, failed steps, timeouts, cancellation and rejected approvals prevent downstream writes. Disabling a plugin leaves existing graph data readable.

## First sprint handoff

1. Backend engineer creates fixtures, metric definitions, scorer tests and a JSON report contract.
2. Studio engineer builds a source-level report against that contract and adds a browser test under [tests/studio-e2e](../tests/studio-e2e).
3. Domain reviewer labels defects and expected evidence for the retrieval benchmark. Record disagreements before changing weights.
4. Together, demonstrate a finding, an audited repair and a rescore. Save the original fixture separately so retrieval benchmarks stay comparable.
