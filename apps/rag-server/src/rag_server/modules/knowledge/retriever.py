"""知识库授权检索唯一出口:query embed → Milvus 授权过滤 → PG 回查正文与来源.

权限不变量:
- retrieve(owner, kb_ids, ...) 先用 owner 过滤候选 kb_ids(丢弃不存在/非本人 KB),
  再调用 store.search_authorized(owner, allowed_kbs, ...) 写死 Milvus filter,
  PG 回查同样限制 kb_id in allowed 并再次校验命中 owner;
- retrieve_for_agent 从 agent_knowledge_grants 解析授权集合(同 owner + permission=query),
  未授权返回空,绝不访问 Milvus;
- AgentResponder / 知识库对话 / 评测真实 Agent 目标全部复用本出口.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from agent_core.llm import LlmClient

from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.store import KnowledgeChunkStore

logger = logging.getLogger("rag_server.knowledge.retriever")


def _lexical_terms(text: str) -> set[str]:
    """检索扩展用的轻量词项: 英文/数字词(按非字母数字切分,含下划线拆分) + CJK 2-gram。"""
    low = str(text or "").lower()
    terms: set[str] = set()
    for match in re.findall(r"[a-z0-9]+", low):
        if len(match) >= 2:
            terms.add(match)
    for run in re.findall(r"[\u4e00-\u9fff]+", low):
        for i in range(len(run) - 1):
            terms.add(run[i : i + 2])
    return terms


def _lexical_overlap(query_terms: set[str], content: str, title: str) -> int:
    """标题词命中权重 4、正文命中权重 1;命中标题的插件官方文档优先于教程/示例分片。"""
    if not query_terms:
        return 0
    title_terms = _lexical_terms(title)
    content_terms = _lexical_terms(content)
    return 4 * len(query_terms & title_terms) + len(query_terms & content_terms)


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: int
    chunk_index: int
    content: str
    score: float
    source_type: str
    source_id: int
    title: str
    kb_id: int
    kb_name: str
    # 评测用稳定标识: 沙盒 corpus 文档 ID 与切片上下文 ID(doc_id#chunk_idx); 真实知识库可留空
    doc_id: str = ""
    context_id: str = ""


class KnowledgeRetriever:
    def __init__(
        self,
        *,
        repo: KnowledgeBaseRepository,
        llm: LlmClient,
        store: KnowledgeChunkStore,
    ) -> None:
        self._repo = repo
        self._llm = llm
        self._store = store

    # 【RAG-38】在已验证的知识库范围内做一次授权检索并回查 PG 正文与来源标题。
    #
    # 【执行流程】空 query/无 kb 返回空→用 owner 过滤候选 kb_ids→embed 查询向量→store.search_authorized 带 owner+kb 过滤→
    # 按 allowed 回查分片/来源标题/库名,再次校验命中归属后按分数降序返回。
    async def retrieve(
        self,
        owner_user_id: int,
        kb_ids: Sequence[int],
        query: str,
        top_k: int,
        *,
        expand_context: bool = False,
        trace_out: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        """在当前用户自己的知识库范围内检索;非本人/未授权 KB 自动被过滤.

        expand_context=True 时对命中文档做相邻分片扩展(例如属性表被切碎成多行 chunk 时,
        命中描述片段也能带出后面的默认值表格分片),并在扩展候选上做轻量词面重排。
        trace_out 非空时原地写入分阶段耗时/候选数/授权范围等诊断(不含正文)。
        """
        text = query.strip()
        if not text or top_k <= 0 or not kb_ids:
            return []
        trace = trace_out if trace_out is not None else {}
        t_start = time.perf_counter()
        allowed = await self._repo.list_owned_kb_ids(owner_user_id, kb_ids)
        trace["auth"] = {"owner_user_id": int(owner_user_id), "kb_ids": list(allowed), "authorized_kb_ids": list(allowed)}
        if not allowed:
            trace["timings_ms"] = {"total": int((time.perf_counter() - t_start) * 1000)}
            trace["candidates"] = 0
            trace["hydrated"] = 0
            return []
        t_embed = time.perf_counter()
        embed_out = self._llm.embed([text])
        embed_result = await embed_out if hasattr(embed_out, "__await__") else embed_out
        vector = embed_result[0]
        embed_ms = int((time.perf_counter() - t_embed) * 1000)
        t_search = time.perf_counter()
        hits = await self._store.search_authorized(owner_user_id, allowed, vector, top_k)
        search_ms = int((time.perf_counter() - t_search) * 1000)
        if not hits:
            trace["timings_ms"] = {
                "embed": embed_ms,
                "search": search_ms,
                "total": int((time.perf_counter() - t_start) * 1000),
            }
            trace["candidates"] = 0
            trace["hydrated"] = 0
            return []
        t_pg = time.perf_counter()
        allowed_set = set(allowed)
        chunk_ids = [h.chunk_id for h in hits]
        rows = await self._repo.get_chunks_by_ids(kb_ids=allowed, chunk_ids=chunk_ids)
        by_id = {int(row.id): row for row in rows}
        titles: dict[tuple[str, int], str] = {}
        for source_type in ("text", "doc"):
            source_ids = [
                int(row.source_id) for row in by_id.values() if row.source_type == source_type
            ]
            if source_ids:
                mapping = await self._repo.get_source_titles(
                    kb_ids=allowed, source_type=source_type, source_ids=source_ids
                )
                for source_id, title in mapping.items():
                    titles[(source_type, source_id)] = title
        kb_names = await self._repo.get_kb_names(allowed)
        pg_ms = int((time.perf_counter() - t_pg) * 1000)

        def _to_chunk(row: Any, score: float) -> RetrievedChunk:
            doc_id = str(getattr(row, "doc_id", "") or "")
            return RetrievedChunk(
                chunk_id=int(row.id),
                chunk_index=int(row.chunk_index),
                content=row.content,
                score=float(score),
                source_type=row.source_type,
                source_id=int(row.source_id),
                title=titles.get((row.source_type, int(row.source_id)), ""),
                kb_id=int(row.kb_id),
                kb_name=kb_names.get(int(row.kb_id), ""),
                doc_id=doc_id,
                context_id=f"{doc_id}#{int(row.chunk_index)}" if doc_id else "",
            )

        results: list[RetrievedChunk] = []
        dropped = 0
        for hit in hits:
            if hit.owner_user_id != int(owner_user_id) or hit.kb_id not in allowed_set:
                dropped += 1
                continue
            row = by_id.get(hit.chunk_id)
            if row is None or int(row.kb_id) != hit.kb_id:
                dropped += 1
                continue
            results.append(_to_chunk(row, hit.score))
        results.sort(key=lambda item: item.score, reverse=True)
        trace["timings_ms"] = {
            "embed": embed_ms,
            "search": search_ms,
            "pg": pg_ms,
            "total": int((time.perf_counter() - t_start) * 1000),
        }
        trace["candidates"] = len(hits)
        trace["hydrated"] = len(results)
        trace["dropped_by_hydrate_guard"] = dropped
        trace["top_scores"] = [round(float(h.score), 4) for h in hits[: min(10, len(hits))]]
        trace["filter"] = {
            "owner_user_id": int(owner_user_id),
            "allowed_kb_ids": list(allowed),
            "applied": True,
        }

        if expand_context and results:
            query_terms = _lexical_terms(text)
            # 对命中排名靠前的不同文档做相邻分片扩展(最多 4 个来源,每个命中 ±3 片)
            source_groups: dict[tuple[int, str, int], list[RetrievedChunk]] = {}
            for item in results:
                key = (item.kb_id, item.source_type, item.source_id)
                source_groups.setdefault(key, []).append(item)
            expanded: dict[int, RetrievedChunk] = {item.chunk_id: item for item in results}
            for source_key in list(source_groups)[:4]:
                kb_id, source_type, source_id = source_key
                try:
                    source_chunks = await self._repo.list_chunks_by_source(
                        kb_id=kb_id, source_type=source_type, source_id=source_id
                    )
                except Exception:
                    logger.warning("相邻分片扩展失败 source=%s", source_key, exc_info=True)
                    continue
                hit_indexes = {item.chunk_index for item in source_groups[source_key]}
                for row in source_chunks:
                    idx = int(row.chunk_index)
                    if (
                        int(row.id) not in expanded
                        and any(abs(idx - hit_idx) <= 3 for hit_idx in hit_indexes)
                    ):
                        anchor_score = max(
                            (item.score for item in source_groups[source_key]),
                            default=0.0,
                        )
                        expanded[int(row.id)] = _to_chunk(row, anchor_score * 0.95)
            if expanded:
                # 轻量词面重排: 标题命中权重 2、正文命中权重 1;再按原始向量分数决胜,
                # 让含默认值属性表的相邻分片排到前面;返回仍不超过 top_k 条。
                reranked = list(expanded.values())
                reranked.sort(
                    key=lambda item: (
                        _lexical_overlap(query_terms, item.content, item.title),
                        item.score,
                    ),
                    reverse=True,
                )
                results = reranked[: max(top_k, 1)]
        return results

    # 【RAG-89】按 Agent 的显式授权知识库检索。
    #
    # 【执行流程】查 agent_knowledge_grants(同 owner+query)得 kb_ids;无授权直接返回空不访问 LLM/Milvus,否则走 retrieve。
    async def retrieve_for_agent(
        self,
        agent_id: int,
        owner_user_id: int,
        query: str,
        top_k: int,
        *,
        expand_context: bool = False,
        trace_out: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        """按 Agent 的显式授权知识库检索;无授权返回空,不访问 Milvus/LLM."""
        kb_ids = await self._repo.get_agent_authorized_kb_ids(
            agent_id=agent_id, owner_user_id=owner_user_id
        )
        if trace_out is not None:
            trace_out["auth"] = {
                "agent_id": int(agent_id),
                "owner_user_id": int(owner_user_id),
                "kb_ids": list(kb_ids),
            }
        if not kb_ids:
            return []
        return await self.retrieve(
            owner_user_id,
            kb_ids,
            query,
            top_k,
            expand_context=expand_context,
            trace_out=trace_out,
        )
