"""Agent 知识检索:query embed → Milvus search_by_agent → PG 回查原文。

始终按 agent_id 过滤(Milvus 侧 search_by_agent 写死 + PG 回查再带 agent_id 条件),
确保一个 Agent 绝不检索到另一个 Agent 的知识。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from agent_core.llm import LlmClient

from rag_server.modules.agents.knowledge_store import AgentKnowledgeStore
from rag_server.modules.agents.repository import AgentRepository

logger = logging.getLogger("rag_server.agents.retriever")


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: int
    chunk_index: int
    content: str
    score: float
    source_type: str
    source_id: int
    title: str


class AgentKnowledgeRetriever:
    def __init__(
        self, *, repo: AgentRepository, llm: LlmClient, store: AgentKnowledgeStore
    ) -> None:
        self._repo = repo
        self._llm = llm
        self._store = store

    # 【RAG-38】把用户问题向量化,在 Milvus 召回分片,再回 PG 取原文与来源标题。
    #
    # 【执行流程】先去掉 query 首尾空白,空串或 top_k<=0 直接返回空;调 LLM embed(把文本转成向量)得到查询向量,
    # 交给 store.search_by_agent 做带 agent_id 过滤的向量检索;命中后按 chunk_id 批量查 PG 分片(同样带 agent_id
    # 防跨 Agent 回查),再按来源类型(text 条目 / doc 文档)批量取标题;最后过滤掉查不到的行、按 score 从高到低排序返回。
    async def retrieve(self, agent_id: int, query: str, top_k: int) -> list[RetrievedChunk]:
        text = query.strip()
        if not text or top_k <= 0:
            return []
        vector = (await self._llm.embed([text]))[0]
        hits = await self._store.search_by_agent(agent_id, vector, top_k)
        if not hits:
            return []
        chunk_ids = [h.chunk_id for h in hits]
        rows = await self._repo.get_chunks_by_ids(agent_id=agent_id, chunk_ids=chunk_ids)
        by_id = {int(row.id): row for row in rows}

        # 按分片类型/来源批量取标题(参考资料标注来源)
        titles: dict[tuple[str, int], str] = {}
        for source_type in ("text", "doc"):
            source_ids = [
                int(row.source_id) for row in by_id.values() if row.source_type == source_type
            ]
            if source_ids:
                mapping = await self._repo.get_source_titles(
                    source_type=source_type, source_ids=source_ids
                )
                for source_id, title in mapping.items():
                    titles[(source_type, source_id)] = title

        results: list[RetrievedChunk] = []
        for hit in hits:
            row = by_id.get(hit.chunk_id)
            if row is None or int(row.agent_id) != int(agent_id):
                continue
            results.append(
                RetrievedChunk(
                    chunk_id=int(row.id),
                    chunk_index=int(row.chunk_index),
                    content=row.content,
                    score=hit.score,
                    source_type=row.source_type,
                    source_id=int(row.source_id),
                    title=titles.get((row.source_type, int(row.source_id)), ""),
                )
            )
        results.sort(key=lambda item: item.score, reverse=True)
        return results
