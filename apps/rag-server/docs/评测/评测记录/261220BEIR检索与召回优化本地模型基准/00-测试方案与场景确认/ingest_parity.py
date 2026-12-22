#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""P0-INGEST: 真实业务导入路径 vs ProductionKnowledgeTarget 直建索引 样本一致性门禁。

真实导入路径：
  KnowledgeBaseService.upload_document(写 COS/LocalStack → PG document queued → Pulsar rag-runs)
  → rag-worker 消费 kb_knowledge_ingest → KnowledgeIngestion.ingest_document
    (从 COS 读原件 → parser DocumentIR → splitter-v2 → local Ollama embedding → PG chunks + Milvus v2)。
直建路径：
  ProductionKnowledgeTarget.prepare()（评测 worker 内直接 parser/splitter-v2/embed/PG+Milvus）。
对比（同一 40 篇代表性样本 doc，同标题/同 B0 切分参数/同模型）：
  chunks 数、每块 content/search_text 等字段哈希、逐文档 chunk 序列映射、20 个查询 top10 检索结果与指标。
已知生产边界（如实记录）：
  真实上传路径的 chunk.doc_id 保持 NULL（生产普通知识不依赖 BEIR corpus doc_id）；parity 脚本按
  source_id→document.filename 映射回 corpus doc_id 后比较检索结果/指标；B0 正式 run 使用直建索引，
  因此报告将披露“生产检索代码路径 + 样本级真实摄取一致性通过，未做全量 5183 篇真实上传”。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
from agent_core.queue import RunJobProducer  # noqa: E402

from rag_server.context import build_core, close_core  # noqa: E402
from rag_server.db.models import KnowledgeBaseChunk, KnowledgeBaseDocument  # noqa: E402
from rag_server.modules.agents.repository import AgentRepository  # noqa: E402
from rag_server.modules.evals.cache import CachedEmbeddingClient, EmbeddingCache, default_cache_dir  # noqa: E402
from rag_server.modules.evals.retrieval_metrics import compute_retrieval_metrics  # noqa: E402
from rag_server.modules.evals.targets import ProductionKnowledgeTarget, chunk_to_context  # noqa: E402
from rag_server.modules.knowledge.ingestion import KnowledgeIngestion  # noqa: E402
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository  # noqa: E402
from rag_server.modules.knowledge.rerank import rerank_config_from_settings  # noqa: E402
from rag_server.modules.knowledge.retriever import KnowledgeRetriever, RetrievalOptions  # noqa: E402
from rag_server.modules.knowledge.service import KnowledgeBaseService  # noqa: E402
from rag_server.settings import get_settings  # noqa: E402

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
SOLVE = Path(__file__).resolve().parent
DATASETS = Path("/Users/jaytu/agent-server/apps/rag-server/eval_datasets/beir-scifact")
OUT = ARCHIVE / "ingest_parity.json"
SAMPLE_DOCS = 40
SAMPLE_QUERIES = 20
SEED = 20261220


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def safe_filename(doc_id: str, title: str) -> str:
    clean = re.sub(r"[\\/:*?\"<>|\r\n\t]+", " ", title)
    clean = re.sub(r"\s+", " ", clean).strip()
    return f"{doc_id}__{clean[:180]}.txt"


def load_dataset() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, list[str]], dict[str, list[dict[str, Any]]]]:
    corpus = {str(r["id"]): r for r in (json.loads(l) for l in (DATASETS / "corpus.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())}
    cases = {str(r["case_key"]): r for r in (json.loads(l) for l in (DATASETS / "cases.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())}
    qrels: dict[str, list[str]] = {}
    for line in (DATASETS / "qrels.tsv").read_text(encoding="utf-8").splitlines()[1:]:
        if not line.strip():
            continue
        qid, doc_id, score = line.split("\t")
        if float(score) > 0:
            qrels.setdefault(qid, []).append(doc_id)
    gold = json.loads((SOLVE / "gold_evidence_v2.json").read_text(encoding="utf-8"))["cases"]
    return corpus, cases, qrels, gold


def chunk_signature(row: KnowledgeBaseChunk) -> dict[str, Any]:
    return {
        "chunk_index": int(row.chunk_index),
        "content_sha256": sha256_text(str(row.content or "")),
        "search_text_sha256": sha256_text(str(row.search_text or row.content or "")),
        "section_path": row.section_path,
        "chunk_type": row.chunk_type,
        "token_count": int(row.token_count or 0),
        "parser_version": row.parser_version,
        "chunker_version": row.chunker_version,
        "content_hash": row.content_hash,
    }


async def fetch_chunks(sf: Any, kb_id: int) -> list[KnowledgeBaseChunk]:
    async with sf() as session:
        res = await session.scalars(
            select(KnowledgeBaseChunk)
            .where(KnowledgeBaseChunk.kb_id == kb_id)
            .order_by(KnowledgeBaseChunk.source_id, KnowledgeBaseChunk.chunk_index)
        )
        return list(res)


async def main_async() -> int:
    settings = get_settings()
    t0 = time.time()
    corpus, cases, qrels, gold_v2 = load_dataset()
    rng = random.Random(SEED)
    # 选择 20 个查询（均匀覆盖 300 题）及其 gold docs + 额外随机 docs 到 40 篇
    all_keys = sorted(cases, key=lambda x: int(x))
    query_keys = [all_keys[i] for i in range(0, len(all_keys), max(1, len(all_keys) // SAMPLE_QUERIES))][:SAMPLE_QUERIES]
    selected_doc_ids: list[str] = []
    for q in query_keys:
        for d in qrels.get(q, []):
            if d in corpus and d not in selected_doc_ids:
                selected_doc_ids.append(d)
    remaining = [d for d in sorted(corpus, key=lambda x: int(x)) if d not in selected_doc_ids]
    while len(selected_doc_ids) < SAMPLE_DOCS and remaining:
        idx = rng.randrange(len(remaining))
        selected_doc_ids.append(remaining.pop(idx))
    selected_doc_ids = selected_doc_ids[:SAMPLE_DOCS]
    sample = []
    for doc_id in selected_doc_ids:
        doc = corpus[doc_id]
        filename = safe_filename(doc_id, str(doc.get("title") or ""))
        sample.append(
            {
                "doc_id": doc_id,
                "orig_title": str(doc.get("title") or ""),
                "filename": filename,
                "text": str(doc.get("text") or ""),
            }
        )
    sample_ids = [d["doc_id"] for d in sample]
    query_keys = [q for q in query_keys if set(qrels.get(q, [])) & set(sample_ids)]
    if len(query_keys) < 5:
        # 保底：按顺序补足含样本 gold 的查询
        for q in all_keys:
            if set(qrels.get(q, [])) & set(sample_ids) and q not in query_keys:
                query_keys.append(q)
            if len(query_keys) >= SAMPLE_QUERIES:
                break

    # 清理旧 parity KB（幂等复跑）
    engine = None
    ctx = await build_core(settings)
    producer = RunJobProducer(settings.pulsar_url, settings.pulsar_topic)
    await producer.start()
    result: dict[str, Any] = {
        "generatedAt": now(),
        "policy": "P0-INGEST 真实 upload/COS/Pulsar/rag-worker ingestion vs ProductionKnowledgeTarget 直建索引样本 parity",
        "sample": {"docs": len(sample), "queries": len(query_keys), "seed": SEED, "docIds": sample_ids, "queryKeys": query_keys},
        "settings_snapshot": {
            "chunker_version": settings.knowledge_chunker_version,
            "parser_version": settings.knowledge_parser_version,
            "chunk_target_tokens": settings.knowledge_chunk_target_tokens,
            "chunk_max_tokens": settings.knowledge_chunk_max_tokens,
            "chunk_overlap_tokens": settings.knowledge_chunk_overlap_tokens,
            "include_title": settings.knowledge_include_title,
            "include_section_path": settings.knowledge_include_section_path,
            "index_version": settings.knowledge_index_version,
            "embedding_model": settings.llm_embed_model,
            "bm25_analyzer": settings.knowledge_bm25_analyzer,
            "milvus_collection": settings.knowledge_collection_v2 or f"{settings.milvus_collection}_v2",
            "documents_s3_endpoint": settings.document_s3_endpoint,
            "documents_s3_bucket": settings.document_s3_bucket,
        },
        "checks": {},
    }
    try:
        sf = ctx.session_factory
        repo = KnowledgeBaseRepository(sf)
        agent_repo = AgentRepository(sf)
        ingestion = KnowledgeIngestion(
            repo=repo,
            llm=ctx.llm,
            store=ctx.knowledge_store,
            storage=ctx.document_storage,
            settings=settings,
        )
        service = KnowledgeBaseService(
            repo=repo,
            agent_repo=agent_repo,
            settings=settings,
            ingestion=ingestion,
            store=ctx.knowledge_store,
            document_storage=ctx.document_storage,
            producer=producer,
        )
        # ── 1) 直建索引（ProductionKnowledgeTarget，B0 参数）──
        spec = {
            "index": {
                "chunker_version": settings.knowledge_chunker_version,
                "parser_version": settings.knowledge_parser_version,
                "chunk_size": settings.chunk_size,
                "chunk_overlap": settings.chunk_overlap,
                "chunk_target_tokens": settings.knowledge_chunk_target_tokens,
                "chunk_max_tokens": settings.knowledge_chunk_max_tokens,
                "chunk_overlap_tokens": settings.knowledge_chunk_overlap_tokens,
                "include_title": settings.knowledge_include_title,
                "include_section_path": settings.knowledge_include_section_path,
                "index_version": settings.knowledge_index_version,
                "collection": settings.knowledge_collection_v2 or f"{settings.milvus_collection}_v2",
                "bm25_analyzer": settings.knowledge_bm25_analyzer,
            },
            "retrieval": {"mode": "hybrid"},
            "rerank": {"enabled": False},
            "options": {},
        }
        corpus_sample = [
            {"id": d["doc_id"], "title": d["filename"], "text": d["text"]} for d in sample
        ]
        direct_target = ProductionKnowledgeTarget(
            llm=ctx.llm,
            settings=settings,
            session_factory=sf,
            knowledge_repo=repo,
            agent_repo=agent_repo,
            store=ctx.knowledge_store,
            corpus=corpus_sample,
            fixture={},
            spec=spec,
            dataset_slug="__p0_ingest_direct__",
            dataset_version="20261220",
            dataset_seed_hash="p0-ingest-sample",
        )
        t_direct = time.perf_counter()
        await direct_target.prepare()
        direct_stats = dict(direct_target.prepare_stats)
        direct_kb_id = int(direct_stats["kb_id"])
        direct_agent_id = int(direct_stats["agent_id"])
        owner_id = int(direct_stats["owner_user_id"])

        # ── 2) 真实上传/摄取路径 ──
        base_name = f"__p0_ingest_real__:20261220:{int(time.time())}"
        base = await repo.create_base(owner_user_id=owner_id, name=base_name, description="P0-INGEST real upload parity")
        real_kb_id = int(base.id)
        real_agent = await agent_repo.create_agent(
            owner_user_id=owner_id,
            name=f"__p0_ingest_real_agent__:{int(time.time())}"[:64],
            avatar=None,
            description="P0-INGEST parity agent",
            instructions="",
            status="active",
        )
        real_agent_id = int(real_agent.id)
        await repo.replace_agent_grants(owner_user_id=owner_id, agent_id=real_agent_id, kb_ids=[real_kb_id])
        t_upload = time.perf_counter()
        upload_ids: list[int] = []
        for d in sample:
            data = await service.upload_document(
                owner_id,
                real_kb_id,
                filename=d["filename"],
                mime_type="text/plain",
                data=d["text"].encode("utf-8"),
            )
            upload_ids.append(int(data.get("documentId") or data.get("id") or data.get("document_id")))
        # 轮询直到全部 ready/failed
        deadline = time.time() + 420
        final_statuses: dict[int, str] = {}
        errors: dict[int, str] = {}
        while time.time() < deadline:
            async with sf() as session:
                rows = (
                    await session.scalars(
                        select(KnowledgeBaseDocument).where(KnowledgeBaseDocument.id.in_(upload_ids))
                    )
                ).all()
            final_statuses = {int(r.id): str(r.status) for r in rows}
            errors = {int(r.id): str(r.error_msg or "") for r in rows if r.error_msg}
            if final_statuses and all(s in ("ready", "failed") for s in final_statuses.values()):
                break
            await asyncio.sleep(2)
        real_upload_ms = int((time.perf_counter() - t_upload) * 1000)
        failed_docs = {k: v for k, v in final_statuses.items() if v != "ready"}
        if failed_docs:
            result["error"] = f"真实摄取存在未完成文档: {failed_docs} errors={errors}"
            OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(result["error"])
            return 1

        # 取两份 KB 的 chunks 与 documents 映射
        direct_chunks = await fetch_chunks(sf, direct_kb_id)
        real_chunks = await fetch_chunks(sf, real_kb_id)
        async with sf() as session:
            direct_docs = (
                await session.scalars(select(KnowledgeBaseDocument).where(KnowledgeBaseDocument.kb_id == direct_kb_id))
            ).all()
            real_docs = (
                await session.scalars(select(KnowledgeBaseDocument).where(KnowledgeBaseDocument.kb_id == real_kb_id))
            ).all()
        direct_doc_by_id = {int(r.id): r for r in direct_docs}
        real_doc_by_id = {int(r.id): r for r in real_docs}
        # name -> doc_id map
        filename_to_doc_id = {d["filename"]: d["doc_id"] for d in sample}
        # direct docs identified by filename (eval target sets filename=title=filename)
        direct_chunks_by_name: dict[str, list[KnowledgeBaseChunk]] = {}
        for c in direct_chunks:
            doc_row = direct_doc_by_id.get(int(c.source_id))
            name = str(doc_row.filename) if doc_row else f"missing:{c.source_id}"
            direct_chunks_by_name.setdefault(name, []).append(c)
        real_chunks_by_name: dict[str, list[KnowledgeBaseChunk]] = {}
        for c in real_chunks:
            doc_row = real_doc_by_id.get(int(c.source_id))
            name = str(doc_row.filename) if doc_row else f"missing:{c.source_id}"
            real_chunks_by_name.setdefault(name, []).append(c)
        per_doc: list[dict[str, Any]] = []
        all_doc_equal = True
        for d in sample:
            name = d["filename"]
            dc = sorted(direct_chunks_by_name.get(name, []), key=lambda c: int(c.chunk_index))
            rc = sorted(real_chunks_by_name.get(name, []), key=lambda c: int(c.chunk_index))
            dsig = [chunk_signature(c) for c in dc]
            rsig = [chunk_signature(c) for c in rc]
            equal = dsig == rsig
            all_doc_equal = all_doc_equal and equal and len(dc) > 0
            per_doc.append(
                {
                    "doc_id": d["doc_id"],
                    "filename": name,
                    "direct_chunks": len(dc),
                    "real_chunks": len(rc),
                    "chunk_signatures_equal": equal,
                    "direct_chunk_ids": [int(c.id) for c in dc],
                    "real_chunk_ids": [int(c.id) for c in rc],
                    "direct_doc_id_field": [c.doc_id for c in dc],
                    "real_doc_id_field": [c.doc_id for c in rc],
                    "content_sha256": [s["content_sha256"] for s in dsig],
                }
            )
        # real chunk id -> mapped corpus doc_id for metrics/compare
        real_chunk_doc_map: dict[int, str] = {}
        for name, chunks in real_chunks_by_name.items():
            doc_id = filename_to_doc_id.get(name, "")
            for c in chunks:
                real_chunk_doc_map[int(c.id)] = doc_id
        direct_chunk_doc_map: dict[int, str] = {int(c.id): str(c.doc_id or "") for c in direct_chunks}

        # ── 3) 同一 B0 检索配置对比 top10 ──
        cache = EmbeddingCache(
            default_cache_dir(settings) / "embeddings.sqlite3",
            embed_model=str(settings.llm_embed_model),
            dim=int(settings.milvus_vector_size),
        )
        cached_llm = CachedEmbeddingClient(ctx.llm, cache=cache)
        rerank_cfg = rerank_config_from_settings(
            settings,
            overrides={
                "enabled": True,
                "provider": "local",
                "model": "Qwen3-Reranker-0.6B",
                "base_url": "http://127.0.0.1:18081/v1/rerank",
                "top_n": 40,
                "timeout_ms": 3000,
                "fail_open": True,
                "concurrency": 4,
                "doc_max_chars": 2000,
            },
        )
        from rag_server.modules.knowledge.rerank import build_reranker  # noqa: E402

        reranker = build_reranker(rerank_cfg)
        retriever = KnowledgeRetriever(
            repo=repo, llm=cached_llm, store=ctx.knowledge_store, settings=settings, reranker=reranker
        )
        options = RetrievalOptions(
            mode="hybrid",
            candidate_k=20,
            rrf_k=60,
            dense_weight=1.0,
            bm25_weight=1.0,
            fusion="rrf",
            max_chunks_per_doc=1,
            adjacent_expand=0,
            mmr_enabled=False,
            rerank=rerank_cfg,
            query_rewrite_mode="rule",
            packing_enabled=False,
            packing_max_chars=0,
            per_doc_max_chars=1200,
        )
        query_results: list[dict[str, Any]] = []
        top10_all_equal = True
        metrics_direct_all: list[dict[str, Any]] = []
        metrics_real_all: list[dict[str, Any]] = []
        for qkey in query_keys:
            question = str(cases[qkey].get("question") or "")
            t_d = time.perf_counter()
            trace_d: dict[str, Any] = {}
            chunks_d = await retriever.retrieve_for_agent(
                direct_agent_id, owner_id, question, 10, trace_out=trace_d, options=options, include_query_text=True
            )
            lat_d = int((time.perf_counter() - t_d) * 1000)
            t_r = time.perf_counter()
            trace_r: dict[str, Any] = {}
            chunks_r = await retriever.retrieve_for_agent(
                real_agent_id, owner_id, question, 10, trace_out=trace_r, options=options, include_query_text=True
            )
            lat_r = int((time.perf_counter() - t_r) * 1000)
            ctx_d = [chunk_to_context(c, i) for i, c in enumerate(chunks_d, start=1)]
            ctx_r = [chunk_to_context(c, i) for i, c in enumerate(chunks_r, start=1)]
            for c in ctx_r:
                c["doc_id"] = real_chunk_doc_map.get(int(c["chunk_id"]), "")
                c["context_id"] = f"{c['doc_id']}#{c['chunk_index']}" if c["doc_id"] else ""
            sig_d = [(c["title"], sha256_text(str(c["content"])), round(float(c["score"]), 4)) for c in ctx_d]
            sig_r = [(c["title"], sha256_text(str(c["content"])), round(float(c["score"]), 4)) for c in ctx_r]
            docids_d = [c["doc_id"] for c in ctx_d]
            docids_r = [c["doc_id"] for c in ctx_r]
            equal_top = sig_d == sig_r and docids_d == docids_r
            top10_all_equal = top10_all_equal and equal_top
            rm_d = compute_retrieval_metrics(
                retrieved_contexts=ctx_d,
                relevant_doc_ids=qrels.get(qkey, []),
                gold_evidence=gold_v2.get(qkey, []),
                k_values=[1, 3, 5, 10],
            )
            rm_r = compute_retrieval_metrics(
                retrieved_contexts=ctx_r,
                relevant_doc_ids=qrels.get(qkey, []),
                gold_evidence=gold_v2.get(qkey, []),
                k_values=[1, 3, 5, 10],
            )
            metrics_direct_all.append(rm_d)
            metrics_real_all.append(rm_r)
            query_results.append(
                {
                    "queryKey": qkey,
                    "top10Equal": equal_top,
                    "directLatencyMs": lat_d,
                    "realLatencyMs": lat_r,
                    "directDocIds": docids_d,
                    "realDocIds": docids_r,
                    "directScores": [round(float(c["score"]), 4) for c in ctx_d],
                    "realScores": [round(float(c["score"]), 4) for c in ctx_r],
                    "directMetrics": {k: rm_d[k] for k in ("ndcg", "hit", "recall", "mandatory") if k in rm_d},
                    "realMetrics": {k: rm_r[k] for k in ("ndcg", "hit", "recall", "mandatory") if k in rm_r},
                    "metricsEqual": rm_d == rm_r,
                }
            )
        checks = {
            "allDocsChunksEqual": all_doc_equal,
            "chunkCountDirect": len(direct_chunks),
            "chunkCountReal": len(real_chunks),
            "chunkCountEqual": len(direct_chunks) == len(real_chunks),
            "allQueriesTop10Equal": top10_all_equal,
            "queryCount": len(query_keys),
            "queriesMetricsEqual": all(q["metricsEqual"] for q in query_results),
            "knownBoundary": "real ingestion chunks keep doc_id=NULL (production upload has no corpus doc_id); parity maps source_id->document.filename->corpus doc_id for top10/metrics comparison",
        }
        result.update(
            {
                "directKbId": direct_kb_id,
                "directAgentId": direct_agent_id,
                "realKbId": real_kb_id,
                "realAgentId": real_agent_id,
                "ownerUserId": owner_id,
                "directPrepareStats": {
                    k: direct_stats.get(k)
                    for k in ("chunks", "build_ms", "index_fingerprint", "collection", "chunker_version", "include_title", "include_section_path")
                },
                "realPath": {
                    "baseName": base_name,
                    "uploadedDocs": len(upload_ids),
                    "uploadAndIngestMs": real_upload_ms,
                    "documentStatuses": final_statuses,
                    "chunkCount": len(real_chunks),
                },
                "perDoc": per_doc,
                "queryResults": query_results,
                "checks": checks,
                "elapsedSeconds": round(time.time() - t0, 1),
                "passed": bool(
                    all_doc_equal
                    and len(direct_chunks) == len(real_chunks)
                    and top10_all_equal
                    and all(q["metricsEqual"] for q in query_results)
                ),
            }
        )
    finally:
        try:
            await producer.close()
        except Exception:
            pass
        await close_core(ctx)
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"passed": result.get("passed"), "checks": result.get("checks"), "out": str(OUT)}, ensure_ascii=False, indent=2))
    return 0 if result.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_async()))
