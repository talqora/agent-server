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
from collections.abc import Sequence
from dataclasses import dataclass

from agent_core.llm import LlmClient

from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.store import KnowledgeChunkStore

logger = logging.getLogger("rag_server.knowledge.retriever")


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
    ) -> list[RetrievedChunk]:
        """在当前用户自己的知识库范围内检索;非本人/未授权 KB 自动被过滤."""
        text = query.strip()
        if not text or top_k <= 0 or not kb_ids:
            return []
        allowed = await self._repo.list_owned_kb_ids(owner_user_id, kb_ids)
        if not allowed:
            return []
        vector = (await self._llm.embed([text]))[0]
        hits = await self._store.search_authorized(owner_user_id, allowed, vector, top_k)
        if not hits:
            return []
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

        results: list[RetrievedChunk] = []
        for hit in hits:
            if hit.owner_user_id != int(owner_user_id) or hit.kb_id not in allowed_set:
                continue
            row = by_id.get(hit.chunk_id)
            if row is None or int(row.kb_id) != hit.kb_id:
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
                    kb_id=int(row.kb_id),
                    kb_name=kb_names.get(int(row.kb_id), ""),
                )
            )
        results.sort(key=lambda item: item.score, reverse=True)
        return results

    # 【RAG-89】按 Agent 的显式授权知识库检索。
    #
    # 【执行流程】查 agent_knowledge_grants(同 owner+query)得 kb_ids;无授权直接返回空不访问 LLM/Milvus,否则走 retrieve。
    async def retrieve_for_agent(
        self, agent_id: int, owner_user_id: int, query: str, top_k: int
    ) -> list[RetrievedChunk]:
        """按 Agent 的显式授权知识库检索;无授权返回空,不访问 Milvus/LLM."""
        kb_ids = await self._repo.get_agent_authorized_kb_ids(
            agent_id=agent_id, owner_user_id=owner_user_id
        )
        if not kb_ids:
            return []
        return await self.retrieve(owner_user_id, kb_ids, query, top_k)
