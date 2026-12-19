# ruff: noqa: RUF001, RUF002, RUF003
"""评测平台 v3 单测：指标/统计/归因/目标适配器/缓存/数据集 v3。"""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_fakes import make_settings
from rag_server.modules.evals.attribution import attribute_case, summarize_attributions
from rag_server.modules.evals.cache import EmbeddingCache
from rag_server.modules.evals.dataset_loader import DatasetValidationError, load_dataset_dir
from rag_server.modules.evals.report import aggregate_results
from rag_server.modules.evals.retrieval_metrics import (
    aggregate_retrieval_metrics,
    compute_retrieval_metrics,
    metric_value,
)
from rag_server.modules.evals.sandbox import SandboxRetriever
from rag_server.modules.evals.spec import build_eval_spec
from rag_server.modules.evals.stats import (
    bootstrap_ci,
    paired_bootstrap_delta,
    wilson_interval,
)
from rag_server.modules.evals.targets import FixedPromptTarget


class FakeLLM:
    chat_model = "fake-chat"
    embed_model = "fake-embed"

    def __init__(self, dim: int = 4) -> None:
        self.dim = dim
        self.embed_calls = 0
        self.embed_tokens = 0

    async def embed_with_usage(self, input: str | list[str]) -> tuple[list[list[float]], int]:
        texts = [input] if isinstance(input, str) and not isinstance(input, list) else input
        self.embed_calls += 1
        out: list[list[float]] = []
        tokens = 0
        for text in texts:
            raw = hashlib.sha256(str(text).encode("utf-8")).digest()
            vec = [((raw[i] % 200) / 100.0) - 1.0 for i in range(self.dim)]
            out.append(vec)
            tokens += max(1, len(str(text)) // 4)
        self.embed_tokens += tokens
        return out, tokens

    async def embed(self, input: str | list[str]) -> list[list[float]]:
        vectors, _ = await self.embed_with_usage(input)
        return vectors


# ── 指标 ──


def test_doc_level_metrics_and_context_metrics() -> None:
    contexts = [
        {"doc_id": "d2", "context_id": "d2#0", "content": "无关"},
        {"doc_id": "d1", "context_id": "d1#0", "content": "报销截止每周五17点"},
        {"doc_id": "d3", "context_id": "d3#0", "content": "其他"},
    ]
    rm = compute_retrieval_metrics(
        retrieved_contexts=contexts,
        relevant_doc_ids=["d1", "d4"],
        k_values=[1, 3],
    )
    assert rm["applicable"] is True
    assert rm["doc_metrics_applicable"] is True
    assert rm["evidence_metrics_applicable"] is False
    assert rm["recall"]["1"] == 0.0
    assert rm["recall"]["3"] == 0.5
    assert rm["precision"]["3"] == round(1 / 3, 4)
    assert rm["full_recall"]["3"] is False
    assert rm["mrr"] == 0.5
    assert rm["context_precision"] is None  # 无 reference_contexts 不再伪造
    assert rm["context_recall"] is None
    assert metric_value(rm, "recall@3") == 0.5
    assert metric_value(rm, "mrr") == 0.5

    with_ref = compute_retrieval_metrics(
        retrieved_contexts=[
            {"context_id": "doc-1#0", "content": "报销截止每周五17点"},
            {"context_id": "doc-2#0", "content": "无关"},
        ],
        reference_contexts=[
            {"context_id": "doc-1#0", "content": "报销截止每周五17点"},
            {"context_id": "doc-3#0", "content": "年假满五年15天"},
        ],
        k_values=[1, 5],
    )
    assert with_ref["context_precision"] == 0.5
    assert with_ref["context_recall"] == 0.5


def test_fixed_context_is_not_applicable_and_excluded_from_aggregate() -> None:
    fixed = compute_retrieval_metrics(
        retrieved_contexts=[{"doc_id": "d1", "content": "x"}],
        relevant_doc_ids=["d1"],
        retrieval_applicable=False,
        context_source="fixed",
        k_values=[1, 10],
    )
    assert fixed["applicable"] is False
    assert fixed["recall"] == {}
    assert fixed["context_precision"] is None
    agg = aggregate_retrieval_metrics(
        [
            {"metrics": {"retrieval_metrics": fixed}},
            {"metrics": {"retrieval_metrics": compute_retrieval_metrics(
                retrieved_contexts=[{"doc_id": "d1", "content": "x"}],
                relevant_doc_ids=["d1"], k_values=[1, 10],
            )}},
        ],
        k_values=[1, 10], retrieval_cutoff=10,
    )
    assert agg["count"] == 1
    assert agg["hit"]["10"] == 1.0
    assert agg["retrieval_cutoff"] == 10


def test_evidence_level_metrics() -> None:
    contexts = [
        {"doc_id": "d1", "chunk_index": 0, "content": "alpha beta"},
        {"doc_id": "d1", "chunk_index": 1, "content": "gamma delta"},
        {"doc_id": "d2", "chunk_index": 0, "content": "other"},
    ]
    gold_evidence = [
        {"doc_id": "d1", "chunk_index": 0, "quote": "alpha"},
        {"doc_id": "d1", "chunk_index": 1, "quote": "gamma"},
    ]
    rm = compute_retrieval_metrics(
        retrieved_contexts=contexts,
        gold_evidence=gold_evidence,
        k_values=[1, 2, 3],
    )
    assert rm["evidence_metrics_applicable"] is True
    assert rm["doc_metrics_applicable"] is False
    assert rm["evidence_recall"]["1"] == 0.5
    assert rm["evidence_recall"]["2"] == 1.0
    assert rm["evidence_precision"]["1"] == 1.0
    assert rm["evidence_precision"]["3"] == round(2 / 3, 4)


# ── 统计 / 归因 / 报告 ──


def test_stats_and_attribution_and_report() -> None:
    ci = wilson_interval(30, 40)
    assert ci is not None and ci["low"] < 0.75 < ci["high"]
    b = bootstrap_ci([1.0, 0.0, 1.0, 1.0])
    assert b is not None and 0 <= b["low"] <= b["high"] <= 1
    delta = paired_bootstrap_delta([1.0, 1.0, 0.0, 1.0], [0.0, 1.0, 0.0, 0.0])
    assert delta is not None and delta["delta_mean"] == 0.5

    hit_rm = compute_retrieval_metrics(
        retrieved_contexts=[{"doc_id": "d1", "content": "x"}],
        relevant_doc_ids=["d1"], k_values=[1, 10],
    )
    pass_attr = attribute_case(
        task="retrieval", retrieval_applicable=True, context_source="retrieved",
        passed=True, expected_behavior="answer", gold_docs=[{"doc_id": "d1"}],
        gold_evidence=[], retrieved_contexts=[{"doc_id": "d1"}], trace={},
        retrieval_metrics=hit_rm, retrieval_cutoff=10,
    )
    assert pass_attr["category"] == "PASS"

    miss_rm = compute_retrieval_metrics(
        retrieved_contexts=[{"doc_id": "d2", "content": "y"}],
        relevant_doc_ids=["d1"], k_values=[1, 10],
    )
    miss_attr = attribute_case(
        task="retrieval", retrieval_applicable=True, context_source="retrieved",
        passed=False, expected_behavior="answer", gold_docs=[{"doc_id": "d1"}],
        gold_evidence=[], retrieved_contexts=[{"doc_id": "d2"}],
        trace={"candidate_doc_ids": ["d2"]}, retrieval_metrics=miss_rm,
        retrieval_cutoff=10,
    )
    assert miss_attr["category"] == "F-RECALL"

    fusion_attr = attribute_case(
        task="retrieval", retrieval_applicable=True, context_source="retrieved",
        passed=False, expected_behavior="answer", gold_docs=[{"doc_id": "d1"}],
        gold_evidence=[], retrieved_contexts=[{"doc_id": "d2"}],
        trace={"candidate_doc_ids": ["d1", "d2"], "retrieval": {"mode": "hybrid"}},
        retrieval_metrics=miss_rm, retrieval_cutoff=10,
    )
    assert fusion_attr["category"] == "F-FUSION"
    rank_attr = attribute_case(
        task="retrieval", retrieval_applicable=True, context_source="retrieved",
        passed=False, expected_behavior="answer", gold_docs=[{"doc_id": "d1"}],
        gold_evidence=[], retrieved_contexts=[{"doc_id": "d2"}],
        trace={"candidate_doc_ids": ["d1", "d2"], "retrieval": {"mode": "dense"}},
        retrieval_metrics=miss_rm, retrieval_cutoff=10,
    )
    assert rank_attr["category"] == "F-RERANK"

    fixed_attr = attribute_case(
        task="rag", retrieval_applicable=False, context_source="fixed",
        passed=False, expected_behavior="answer", gold_docs=[], gold_evidence=[],
        retrieved_contexts=[], trace={}, retrieval_metrics=None, retrieval_cutoff=10,
    )
    assert fixed_attr["category"] == "F-GEN"

    rows = [
        {
            "case_key": "a", "category": "retrieval", "passed": True, "score": 1.0,
            "slices": ["entity_abbr"],
            "metrics": {
                "retrieval_metrics": hit_rm,
                "latency_ms": 100,
                "attribution": pass_attr,
            },
        },
        {
            "case_key": "b", "category": "retrieval", "passed": False, "score": 0.0,
            "slices": [],
            "metrics": {
                "retrieval_metrics": miss_rm,
                "latency_ms": 160,
                "attribution": miss_attr,
            },
        },
    ]
    report = aggregate_results(
        rows, task="retrieval", primary_metric="ndcg@10",
        retrieval_cutoff=10, k_values=[1, 10],
    )
    assert report["task"] == "retrieval"
    assert "overall_score" not in report
    assert report["retrieval"]["count"] == 2
    assert report["retrieval"]["hit"]["10"] == 0.5
    assert report["slices"]["entity_abbr"]["n"] == 1
    assert report["slices"]["entity_abbr"]["warning"] is not None
    assert report["attribution"]["counts"]["PASS"] == 1
    assert report["attribution"]["counts"]["F-RECALL"] == 1
    assert summarize_attributions(rows)["by_stage"]["recall"] == 1


# ── 目标适配器 / 沙盒 / 缓存 ──


@pytest.mark.asyncio
async def test_sandbox_modes_and_vector_cache(tmp_path: Path) -> None:
    settings = make_settings(
        milvus_vector_size=4,
        chunk_size=30,
        chunk_overlap=5,
        eval_embed_concurrency=2,
        eval_vector_cache_dir=str(tmp_path / "cache"),
    )
    fixture = {"instructions": "", "knowledge": []}
    corpus = [
        {"id": "d1", "title": "报销制度", "text": "员工报销截止时间为每周五17点，审批需总监同意。" * 2},
        {"id": "d2", "title": "年假制度", "text": "员工满五年享受十五天年假，需要提前申请。" * 2},
    ]
    llm = FakeLLM(dim=4)

    # dense
    dense = SandboxRetriever(llm=llm, settings=settings, fixture=fixture, corpus=corpus, mode="dense")
    count = await dense.build_index()
    assert count > 0
    chunks, trace = await dense.retrieve_with_trace("报销截止时间 每周五", 2)
    assert chunks and trace["retrieval"]["mode"] == "dense"
    assert trace["retrieval_applicable"] is True
    assert "route_top" in trace["retrieval"]
    assert trace["retrieval"]["candidate_k"] >= 2

    # 缓存命中：同内容/模型/维度重建索引不再调用 embedding
    before_calls = llm.embed_calls
    dense2 = SandboxRetriever(llm=llm, settings=settings, fixture=fixture, corpus=corpus, mode="dense")
    await dense2.build_index()
    assert dense2.build_stats["cache"]["misses"] == 0
    assert dense2.build_stats["cache"]["hits"] == count
    assert llm.embed_calls >= before_calls  # query embed still allowed; index no miss

    # bm25（不调用 embedding）
    calls_before = llm.embed_calls
    bm25 = SandboxRetriever(llm=llm, settings=settings, fixture=fixture, corpus=corpus, mode="bm25")
    await bm25.build_index()
    chunks_b, trace_b = await bm25.retrieve_with_trace("满五年 十五天年假", 2)
    assert chunks_b and chunks_b[0].doc_id == "d2"
    assert llm.embed_calls == calls_before
    assert trace_b["retrieval"]["mode"] == "bm25"

    # hybrid（RRF）且输出 merged trace
    hybrid = SandboxRetriever(
        llm=llm, settings=settings, fixture=fixture, corpus=corpus, mode="hybrid", include_title=True
    )
    await hybrid.build_index()
    chunks_h, trace_h = await hybrid.retrieve_with_trace("报销截止时间", 2)
    assert chunks_h
    assert trace_h["retrieval"]["mode"] == "hybrid"
    assert trace_h["retrieval"]["fused_top"]


@pytest.mark.asyncio
async def test_fixed_prompt_target_never_retrieval_and_harness_source(tmp_path: Path) -> None:
    settings = make_settings()
    target = FixedPromptTarget(settings=settings)
    case_fixed = {
        "case_key": "f1",
        "question": "q",
        "history": [],
        "retrieved_contexts": [
            {"doc_id": "d1", "context_id": "d1#0", "title": "t", "content": "材料"}
        ],
        "metadata": {},
    }
    out = await target.retrieve(case_fixed, {})
    assert out.retrieval_applicable is False
    assert out.context_source == "fixed"
    assert out.contexts_by_source["fixed"]
    assert out.trace["retrieval_applicable"] is False
    m = compute_retrieval_metrics(
        retrieved_contexts=out.contexts_by_source["fixed"],
        relevant_doc_ids=["d1"],
        retrieval_applicable=out.retrieval_applicable,
        context_source=out.context_source,
        k_values=[1, 10],
    )
    assert m["applicable"] is False

    case_harness = {
        "case_key": "h1",
        "question": "发布窗口是什么",
        "history": [{"role": "user", "content": "发布窗口每周三 14:00-16:00"}],
        "retrieved_contexts": None,
        "metadata": {
            "requires": ["session_summary"],
            "memory_seed": [{"status": "active", "content": "群约定：发布窗口周三"}],
        },
    }
    out_h = await target.retrieve(case_harness, {})
    assert out_h.retrieval_applicable is False
    assert out_h.context_source == "harness"
    assert out_h.contexts_by_source["harness"]
    assert out_h.prompt_materials.get("summary_text")
    assert out_h.prompt_materials.get("memory_items")


def test_embedding_cache_roundtrip(tmp_path: Path) -> None:
    cache = EmbeddingCache(tmp_path / "e.sqlite3", embed_model="m", dim=2)
    cache.put("hello", [0.1, 0.2], tokens=3)
    got = cache.get("hello")
    assert got is not None and abs(got[0] - 0.1) < 1e-6
    assert cache.get("other") is None


def test_build_eval_spec_fingerprint_and_naming() -> None:
    settings = make_settings(milvus_vector_size=1024)
    dataset_row = SimpleNamespace(
        slug="beir-scifact",
        version="1.1",
        schema_version="3.0",
        status="capability",
        language="en",
        task="retrieval",
    )
    fixture = {
        "seed_hash": "abc",
        "primary_metric": "ndcg@10",
        "retrieval": {"k_values": [1, 3, 5, 10], "retrieval_cutoff": 10},
        "corpus_count": 5183,
        "quality_report": {"cases": 300},
    }
    llm = FakeLLM(dim=1024)
    spec = build_eval_spec(
        dataset_row=dataset_row,
        fixture=fixture,
        cases=[{}] * 300,
        adapter="sandbox_baseline",
        effective_adapter="sandbox_baseline",
        options={"mode": "hybrid", "include_title": True},
        trials=1,
        llm=llm,
        settings=settings,
    )
    assert spec["spec_version"] == "3"
    assert spec["retrieval"]["retrieval_cutoff"] == 10
    assert spec["retrieval"]["metric_k"] == [1, 3, 5, 10]
    assert spec["retrieval"]["mode"] == "hybrid"
    assert spec["dataset"]["primary_metric"] == "ndcg@10"
    assert spec["target"]["is_production"] is False
    assert spec["spec_hash"] and spec["target"]["spec_hash"] == spec["spec_hash"]
    # 同样的输入指纹稳定
    spec2 = build_eval_spec(
        dataset_row=dataset_row,
        fixture=fixture,
        cases=[{}] * 300,
        adapter="sandbox_baseline",
        effective_adapter="sandbox_baseline",
        options={"mode": "hybrid", "include_title": True},
        trials=1,
        llm=FakeLLM(dim=1024),
        settings=settings,
    )
    assert spec2["spec_hash"] == spec["spec_hash"]


# ── 数据集 v3 ──


def test_beir_v3_dataset_quality_and_gold_evidence() -> None:
    payload = load_dataset_dir(Path(__file__).resolve().parents[1] / "eval_datasets" / "beir-scifact")
    assert payload["schema_version"] == "3.0"
    assert payload["task"] == "retrieval"
    assert payload["retrieval"]["retrieval_cutoff"] == 10
    assert payload["primary_metric"] == "ndcg@10"
    q = payload["quality_report"]
    assert q["cases"] == 300
    assert q["evidence_coverage"] == 300
    assert q["slices"]["multi_gold"] == 23
    case = payload["cases"][0]
    assert case["gold_evidence"]
    assert case["expected_behavior"] == "answer"
    assert isinstance(case["slices"], list)


def test_dataset_validation_rejects_missing_gold_behavior(tmp_path: Path) -> None:
    d = tmp_path / "bad-dataset"
    d.mkdir()
    (d / "corpus.jsonl").write_text('{"id":"d1","title":"t","text":"hello"}\n', encoding="utf-8")
    (d / "cases.jsonl").write_text(
        '{"case_key":"q1","name":"q1","category":"retrieval","question":"hello?",'
        '"judge_enabled":false,"expected_answer":""}\n',
        encoding="utf-8",
    )
    (d / "dataset.yaml").write_text(
        "schema_version: '3.0'\nslug: bad-dataset\nname: bad\nversion: '1.0'\n"
        "description: bad\nowner: test\ncreated_at: '2026-12-19'\nupdated_at: '2026-12-19'\n"
        "task: retrieval\ncorpus: corpus.jsonl\ncases:\n  files: [cases.jsonl]\n  count: 1\n",
        encoding="utf-8",
    )
    with pytest.raises(DatasetValidationError):
        load_dataset_dir(d)
