# Research applications

**2026-12-17 — No consented independent research application is documented here.** This is an evidence gap, not a claim that nobody uses the software. No performance estimates or endorsements are reported.

## What can be inspected today

The [evaluation adapters, 2026-11-25](https://github.com/bibinprathap/VeritasGraph/blob/6f6a6aa87c639944826fa55b34efba757a2e7843/eval/rag/systems.py) and [adapter tests](../../tests/rag/test_systems.py) illustrate how different retrieval outputs are represented. The tests use substitutes for live services. They document developer tooling, not research results, field use or independent reproduction. See the [citation discrepancy](limitations.md#reproduction-log).

## Developer study: HotpotQA context limits (29 November 2026)

The [analysis code](../../eval/rag/overflow_analysis.py) reconstructs generation prompts and uses `cl100k_base` to estimate token counts. In the [archived report](../../results/rag/analysis/hotpotqa_context_overflow.json) at revision `2c475bca5009806a905da6e0f435cfc41fd71119`, the `veritasgraph` condition has 296 question IDs, of which 62 exceed the estimated 12,288-token budget. The answer-score groups count question instances pooled across seeds, not distinct IDs. Do not use those group sizes to estimate the fraction of distinct prompts over budget.

This exploratory check distinguishes retrieval from delivery to the generator. It is not a trace of actual truncation, an independent reproduction or the [4,500-record comparison](reproduction.md#full-comparison).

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