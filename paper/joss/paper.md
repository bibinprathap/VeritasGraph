---
title: 'VeritasGraph: An Open-Source Graph-Based Retrieval Framework for Verifiable Source Attribution in Enterprise AI'
tags:
  - Python
  - information retrieval
  - knowledge graphs
  - provenance
  - question answering
authors:
  - name: Bibin Prathap
    orcid: 0009-0004-0556-7089
    corresponding: true
    affiliation: 1
affiliations:
  - name: 'Independent Researcher, Abu Dhabi, United Arab Emirates'
    index: 1
date: 17 December 2026
bibliography: paper.bib
---

# Summary

Suppose a researcher asks who could approve a travel expense in March. One document assigns approval to a department head. Another names the person who took that position in April. A system could combine the two passages into a plausible answer, cite both documents correctly by name and still identify the wrong person. To diagnose the error, the researcher needs to know which passages entered the answer and how the system connected them.

VeritasGraph is Python software for building a graph from documents and inspecting the evidence used to answer questions. The graph represents entities such as people and departments, and relationships such as holding a position. It links extracted information to chunks of source text. Researchers can inspect those links, limit how far a query follows relationships and choose whether the system should withhold an answer under specified conditions. In the travel example, a reviewer could follow the appointment relationship back to its source and check the effective date. The software does not establish that the appointment was valid in March. This example is illustrative, not an experimental result.

# Statement of need

Researchers studying retrieval-augmented generation need to distinguish errors that produce similar final answers. A relevant passage might be missing from the index, present but unreachable from the question, retrieved but ignored, or cited in support of a claim it contradicts. Even a correct answer can hide an attribution error if the model supplied a fact absent from the cited evidence. Evaluation of generated text with citations therefore requires more than checking the answer string [@gao2023].

An information retrieval researcher investigating these alternatives needs access to intermediate evidence. For example, when the same question fails after adding distractor documents, the researcher can compare the extracted relationships, the sources reached by traversal and the references in the response. A second question concerns coverage: does a stricter rule remove unsupported answers or merely prevent the system from attempting difficult questions? Recording why a response was withheld makes it possible to examine that trade-off alongside answer correctness.

# State of the field

Haystack [@haystack] provides components for constructing retrieval and generation pipelines. A passage retriever and a generator can be sufficient when a single paragraph contains the answer. Microsoft GraphRAG [@graphrag] provides graph indexing and search, including global search over community reports. Summaries of groups of related entities are useful for questions about themes across a collection. A report identifier, however, is not the same observation as a reference to a particular sentence in an original document.

The narrower task here is to inspect how relationships, vocabulary decisions and source identifiers interact in an individual answer. Adding a citation formatter to a generator would not recover source associations lost during extraction. Adding a query filter alone would not preserve what happened when that filter rejected a question. An extension to a general pipeline could implement both, but it would also need a shared representation for graph updates, vocabulary status, evidence and recorded decisions. VeritasGraph puts those responsibilities in the graph engine and its associated store. This choice makes the workflow concrete at the cost of coupling experiments to that representation. It does not imply that other frameworks cannot implement the workflow.

# Software design

## Linking extraction to evidence

The engine splits a document into chunks and prepares each chunk according to the configured data policy. It obtains a vocabulary for extraction, runs the extraction step before acquiring the write lock and merges the resulting records in a transaction. This keeps model calls outside the locked portion of the update. It also means that researchers comparing successive ingestions should track which vocabulary was available during extraction rather than assume the current vocabulary describes every earlier decision.

The document identifier and chunk position provide a way back from a relationship to its source. A chunk can preserve context that a single extracted phrase loses, but it can also contain several assertions about different people. If a relationship connects two namesakes by mistake, a valid source link can help locate the error without correcting it. For comparisons across independently built indexes, researchers should retain a mapping to document revisions and text spans. Newly generated document identifiers need not match between ingestions.

## Selecting and checking evidence

The query engine starts from entity matches and bounds graph exploration by depth and node count. A short traversal can miss a necessary intermediate entity. Increasing the bounds can expose more candidate relationships, particularly around a highly connected entity, but can also introduce unrelated passages. In the expense example, following every appointment associated with a department may bring several years of personnel changes into the same context. The appropriate bounds depend on the question and the available context budget.

Exploratory mode permits the researcher to inspect answers without first requiring certified glossary coverage. Governed mode checks coverage against certified terms and can withhold an answer when grounding checks fail. A glossary may omit a synonym even when the corpus contains the answer. Conversely, certification of a term does not certify every assertion involving that term. Researchers should distinguish a vocabulary decision from a failure to find evidence.

The engine compares recognized source references in the response with identifiers available from retrieval. An unknown reference signals a mismatch. A matching reference establishes neither that the claim follows from the text nor that every factual claim has a citation. With a backing store, an answer receipt records the outcome for later inspection. Reading a receipt recovers a prior decision; it does not rerun extraction or guarantee that a new model invocation will reproduce the wording.

# Research impact statement

The repository provides an [evaluation harness](https://github.com/bibinprathap/VeritasGraph/tree/37e7072c0f871e72547cd61c28217f2b3c1e7df0/eval/rag) and [adapter tests](https://github.com/bibinprathap/VeritasGraph/blob/37e7072c0f871e72547cd61c28217f2b3c1e7df0/tests/rag/test_systems.py). These are inspectable development artifacts, not evidence of independent adoption. In the linked revision, the passage adapter constructs citation records from retrieved chunks, while the global search adapter uses report identifiers. Counting either field as references emitted by the generator would confound retrieval with attribution. The tests exercise the response format with substitute backends; they do not measure answer quality.

The project used VeritasGraph to investigate whether the evidence retrieved for multi-document questions would fit within a language model's input window. HotpotQA provides questions annotated with supporting facts [@yang2018]. In a [retrospective analysis](https://github.com/bibinprathap/VeritasGraph/blob/2c475bca5009806a905da6e0f435cfc41fd71119/eval/rag/overflow_analysis.py), the developers reconstructed prompts from graph entities, relationships and source passages, then grouped answer scores by estimated prompt length. The [archived analysis](https://github.com/bibinprathap/VeritasGraph/blob/2c475bca5009806a905da6e0f435cfc41fd71119/results/rag/analysis/hotpotqa_context_overflow.json) identifies prompts that exceeded the configured window. This matters for attribution: a passage recorded by the retriever may not have reached the generator. The estimates do not establish which passages the model actually saw.

This developer study is distinct from the five-system evaluation protocol. It does not establish independent adoption, comparative superiority or human-verified support for individual claims.

# AI usage disclosure

GitHub Copilot (GPT-6.3 Astra) assisted with drafting the manuscript and bibliography, revising documentation and citation metadata, implementing the research interface, benchmark adapters, scoring and profiling, writing tests and preparing CI workflows. Automated checks cover citation resolution and manuscript rendering. Synthetic fixtures test the evaluation workflow, not research accuracy.

# Acknowledgements

The author thanks the creators of HotpotQA for providing questions and supporting facts for multi-document research [@yang2018].

# References