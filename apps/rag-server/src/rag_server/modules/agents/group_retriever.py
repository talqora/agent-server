# ruff: noqa: RUF001
"""L5 查询组装器:分层摘要 / L2 原文片段 / L4 时序事实 / 线程 多路召回 + 深搜 + 证据格式化。

只读、无状态;所有读取按 conversation_id + scope_id 强过滤(群隔离)。
"""

# 入口索引见 main.py 的 RAG 链路索引(RAG-187..RAG-193)。

from __future__ import annotations

import asyncio
import logging
from typing import Any

from rag_server.modules.agents.pipeline import lexical_score, terms
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.agents.group_retriever")

_DEEP_SEARCH_HINTS = ("所有", "全部", "列出", "枚举", "最早", "最后", "每次", "谁还提过", "原话")


# 【RAG-187】把任意值转成 int,失败返回 default。
#
# 【执行流程】try int(value),TypeError/ValueError 时返回传入的 default(默认 0)。
def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class GroupMemoryRetriever:
    # 【RAG-188】保存 L5 群记忆检索的存储、配置、LLM 与向量库依赖。
    #
    # 【执行流程】把 store/settings/llm/vector_store 存到实例属性;不建立连接、不做校验。
    def __init__(
        self,
        *,
        store: Any,
        settings: Settings,
        llm: Any | None = None,
        vector_store: Any | None = None,
    ) -> None:
        self._store = store
        self._settings = settings
        self._llm = llm
        self._vector_store = vector_store

    # 【RAG-189】读取 active 摘要节点并按查询词面与层级加权打分排序。
    #
    # 【执行流程】调 store.list_active_summary_nodes(limit=300);对每个节点拼 title/content/structured 做 lexical_score,
    # 原文包含 query 加 0.5、level>=1 加 0.05;按分数降序与 seq_to 倒序返回(分数,节点)列表。
    async def _summary_channel(
        self, scope_id: str, conversation_id: str, q_terms: set[str], q_low: str
    ) -> list[tuple[float, dict[str, Any]]]:
        nodes = await self._store.list_active_summary_nodes(
            scope_id, conversation_id=conversation_id, limit=300
        )
        scored: list[tuple[float, dict[str, Any]]] = []
        for node in nodes:
            content = f"{node.get('title','')} {node.get('content','')} {node.get('structured','')}"
            score = lexical_score(q_terms, content)
            if q_low and q_low in content.lower():
                score += 0.5
            level = int(node.get("level", 0))
            if level >= 1:
                score += 0.05  # 高层概览略微加权
            scored.append((score, node))
        scored.sort(key=lambda x: (-x[0], -int(x[1].get("seq_to") or 0)))
        return scored

    # 【RAG-190】用词面与向量双路召回 L2 原文分块并合并分数,返回(排序结果, 是否为空)。
    #
    # 【执行流程】按 l5_deep_search_max_chunks 上限取 active 分块做 lexical_score 打分;向量库与 LLM 都存在时
    # embed(query) 后 search,回查正文按 0.6*向量分+词面分合并,异常降级为纯词面;按分数与 seq_from 排序返回。
    #
    # 【潜在问题/优化方向】向量检索降级只记 warn 仍返回词面结果,不把降级原因带回调用方;
    # 另外向量 top_k 复用了深搜 chunk 上限,召回数量可能过大。
    async def _chunk_channel(
        self, conversation_id: str, q_terms: set[str], query: str
    ) -> tuple[list[tuple[float, dict[str, Any]]], bool]:
        chunks = await self._store.list_chunks(
            conversation_id, status="active",
            limit=max(50, int(getattr(self._settings, "l5_deep_search_max_chunks", 500))),
        )
        scored: dict[str, tuple[float, dict[str, Any]]] = {}
        for chunk in chunks:
            score = lexical_score(q_terms, chunk.get("content", ""))
            if score > 0:
                scored[chunk["chunk_id"]] = (score, chunk)
        if self._vector_store is not None and self._llm is not None:
            try:
                vectors = await self._llm.embed(query)
                vector = vectors[0] if vectors else []
                hits = await self._vector_store.search(
                    conversation_id, vector,
                    max(1, int(getattr(self._settings, "l5_deep_search_max_chunks", 500))),
                )
                hit_ids = [str(h["chunk_id"]) for h in hits if h.get("chunk_id")]
                by_id = {c["chunk_id"]: c for c in await self._store.get_chunks_by_ids(hit_ids)}
                for hit in hits:
                    cid = str(hit.get("chunk_id") or "")
                    chunk = by_id.get(cid)
                    if chunk is None:
                        continue
                    vec_score = max(0.0, min(1.0, float(hit.get("score", 0.0))))
                    old = scored.get(cid)
                    new_score = 0.6 * vec_score + (old[0] if old else 0.0)
                    scored[cid] = (new_score, chunk)
            except Exception:
                logger.warning("L2 向量检索降级为纯词面 conv=%s", conversation_id, exc_info=True)
        ordered = sorted(scored.values(), key=lambda x: (-x[0], int(x[1].get("seq_from") or 0)))
        return ordered, len(ordered) == 0

    # 【RAG-191】读取 active 事实并按词面、置信度、来源保护属性打分排序。
    #
    # 【执行流程】调 store.list_active_facts(conversation_id, agent_id);拼 subject/predicate/object/canonical_text 算词面分,
    # query 命中加 0.4、置信度乘 0.1、owner_protected 或 owner 创建加 0.1;按分数降序返回。
    async def _fact_channel(
        self, conversation_id: str, agent_id: int, q_terms: set[str], q_low: str
    ) -> list[tuple[float, dict[str, Any]]]:
        facts = await self._store.list_active_facts(conversation_id, agent_id)
        scored: list[tuple[float, dict[str, Any]]] = []
        for fact in facts:
            content = f"{fact.get('subject','')} {fact.get('predicate','')} {fact.get('object','')} {fact.get('canonical_text','')}"
            score = lexical_score(q_terms, content)
            if q_low and q_low in content.lower():
                score += 0.4
            score += 0.1 * float(fact.get("confidence") or 0)
            if fact.get("owner_protected") or fact.get("created_by_kind") == "owner":
                score += 0.1
            scored.append((score, fact))
        scored.sort(key=lambda x: -x[0])
        return scored

    # 【RAG-192】读取线程列表并按标题/摘要/结构化内容打分排序。
    #
    # 【执行流程】调 store.list_threads(limit=100);拼 title/summary/structured 算词面分,原文命中查询加 0.3、
    # active 线程加 0.05;按分数降序返回(分数, 线程)列表。
    async def _thread_channel(
        self, scope_id: str, conversation_id: str, q_terms: set[str], q_low: str
    ) -> list[tuple[float, dict[str, Any]]]:
        threads = await self._store.list_threads(scope_id, conversation_id, limit=100)
        scored: list[tuple[float, dict[str, Any]]] = []
        for thread in threads:
            content = f"{thread.get('title','')} {thread.get('summary','')} {thread.get('structured','')}"
            score = lexical_score(q_terms, content)
            if q_low and q_low in content.lower():
                score += 0.3
            if thread.get("status") == "active":
                score += 0.05
            scored.append((score, thread))
        scored.sort(key=lambda x: -x[0])
        return scored

    # 【RAG-193】并发执行摘要/分块/事实/线程四路召回,按配置选 topK 并做深搜补召回与证据格式化。
    #
    # 【执行流程】先用 terms(query) 提词;用 asyncio.gather 并行跑四个通道,单通道异常记入 degraded 后返回空;
    # 按各 topK 过滤分数>0 的结果;若全空/最高分低于阈值/query 含枚举提示词则触发深搜扩大词面扫描 L2 分块;
    # 最后把选中项格式化成带来源 seq 的 evidence_lines 与 cited_sources/counts 返回。
    #
    # 【潜在问题/优化方向】触发深搜时放宽词面扫描但不补齐向量召回;四路召回没有按总字符预算裁剪,
    # 最终注入量由 prompts.build_messages 再截断,可能丢失靠后的来源。
    async def retrieve(
        self,
        *,
        agent_id: int,
        group_id: int,
        conversation_id: str,
        query: str,
    ) -> dict[str, Any]:
        settings = self._settings
        scope_id = f"{int(agent_id)}:{int(group_id)}"
        q_terms = terms(query)
        q_low = str(query or "").strip().lower()
        degraded: list[str] = []

        # 【RAG-229】包住单个 L5 召回通道的异常,失败登记降级通道名并返回 None。
        #
        # 【执行流程】await 传入的协程(coro);抛异常时把通道名加入 degraded 列表,
        # 记 warning 日志后返回 None,不向外抛出。
        async def _safe(name: str, coro: Any) -> Any:
            try:
                return await coro
            except Exception:
                degraded.append(name)
                logger.warning("L5 通道失败 channel=%s scope=%s", name, scope_id, exc_info=True)
                return None

        summary_res, chunk_res, fact_res, thread_res = await asyncio.gather(
            _safe("summary_tree", self._summary_channel(scope_id, conversation_id, q_terms, q_low)),
            _safe("raw_chunks", self._chunk_channel(conversation_id, q_terms, query)),
            _safe("facts", self._fact_channel(conversation_id, int(agent_id), q_terms, q_low)),
            _safe("threads", self._thread_channel(scope_id, conversation_id, q_terms, q_low)),
        )
        summary_scored = summary_res or []
        chunk_scored, chunks_empty = chunk_res if chunk_res is not None else ([], True)
        fact_scored = fact_res or []
        thread_scored = thread_res or []

        top_summary = int(getattr(settings, "l5_summary_nodes_top_k", 4))
        top_chunks = int(getattr(settings, "l5_chunks_top_k", 5))
        top_facts = int(getattr(settings, "l5_facts_top_k", 8))
        top_threads = int(getattr(settings, "l5_threads_top_k", 3))
        selected_summary = [n for s, n in summary_scored[:top_summary] if s > 0]
        selected_chunks = [c for s, c in chunk_scored[:top_chunks] if s > 0]
        selected_facts = [f for s, f in fact_scored[:top_facts] if s > 0]
        selected_threads = [t for s, t in thread_scored[:top_threads] if s > 0]

        # 深搜:召回为空/低分/枚举思考时,扩大词面扫描 L2 原文并在不足时补摘要/事实
        best_score = max(
            [s for s, _ in summary_scored[:1]]
            + [s for s, _ in chunk_scored[:1]]
            + [s for s, _ in fact_scored[:1]]
            + [s for s, _ in thread_scored[:1]]
            + [0.0]
        )
        hints = any(h in query for h in _DEEP_SEARCH_HINTS)
        deep_triggered = bool(getattr(settings, "l5_deep_search_enabled", True)) and (
            not (selected_summary or selected_chunks or selected_facts or selected_threads)
            or best_score < float(getattr(settings, "l5_deep_search_score_threshold", 0.05))
            or hints
        )
        deep_scanned = 0
        if deep_triggered:
            expanded_terms = set(q_terms)
            for token in str(query).replace("?", " ").replace("？", " ").split():
                if len(token) >= 2:
                    expanded_terms |= terms(token)
            try:
                all_chunks = await self._store.list_chunks(
                    conversation_id, status="active",
                    limit=max(1, int(getattr(settings, "l5_deep_search_max_chunks", 500))),
                )
                deep_scanned = len(all_chunks)
                existing_ids = {c["chunk_id"] for c in selected_chunks}
                extra: list[tuple[float, dict[str, Any]]] = []
                for chunk in all_chunks:
                    if chunk["chunk_id"] in existing_ids:
                        continue
                    score = lexical_score(expanded_terms, chunk.get("content", ""))
                    if score > 0:
                        extra.append((score, chunk))
                extra.sort(key=lambda x: -x[0])
                selected_chunks.extend(c for _s, c in extra[: max(0, top_chunks - len(selected_chunks))])
            except Exception:
                degraded.append("deep_search")
                logger.warning("L5 深搜失败 scope=%s", scope_id, exc_info=True)

        evidence_lines: list[str] = []
        cited: list[dict[str, Any]] = []
        for node in selected_summary:
            line = (
                f"[分层摘要 seq={node['seq_from']}..{node['seq_to']} level={node['level']} "
                f"标题={node.get('title') or '-'}] {node.get('content','')}"
            )
            key_facts = (node.get("structured") or {}).get("key_facts") or []
            if key_facts:
                facts_text = "; ".join(
                    f"{f.get('text','')}(seq={f.get('seq')})" if f.get("seq") else str(f.get("text", ""))
                    for f in key_facts[:4]
                )
                if facts_text:
                    line += f" | 关键事实: {facts_text}"
            evidence_lines.append(line)
            cited.append(
                {
                    "layer": "summary_tree", "id": node["id"],
                    "seq_from": node["seq_from"], "seq_to": node["seq_to"],
                }
            )
        for chunk in selected_chunks:
            evidence_lines.append(
                f"[群消息原文 seq={chunk['seq_from']}..{chunk['seq_to']} chunk={chunk['chunk_id']}] "
                f"{chunk.get('content','')}"
            )
            cited.append(
                {
                    "layer": "raw_chunks", "id": chunk["chunk_id"],
                    "seq_from": chunk["seq_from"], "seq_to": chunk["seq_to"],
                }
            )
        for fact in selected_facts:
            evidence_lines.append(
                f"[群事实 {fact.get('fact_type','fact')} 来源seq={fact.get('source_seq_from')}.."
                f"{fact.get('source_seq_to') or fact.get('source_seq_from')} 置信度={fact.get('confidence',0):.2f}] "
                f"{fact.get('canonical_text','')}"
            )
            cited.append(
                {
                    "layer": "facts", "id": fact["id"],
                    "seq_from": fact.get("source_seq_from"), "seq_to": fact.get("source_seq_to"),
                }
            )
        for thread in selected_threads:
            evidence_lines.append(
                f"[线程 标题={thread.get('title') or '-'} seq={thread.get('seq_from')}..{thread.get('seq_to')}] "
                f"{thread.get('summary','')}"
            )
            cited.append(
                {
                    "layer": "threads", "id": thread["id"],
                    "seq_from": thread.get("seq_from"), "seq_to": thread.get("seq_to"),
                }
            )
        return {
            "evidence_lines": evidence_lines,
            "cited_sources": cited,
            "counts": {
                "summary_nodes": len(selected_summary),
                "raw_chunks": len(selected_chunks),
                "facts": len(selected_facts),
                "threads": len(selected_threads),
            },
            "degraded_channels": degraded,
            "deep_search_triggered": bool(deep_triggered),
            "deep_search_scanned_chunks": deep_scanned,
            "channels_empty": {"raw_chunks": chunks_empty},
        }
