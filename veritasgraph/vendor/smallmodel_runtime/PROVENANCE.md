# Provenance Notes (Vendored Runtime Helpers)

This directory contains protocol-level helper logic vendored into VeritasGraph.

Scope intentionally included:
1. Streaming delta accumulation patterns.
2. Embedded tool-call extraction patterns.
3. Thinking-content split behavior for `<think>...</think>` style outputs.

Scope intentionally excluded:
1. Model loading and weight handling.
2. Training, RL, and distillation loops.
3. Dataset assets and training-time data pipelines.

Review checklist:
1. Keep logic protocol-focused and model-agnostic.
2. Keep runtime dependencies minimal.
3. Preserve auditability with tests in `tests/test_smallmodel_runtime_utils.py`.
