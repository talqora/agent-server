# Data license notice — MultiHop-RAG fixed-context sample

Source: MultiHop-RAG (https://github.com/yixuantt/MultiHop-RAG; HuggingFace yixuantt/MultiHopRAG), licensed under ODC-By 1.0 (https://opendatacommons.org/licenses/by/1-0/).

This directory contains a deterministic 40-case stratified subset (10 per question_type) with evidence `fact` fields injected as per-case `retrieved_contexts` (fixed-context generation test), converted from the same upstream files by `rag_server.modules.evals.importers multihop --per-type 10 --fixed-context`.
Attribution: Yixuan Tang and Yi Yang, MultiHop-RAG: Benchmarking Retrieval-Augmented Generation for Multi-Hop Queries (COLM 2024), arXiv:2401.15391.
