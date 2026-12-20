# ruff: noqa: RUF001
"""261219 知识库检索优化单测:结构切分/查询理解/rerank/后处理/融合/spec。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from rag_server.modules.evals.spec import build_eval_spec
from rag_server.modules.knowledge.packer import PackerOptions, pack_chunks
from rag_server.modules.knowledge.parser import parse_to_document, text_to_blocks
from rag_server.modules.knowledge.query_processor import (
    aprocess_query,
    check_guard,
    detect_query_types,
    extract_question_segment,
    normalize_query,
    process_query,
)
from rag_server.modules.knowledge.rerank import (
    DashScopeReranker,
    LexicalReranker,
    LocalReranker,
    RerankConfig,
    RerankError,
    RerankItem,
    RerankQuotaError,
)
from rag_server.modules.knowledge.retriever import KnowledgeRetriever, RetrievalOptions
from rag_server.modules.knowledge.splitter import (
    StructuredSplitOptions,
    build_search_text,
    split_document,
)
from rag_server.modules.knowledge.store import KnowledgeHit

# ── 结构解析与切分 ──


def test_document_ir_blocks_and_structural_chunks() -> None:
    md = (
        "# 标题一\n\n导语说明。\n\n## 2.3 指标口径\n\n"
        + "这是第一句。" * 40
        + "\n\n| 指标 | 目标 |\n| --- | --- |\n"
        + "\n".join(f"| 指标{i} | 目标值{i} |" for i in range(30))
        + "\n\n```python\nprint('a')\nprint('b')\n```\n\n"
        + "Q: 怎么报销？\nA: 在财务系统提交。\n"
    )
    ir = parse_to_document(md.encode("utf-8"), "doc.md", title="测试文档")
    types = [b.type for b in ir.blocks]
    assert "heading" in types and "table" in types and "code" in types and "faq" in types
    chunks = split_document(
        ir,
        StructuredSplitOptions(target_tokens=120, max_tokens=200, overlap_tokens=20),
    )
    assert chunks
    # 无标题孤块:每个 chunk 都有正文,且标题/章节进入 section_path
    assert all(c.chunk_type != "heading_only" for c in chunks)
    assert any("2.3 指标口径" in c.section_path for c in chunks)
    # 表格分块重复表头
    table_chunks = [c for c in chunks if c.chunk_type == "table"]
    assert len(table_chunks) >= 2
    assert all("指标 | 目标" in c.content for c in table_chunks)
    # FAQ 保持 Q+A 同块
    faq_chunks = [c for c in chunks if c.chunk_type == "faq"]
    assert len(faq_chunks) == 1 and "Q: 怎么报销？" in faq_chunks[0].content
    assert "A: 在财务系统提交。" in faq_chunks[0].content
    # search_text 包含标题与章节,content 不重复拼标题
    assert chunks[0].search_text.startswith("测试文档")
    assert "测试文档" not in chunks[0].content
    # 单块 token 不超过上限(硬兜底允许极小误差)
    assert max(c.token_count for c in chunks) <= 200 * 4


def test_chinese_sentence_boundary_and_search_text_dedupe() -> None:
    text = "第一句完整内容。" * 30
    blocks = text_to_blocks(text)
    ir = SimpleNamespace(title="中文标题", blocks=blocks)
    chunks = split_document(
        ir, StructuredSplitOptions(target_tokens=30, max_tokens=40, overlap_tokens=0)
    )
    assert len(chunks) > 1
    # 切分落在句界:每块应以中文句号结尾(除最后一块)
    for chunk in chunks[:-1]:
        assert chunk.content.endswith("。")
    st = build_search_text("标题", "章节", "正文", include_title=True, include_section_path=True)
    assert st == "标题\n章节\n正文"
    assert build_search_text("", "", "正文") == "正文"
    assert build_search_text("标题", "", "标题\n正文") == "标题\n正文"


# ── 查询理解与守卫 ──


def test_query_processor_off_passthrough_and_normalization() -> None:
    q = "  Aspirin   inhibits PGE2? "
    out_off = process_query(q, mode="off")
    assert out_off.retrieval_query == "Aspirin   inhibits PGE2?"
    out_rule = process_query("  @小王   请问  报销多久内提交？ ".strip(), mode="rule")
    assert out_rule.retrieval_query == "请问 报销多久内提交？"
    assert normalize_query("@bot 查看  PGE2") == "查看 PGE2"
    # 长消息仅抽问题句
    long_msg = "背景资料。" * 80 + "最后我想问：Kubernetes 的 Service 有哪些类型？"
    seg, extracted = extract_question_segment(long_msg, max_chars=80)
    assert extracted is True
    assert "Service" in seg and len(seg) <= 80


def test_query_type_detection_and_multi_turn_rule_rewrite() -> None:
    assert detect_query_types("Aspirin does not inhibit PGE2?")[0] == "negation_polarity"
    assert detect_query_types("MDA5 and NOX2 difference")[0] == "multi_gold"
    qtype, tags = detect_query_types("TNF-α 的作用是什么")
    assert "entity_abbr" in tags and qtype == "entity_abbr"
    history = [{"role": "user", "content": "Kubernetes Service 有哪些类型？"}]
    out = process_query("它的默认类型是什么？", history=history, mode="rule")
    assert out.query_type == "multi_turn"
    assert "Kubernetes Service" in out.retrieval_query or "类型" in out.retrieval_query
    assert out.history_used == 1


def test_guard_negation_number_entity_and_quoted() -> None:
    assert check_guard("aspirin does not inhibit PGE2 at 5%", "aspirin not inhibit PGE2 5%")["ok"]
    bad = check_guard("aspirin does not inhibit PGE2", "aspirin inhibits PGE2")
    assert bad["ok"] is False and any("negation_lost" in f for f in bad["failures"])
    added = check_guard("aspirin inhibits PGE2", "aspirin does not inhibit PGE2")
    assert added["ok"] is False and any("negation_added" in f for f in added["failures"])
    lost_num = check_guard("reduce risk by 50%", "reduce risk")
    assert any("number_lost" in f for f in lost_num["failures"])


class _RewriteLLM:
    def __init__(self, content: str, *, delay: float = 0.0) -> None:
        self.content = content
        self.delay = delay

    async def chat(self, messages: list[dict[str, Any]]) -> Any:
        if self.delay:
            await asyncio.sleep(self.delay)
        return SimpleNamespace(content=self.content, prompt_tokens=10, completion_tokens=5)


async def test_async_query_rewrite_llm_guard_timeout_and_cache() -> None:
    good = '{"query_type":"multi_turn","standalone_query":"Kubernetes Service 类型 它的默认类型是什么",' \
           '"variants":["Service 默认类型"],"reason":"standalone"}'
    llm = _RewriteLLM(good)
    history = [{"role": "user", "content": "Kubernetes Service 有哪些类型？"}]
    out = await aprocess_query("它的类型是什么", history=history, mode="llm", llm=llm)
    assert out.retrieval_query.startswith("Kubernetes Service")
    assert out.tokens == 15 and out.rewrite_calls == 1
    cached = await aprocess_query("它的类型是什么", history=history, mode="llm", llm=llm)
    assert cached.reason.endswith("cache_hit") and cached.rewrite_calls == 0

    bad_llm = _RewriteLLM('{"standalone_query":"aspirin inhibits PGE2","reason":"x"}')
    fallback = await aprocess_query("aspirin does not inhibit PGE2", mode="llm", llm=bad_llm)
    assert fallback.retrieval_query == "aspirin does not inhibit PGE2"
    assert fallback.fallback_used is True
    assert "guard_failed" in fallback.reason

    slow_llm = _RewriteLLM(good, delay=0.2)
    timeout_out = await aprocess_query(
        "它是什么", history=history, mode="llm", llm=slow_llm, timeout_ms=50
    )
    assert timeout_out.fallback_used is True and "llm_timeout" in timeout_out.reason


class _CaptureRewriteLLM:
    def __init__(self, content: str) -> None:
        self.content = content
        self.kwargs: dict[str, Any] = {}
        self.chat_model = "qwen3.5:4b"

    async def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        self.kwargs = kwargs
        return SimpleNamespace(content=self.content, prompt_tokens=7, completion_tokens=3)


async def test_llm_rewrite_passes_model_params_and_unchanged_is_not_fallback() -> None:
    same = '{"query_type":"fact_lookup","standalone_query":"Aspirin inhibits PGE2",' \
           '"variants":[],"reason":"no_change_needed"}'
    capture = _CaptureRewriteLLM(same)
    out = await aprocess_query(
        "Aspirin inhibits PGE2",
        mode="llm",
        llm=capture,
        llm_model="qwen3.5:4b",
        temperature=0.0,
        max_tokens=512,
        disable_thinking=True,
    )
    assert capture.kwargs.get("model") == "qwen3.5:4b"
    assert capture.kwargs.get("temperature") == 0.0
    assert capture.kwargs.get("max_tokens") == 512
    assert capture.kwargs.get("extra_body") == {"reasoning_effort": "none"}
    assert out.retrieval_query == "Aspirin inhibits PGE2"
    assert out.fallback_used is False
    assert "unchanged" in out.reason
    assert out.llm_used is True and out.tokens == 10
    trace = out.to_trace(include_text=True)
    assert trace["llm_model"] == "qwen3.5:4b" and trace["changed"] is False


def test_eval_spec_preserves_zero_overlap_and_records_postprocess_rewrite_fields() -> None:
    dataset_row = SimpleNamespace(slug="beir-scifact", version="1.1", schema_version="3.0", task="retrieval", status="capability", language="en")
    fixture = {
        "retrieval": {"k_values": [1, 3, 5, 10], "retrieval_cutoff": 10},
        "primary_metric": "ndcg@10",
        "seed_hash": "hash",
        "corpus_count": 10,
    }
    llm = SimpleNamespace(chat_model="qwen3.5:9b", embed_model="qwen3-embedding:0.6b")
    settings = SimpleNamespace(
        chunk_size=800,
        chunk_overlap=100,
        milvus_collection="c",
        milvus_vector_size=1024,
        knowledge_chunk_target_tokens=500,
        knowledge_chunk_max_tokens=800,
        knowledge_chunk_overlap_tokens=50,
        knowledge_bm25_analyzer="english",
        knowledge_query_rewrite_model="qwen3.5:4b",
        knowledge_query_rewrite_timeout_ms=2000,
        knowledge_query_rewrite_max_chars=300,
        knowledge_query_rewrite_history_turns=4,
        knowledge_query_rewrite_cache_ttl_s=3600,
        knowledge_query_rewrite_temperature=0.0,
        knowledge_query_rewrite_max_tokens=512,
        knowledge_query_rewrite_disable_thinking=True,
        eval_case_concurrency=1,
        eval_answer_temperature=0.0,
        rag_top_k=6,
    )
    spec = build_eval_spec(
        dataset_row=dataset_row,
        fixture=fixture,
        cases=[{"case_key": "1"}],
        adapter="production_knowledge",
        effective_adapter="production_knowledge",
        options={
            "mode": "hybrid",
            "chunker_version": "splitter-v2",
            "include_title": True,
            "include_section_path": True,
            "chunk_target_tokens": 500,
            "chunk_max_tokens": 800,
            "chunk_overlap_tokens": 0,
            "packing_enabled": True,
            "packing_max_chars": 2000,
            "per_doc_max_chars": 1200,
            "query_rewrite_mode": "llm",
        },
        trials=1,
        llm=llm,
        settings=settings,
    )
    assert spec["index"]["chunk_overlap_tokens"] == 0
    assert spec["index"]["chunk_target_tokens"] == 500
    assert spec["postprocess"]["per_doc_max_chars"] == 1200
    assert spec["postprocess"]["mmr_lambda"] == 0.7
    assert spec["query"]["rewrite_model"] == "qwen3.5:4b"
    assert spec["query"]["rewrite_timeout_ms"] == 2000
    assert spec["query"]["rewrite_max_tokens"] == 512
    assert spec["query"]["rewrite_disable_thinking"] is True
    assert len(spec["query"]["rewrite_prompt_sha"]) == 16
    assert spec["generation"]["answer_model"] == "qwen3.5:9b"


def test_production_target_chunk_plan_uses_spec_chunk_params(tmp_path: Any) -> None:
    from rag_server.modules.evals.targets import ProductionKnowledgeTarget
    from rag_server.modules.knowledge.parser import parse_to_document
    from rag_server.modules.knowledge.splitter import StructuredSplitOptions, split_document

    text = " ".join(f"Sentence number {i} discusses biomaterials in detail." for i in range(30))
    corpus = [{"id": "d1", "title": "Doc Title", "text": text}]
    spec = {
        "index": {
            "chunker_version": "splitter-v2",
            "parser_version": "document-ir-v2",
            "chunk_target_tokens": 60,
            "chunk_max_tokens": 100,
            "chunk_overlap_tokens": 10,
            "include_title": True,
            "include_section_path": True,
            "index_version": "v1",
        },
        "retrieval": {"mode": "dense"},
    }
    settings = SimpleNamespace(
        chunk_size=800,
        chunk_overlap=100,
        knowledge_chunk_target_tokens=999,
        knowledge_chunk_max_tokens=999,
        knowledge_chunk_overlap_tokens=999,
        milvus_vector_size=1024,
        eval_vector_cache_dir=str(tmp_path),
        knowledge_bm25_analyzer="english",
        knowledge_rerank_enabled=False,
        milvus_collection="c",
    )
    llm = SimpleNamespace(embed_model="qwen3-embedding:0.6b")
    target = ProductionKnowledgeTarget(
        llm=llm,
        settings=settings,  # type: ignore[arg-type]
        session_factory=None,  # type: ignore[arg-type]
        knowledge_repo=None,  # type: ignore[arg-type]
        agent_repo=None,  # type: ignore[arg-type]
        store=None,  # type: ignore[arg-type]
        corpus=corpus,
        fixture={},
        spec=spec,
        dataset_slug="fp-test",
        dataset_version="1.0",
        dataset_seed_hash="seed",
    )
    plan = target._build_chunk_plan()
    expected = split_document(
        parse_to_document(text.encode(), "d1.md", title="Doc Title"),
        StructuredSplitOptions(target_tokens=60, max_tokens=100, overlap_tokens=10, include_title=True, include_section_path=True),
    )
    assert [p["content"] for p in plan] == [d.content for d in expected]
    assert [p["search_text"] for p in plan] == [d.search_text for d in expected]
    fp_a = target._index_fingerprint()
    spec2 = {**spec, "index": {**spec["index"], "chunk_max_tokens": 120}}
    target2 = ProductionKnowledgeTarget(
        llm=llm,
        settings=settings,  # type: ignore[arg-type]
        session_factory=None,  # type: ignore[arg-type]
        knowledge_repo=None,  # type: ignore[arg-type]
        agent_repo=None,  # type: ignore[arg-type]
        store=None,  # type: ignore[arg-type]
        corpus=corpus,
        fixture={},
        spec=spec2,
        dataset_slug="fp-test",
        dataset_version="1.0",
        dataset_seed_hash="seed",
    )
    assert target2._index_fingerprint() != fp_a


async def test_gold_evidence_override_applies_derived_quotes(tmp_path: Any) -> None:
    import json as _json

    from rag_server.modules.evals.runner import _apply_gold_evidence_override

    path = tmp_path / "gold_evidence_v2.json"
    path.write_text(
        _json.dumps(
            {
                "version": "v2-test",
                "derived_at": "2026-12-20T00:00:00+08:00",
                "source_evidence_entries": 2,
                "matched_evidence_entries": 1,
                "unmatched_evidence_entries": 1,
                "coverage": 0.5,
                "evidence_policy": "quote-only",
                "cases": {"1": [{"doc_id": "d1", "quote": "q1"}]},
            }
        ),
        encoding="utf-8",
    )
    cases = [{"case_key": "1", "gold_evidence": [{"doc_id": "d1", "chunk_index": 9}]}, {"case_key": "2", "gold_evidence": [{"doc_id": "d2"}]}]
    meta = _apply_gold_evidence_override(cases, {"gold_evidence_override_path": str(path)})
    assert meta is not None and meta["cases_covered"] == 1 and meta["matched_evidence_entries"] == 1
    assert cases[0]["gold_evidence"] == [{"doc_id": "d1", "quote": "q1"}]
    assert cases[1]["gold_evidence"] == [{"doc_id": "d2"}]


# ── 后处理/打包 ──


def _chunk(cid: int, doc: str, content: str, score: float) -> SimpleNamespace:
    return SimpleNamespace(
        chunk_id=cid,
        doc_id=doc,
        content=content,
        score=score,
        title=f"title-{doc}",
        kb_id=1,
        kb_name="kb",
        source_type="doc",
        source_id=1,
    )


def test_packer_doc_cap_dedup_budget_and_citations() -> None:
    chunks = [
        _chunk(1, "d1", "alpha alpha content", 0.9),
        _chunk(2, "d1", "alpha alpha content", 0.8),  # 同文档重复正文
        _chunk(3, "d1", "other chunk same doc", 0.7),
        _chunk(4, "d2", "beta content " * 10, 0.6),
        _chunk(5, "d3", "gamma content " * 10, 0.5),
    ]
    packed = pack_chunks(chunks, PackerOptions(max_chunks_per_doc=1))
    assert [c.chunk_id for c in packed.chunks] == [1, 4, 5]
    assert packed.stats["dedup_dropped"] >= 1 and packed.stats["doc_cap_dropped"] == 1
    assert packed.citation_bounds_ok is True
    assert [c["chunk_id"] for c in packed.citations] == [1, 4, 5]
    budget = pack_chunks(chunks, PackerOptions(budget_max_chars=120, per_doc_max_chars=120))
    assert budget.chunks[0].chunk_id == 1
    assert budget.stats["budget_dropped"] >= 1
    assert budget.citation_bounds_ok is True
    assert {c["chunk_id"] for c in budget.citations} <= {
        c.chunk_id for c in budget.chunks
    }


# ── Rerank ──


def test_lexical_reranker_and_dashscope_mock_transport() -> None:
    cfg = RerankConfig(enabled=True, provider="lexical", top_n=2)
    items = [
        RerankItem(chunk_id=1, doc_id="d1", title="cancer", content="unrelated text"),
        RerankItem(chunk_id=2, doc_id="d2", title="aspirin", content="aspirin does not inhibit PGE2"),
    ]
    out = asyncio.run(LexicalReranker(cfg).rerank("does aspirin inhibit PGE2", items, top_n=2))
    assert out.ordered_chunk_ids[0] == 2 and out.used and not out.fallback

    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            200,
            json={
                "output": {
                    "results": [
                        {"index": 1, "relevance_score": 0.9},
                        {"index": 0, "relevance_score": 0.1},
                        {"index": 99, "relevance_score": 5.0},
                    ]
                },
                "usage": {"total_tokens": 42},
            },
        )

    async def run() -> Any:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        reranker = DashScopeReranker(
            RerankConfig(enabled=True, provider="dashscope", model="qwen3-rerank", top_n=2),
            client=client,
        )
        try:
            return await reranker.rerank("q", items, top_n=2)
        finally:
            await client.aclose()

    res = asyncio.run(run())
    assert res.ordered_chunk_ids == [2, 1]
    assert res.tokens == 42 and res.calls == 1 and len(calls) == 1


def test_local_reranker_v1_rerank_payload_and_usage() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = __import__("json").loads(request.content.decode("utf-8"))
        calls.append(body)
        return httpx.Response(
            200,
            json={
                "model": "Qwen3-Reranker-0.6B",
                "usage": {"prompt_tokens": 12, "total_tokens": 12},
                "results": [
                    {"index": 0, "relevance_score": 0.1},
                    {"index": 1, "relevance_score": 0.9},
                ],
            },
        )

    items = [
        RerankItem(chunk_id=1, doc_id="d1", title="t1", content="c1"),
        RerankItem(chunk_id=2, doc_id="d2", title="t2", content="c2"),
    ]

    async def run() -> Any:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        reranker = LocalReranker(
            RerankConfig(
                enabled=True,
                provider="local",
                model="Qwen3-Reranker-0.6B",
                base_url="http://127.0.0.1:18081/v1/rerank",
                top_n=2,
            ),
            client=client,
        )
        try:
            return await reranker.rerank("q", items, top_n=2)
        finally:
            await client.aclose()

    res = asyncio.run(run())
    assert res.ordered_chunk_ids == [2, 1]
    assert res.provider == "local" and res.model == "Qwen3-Reranker-0.6B"
    assert res.tokens == 12 and res.calls == 1 and not res.fallback
    assert calls and calls[0]["query"] == "q" and calls[0]["top_n"] == 2
    assert "documents" in calls[0] and calls[0]["model"] == "Qwen3-Reranker-0.6B"


def test_dashscope_rerank_retry_quota_and_timeout() -> None:
    items = [RerankItem(chunk_id=1, doc_id="d1", title="t", content="c")]

    def make_rerank(handler: Any) -> Any:
        async def run() -> Any:
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            reranker = DashScopeReranker(
                RerankConfig(enabled=True, top_n=1, timeout_ms=50, max_attempts=3),
                client=client,
            )
            try:
                return await reranker.rerank("q", items, top_n=1)
            finally:
                await client.aclose()

        return run()

    attempts = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(429, text="Throttling.Request rate limit exceeded")
        return httpx.Response(
            200,
            json={"output": {"results": [{"index": 0, "relevance_score": 0.5}]}},
        )

    res = asyncio.run(make_rerank(flaky))
    assert res.ordered_chunk_ids == [1] and res.attempts == 2

    quota_attempts = {"n": 0}

    def quota(request: httpx.Request) -> httpx.Response:
        quota_attempts["n"] += 1
        return httpx.Response(403, text="Arrearage: account is not in good standing")

    with pytest.raises(RerankQuotaError):
        asyncio.run(make_rerank(quota))
    assert quota_attempts["n"] == 1

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    with pytest.raises(RerankError):
        asyncio.run(make_rerank(slow))


def test_dashscope_rerank_quota_trips_circuit_breaker() -> None:
    calls = {"n": 0}

    def quota(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(400, json={"code": "Arrearage", "message": "Access denied"})

    async def run() -> None:
        client = httpx.AsyncClient(transport=httpx.MockTransport(quota))
        reranker = DashScopeReranker(RerankConfig(enabled=True, top_n=1), client=client)
        items = [RerankItem(chunk_id=1, doc_id="d1", title="t", content="c")]
        try:
            with pytest.raises(RerankQuotaError):
                await reranker.rerank("q", items, top_n=1)
            # 熔断后再次调用不再发 HTTP
            with pytest.raises(RerankQuotaError):
                await reranker.rerank("q", items, top_n=1)
        finally:
            await client.aclose()

    asyncio.run(run())
    assert calls["n"] == 1


def test_retriever_propagates_quota_error_even_with_fail_open() -> None:
    from rag_server.modules.knowledge.rerank import RerankQuotaError

    class _QuotaReranker:
        config = RerankConfig(enabled=True, top_n=10, fail_open=True)

        async def rerank(self, query: str, items: list[Any], *, top_n: int | None = None) -> Any:
            raise RerankQuotaError("Arrearage")

    repo = _FakeRepo(_rows())
    store = _FakeStore([KnowledgeHit(1, 1, 12, 0, 0.9)])
    fake_reranker = _QuotaReranker()
    retriever = KnowledgeRetriever(
        repo=repo, llm=_FakeLLM(), store=store, reranker=fake_reranker  # type: ignore[arg-type]
    )

    async def run() -> Any:
        return await retriever.retrieve(
            1,
            [1],
            "q",
            10,
            options=RetrievalOptions(
                rerank=RerankConfig(enabled=True, fail_open=True),
                query_rewrite_mode="off",
            ),
        )

    with pytest.raises(RerankQuotaError):
        asyncio.run(run())


# ── 生产检索器:hybrid/融合/后处理/fail-open/trace ──


class _FakeRepo:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = {r.id: r for r in rows}

    async def list_owned_kb_ids(self, owner: int, kb_ids: Any) -> list[int]:
        return sorted({int(k) for k in kb_ids})

    async def get_agent_authorized_kb_ids(self, *, agent_id: int, owner_user_id: int) -> list[int]:
        return [1]

    async def get_chunks_by_ids(self, *, kb_ids: Any, chunk_ids: list[int]) -> list[Any]:
        return [self.rows[c] for c in chunk_ids if c in self.rows]

    async def get_source_titles(self, *, kb_ids: Any, source_type: str, source_ids: list[int]) -> dict[int, str]:
        return {sid: f"标题{sid}" for sid in source_ids}

    async def get_kb_names(self, kb_ids: Any) -> dict[int, str]:
        return {int(k): "库" for k in kb_ids}

    async def list_chunks_by_source(self, *, kb_id: int, source_type: str, source_id: int) -> list[Any]:
        return [r for r in self.rows.values() if r.source_id == source_id]


class _FakeStore:
    def __init__(self, dense: list[KnowledgeHit], sparse: list[KnowledgeHit] | None = None) -> None:
        self.dense = dense
        self.sparse = sparse or []
        self.sparse_calls: list[dict[str, Any]] = []

    async def search_authorized(self, owner: int, kb_ids: Any, vector: list[float], top_k: int) -> list[KnowledgeHit]:
        return self.dense[:top_k]

    async def search_authorized_sparse(self, owner: int, kb_ids: Any, text: str, top_k: int) -> list[KnowledgeHit]:
        self.sparse_calls.append({"owner": owner, "kb_ids": list(kb_ids), "text": text, "top_k": top_k})
        return self.sparse[:top_k]


class _FakeLLM:
    embed_model = "fake-embed"
    chat_model = "fake-chat"

    def __init__(self) -> None:
        self.embed_calls: list[str] = []

    async def embed(self, inputs: list[str]) -> list[list[float]]:
        self.embed_calls.append(inputs[0])
        return [[0.1, 0.2]]


def _rows() -> list[Any]:
    return [
        SimpleNamespace(
            id=10, kb_id=1, source_type="doc", source_id=1, chunk_index=0,
            content="aspirin inhibits PGE2 production", doc_id="d1",
            section_path="药理学", chunk_type="paragraph",
        ),
        SimpleNamespace(
            id=11, kb_id=1, source_type="doc", source_id=1, chunk_index=1,
            content="second chunk of d1", doc_id="d1",
            section_path="", chunk_type="paragraph",
        ),
        SimpleNamespace(
            id=12, kb_id=1, source_type="doc", source_id=2, chunk_index=0,
            content="unrelated cancer cells", doc_id="d2",
            section_path="", chunk_type="paragraph",
        ),
    ]


def test_retriever_hybrid_weighted_fusion_doc_cap_and_trace() -> None:
    repo = _FakeRepo(_rows())
    dense = [
        KnowledgeHit(1, 1, 10, 0, 0.9),
        KnowledgeHit(1, 1, 11, 1, 0.8),
        KnowledgeHit(1, 1, 12, 0, 0.7),
    ]
    sparse = [
        KnowledgeHit(1, 1, 12, 0, 5.0),
        KnowledgeHit(1, 1, 10, 0, 4.0),
    ]
    store = _FakeStore(dense, sparse)
    llm = _FakeLLM()
    retriever = KnowledgeRetriever(repo=repo, llm=llm, store=store)  # type: ignore[arg-type]

    async def run() -> tuple[list[Any], dict[str, Any], list[Any]]:
        trace: dict[str, Any] = {}
        opts = RetrievalOptions(
            mode="hybrid",
            candidate_k=10,
            rrf_k=60,
            dense_weight=0.7,
            bm25_weight=0.3,
            fusion="rrf",
            max_chunks_per_doc=1,
            query_rewrite_mode="off",
        )
        res = await retriever.retrieve(1, [1], "aspirin inhibits PGE2", 10, trace_out=trace, options=opts)
        trace2: dict[str, Any] = {}
        opts2 = RetrievalOptions(
            mode="hybrid",
            candidate_k=10,
            dense_weight=0.5,
            bm25_weight=0.5,
            fusion="doc_rrf",
            max_chunks_per_doc=1,
            query_rewrite_mode="off",
        )
        res2 = await retriever.retrieve(1, [1], "aspirin inhibits PGE2", 10, trace_out=trace2, options=opts2)
        return res, trace, res2

    results, trace, results_doc = asyncio.run(run())
    assert [c.chunk_id for c in results] == [10, 12]
    assert trace["mode"] == "hybrid" and trace["route_counts"] == {"dense": 3, "bm25": 2}
    assert trace["packing"]["citation_bounds_ok"] is True
    assert "candidate_doc_ids" in trace and len(trace["candidate_doc_ids"]) == 2
    assert trace["timings_ms"]["rewrite"] >= 0 and "rerank" in trace["timings_ms"]
    assert [c.chunk_id for c in results_doc] == [10, 12]
    assert store.sparse_calls[0]["text"] == "aspirin inhibits PGE2"


def test_retriever_rerank_fail_open_and_fail_closed() -> None:
    class _BrokenReranker:
        config = RerankConfig(enabled=True, top_n=10)

        async def rerank(self, query: str, items: list[Any], *, top_n: int | None = None) -> Any:
            raise RerankError("boom")

    repo = _FakeRepo(_rows())
    dense = [
        KnowledgeHit(1, 1, 12, 0, 0.9),
        KnowledgeHit(1, 1, 10, 0, 0.8),
    ]
    store = _FakeStore(dense)
    llm = _FakeLLM()
    retriever = KnowledgeRetriever(repo=repo, llm=llm, store=store)  # type: ignore[arg-type]

    async def run(fail_open: bool) -> tuple[list[Any], dict[str, Any]]:
        trace: dict[str, Any] = {}
        cfg = RerankConfig(enabled=True, provider="dashscope", model="qwen3-rerank", fail_open=fail_open)
        res = await retriever.retrieve(
            1,
            [1],
            "q",
            10,
            trace_out=trace,
            options=RetrievalOptions(rerank=cfg, query_rewrite_mode="off"),
        )
        return res, trace

    results, trace = asyncio.run(run(True))
    assert [c.chunk_id for c in results] == [12, 10]
    assert trace["rerank"]["fallback"] is True and trace["rerank"]["used"] is False
    assert trace["degraded"]["degraded"] is True

    with pytest.raises(RerankError):
        asyncio.run(run(False))


def test_retriever_legacy_dense_behavior_unchanged() -> None:
    repo = _FakeRepo(_rows())
    dense = [
        KnowledgeHit(1, 1, 12, 0, 0.9),
        KnowledgeHit(1, 1, 10, 0, 0.8),
    ]
    store = _FakeStore(dense)
    llm = _FakeLLM()
    retriever = KnowledgeRetriever(repo=repo, llm=llm, store=store)  # type: ignore[arg-type]

    async def run() -> tuple[list[Any], dict[str, Any]]:
        trace: dict[str, Any] = {}
        res = await retriever.retrieve(1, [1], " 原创 query ", 2, trace_out=trace)
        return res, trace

    results, trace = asyncio.run(run())
    assert [c.chunk_id for c in results] == [12, 10]
    assert llm.embed_calls == ["原创 query"]
    assert trace["candidates"] == 2 and trace["hydrated"] == 2
    assert store.sparse_calls == []


# ── eval_spec 新字段 ──


def test_eval_spec_records_optimization_fields() -> None:
    settings = SimpleNamespace(
        chunk_size=800,
        chunk_overlap=100,
        rag_top_k=6,
        milvus_vector_size=1024,
        milvus_collection="knowledge_base_chunks",
        knowledge_collection_v2="",
        knowledge_bm25_analyzer="english",
        eval_answer_temperature=0.0,
        eval_case_concurrency=3,
    )
    dataset_row = SimpleNamespace(
        slug="beir-scifact", version="1.1", schema_version="3.0",
        status="capability", language="en", task="retrieval",
    )
    llm = SimpleNamespace(embed_model="text-embedding-v4", chat_model="deepseek-chat")
    fixture = {"seed_hash": "abc", "corpus_count": 10, "retrieval": {"k_values": [1, 3, 5, 10], "retrieval_cutoff": 10}}
    spec = build_eval_spec(
        dataset_row=dataset_row,
        fixture=fixture,
        cases=[{"case_key": "1"}],
        adapter="production_knowledge",
        effective_adapter="production_knowledge",
        options={
            "mode": "hybrid",
            "include_title": True,
            "candidate_k": 50,
            "max_chunks_per_doc": 1,
            "fusion": "doc_rrf",
            "dense_weight": 0.7,
            "bm25_weight": 0.3,
            "query_rewrite_mode": "rule",
            "rerank": {"enabled": True, "provider": "dashscope", "model": "qwen3-rerank", "top_n": 50},
        },
        trials=1,
        llm=llm,
        settings=settings,
    )
    assert spec["index"]["index_version"] == "v2"
    assert spec["index"]["collection"] == "knowledge_base_chunks_v2"
    assert spec["index"]["include_title"] is True
    assert spec["retrieval"]["dense_weight"] == 0.7
    assert spec["retrieval"]["max_chunks_per_doc"] == 1
    assert spec["retrieval"]["fusion"] == "doc_rrf"
    assert spec["rerank"]["enabled"] is True and spec["rerank"]["model"] == "qwen3-rerank"
    assert spec["query"]["rewrite_mode"] == "rule"
    assert spec["postprocess"]["max_chunks_per_doc"] == 1
    from rag_server.modules.evals.spec import compute_spec_hash

    expected = dict(spec)
    expected["target"] = {k: v for k, v in spec["target"].items() if k != "spec_hash"}
    assert spec["spec_hash"] == compute_spec_hash(expected)
    assert spec["target"]["spec_hash"] == spec["spec_hash"]
