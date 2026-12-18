# Research applications

**2026-12-17 — No consented independent research application is documented here.** This is an evidence gap, not a claim that nobody uses the software. No performance estimates or endorsements are reported.

## What can be inspected today

The [evaluation adapters, 2026-11-25](https://github.com/bibinprathap/VeritasGraph/blob/6f6a6aa87c639944826fa55b34efba757a2e7843/eval/rag/systems.py) and [adapter tests](../../tests/rag/test_systems.py) illustrate how different retrieval outputs are represented. The tests use substitutes for live services. They document developer tooling, not research results, field use or independent reproduction. See the [citation discrepancy](limitations.md#reproduction-log).

## Proposed studies, not completed applications

- Add distractor documents to a multi-hop question set. Compare retrieved evidence, emitted references and human judgments of claim support separately.
- Ask which policy revision applied on a given date. Inspect whether the cited passage establishes both the rule and its effective interval.

## Adding a record

Submit one dated section per study through the [contribution process](../../CONTRIBUTING.md#support-and-maintenance). Obtain permission **before** posting identifying details. If permission is pending, omit the record. Do not publish private correspondence, raw participant data or confidential source text.

1. Record the study date, approved attribution and affiliation, relationship to the authors, consent date and permitted citation scope.
2. State the question, software release and commit, environment, model revisions, corpus version, rights and access conditions.
3. Link a dated public report or integration and a permanent analysis artifact with run IDs, commands and checksums where permitted. Distinguish author-run, collaborative and independent work.
4. Report findings including negative results, uncertainty, limitations and feedback. Link discrepancies, issues, fixes and independent reruns. Do not infer research use from stars, demos or installations.

Planned guides: [Quickstart](quickstart.md) · [Reproduction](reproduction.md).