"""L2 群消息片段向量存储(Milvus collection group_message_chunks)。

只存向量与强过滤字段(conversation_id/seq_from/seq_to/chunker_version);正文与元数据
以 PG rag.message_chunks 为权威。检索必须带 conversation_id 过滤(群隔离)。
"""

# 入口索引见 main.py 的 RAG 链路索引(RAG-182..RAG-186)。

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from pymilvus import CollectionSchema, DataType, FieldSchema, MilvusClient
from pymilvus.milvus_client.index import IndexParams

logger = logging.getLogger("rag_server.knowledge.group_message_store")


@dataclass(frozen=True)
class GroupMessageVectorPoint:
    chunk_id: str
    vector: list[float]
    conversation_id: str
    seq_from: int
    seq_to: int
    chunker_version: int = 1


class GroupMessageVectorStore:
    # 【RAG-182】初始化 L2 群消息分块向量库的 Milvus 客户端与集合配置。
    #
    # 【执行流程】地址未带协议时补 http://;用 MilvusClient(uri, token) 建客户端,保存 collection、vector_size 与 metric_type;不在构造时连接校验。
    def __init__(
        self,
        *,
        address: str,
        token: str = "",
        collection: str = "group_message_chunks",
        vector_size: int,
        metric_type: str = "COSINE",
    ) -> None:
        normalized = address if "://" in address else f"http://{address}"
        self._client = MilvusClient(uri=normalized, token=token or None)
        self._collection = collection
        self._vector_size = vector_size
        self._metric = metric_type

    # 【RAG-183】幂等确保 group_message_chunks 集合存在且已加载。
    #
    # 【执行流程】先 has_collection 判断;不存在则定义 id/vector/conversation_id/seq_from/seq_to/chunker_version 字段,
    # 用 AUTOINDEX 建索引并 create_collection(consistency_level=Strong);最后 load_collection 加载到内存。
    #
    # 【潜在问题/优化方向】create_collection 里的 schema 维度用 vector_size,配置的 embedding 维度与已有集合不一致时不会报错校验,
    # 检索/写入时会失败;可参考知识库集合的维度校验逻辑。
    async def ensure_collection(self) -> None:
        has = await asyncio.to_thread(self._client.has_collection, self._collection)
        if not has:
            fields = [
                FieldSchema(name="id", dtype=DataType.VARCHAR, is_primary=True, max_length=128),
                FieldSchema(name="vector", dtype=DataType.FLOAT_VECTOR, dim=self._vector_size),
                FieldSchema(name="conversation_id", dtype=DataType.VARCHAR, max_length=128),
                FieldSchema(name="seq_from", dtype=DataType.INT64),
                FieldSchema(name="seq_to", dtype=DataType.INT64),
                FieldSchema(name="chunker_version", dtype=DataType.INT64),
            ]
            index_params = IndexParams()
            index_params.add_index(
                field_name="vector", index_type="AUTOINDEX", metric_type=self._metric
            )

            # 【RAG-243】在 asyncio.to_thread 中同步调用 Milvus 创建群消息集合。
            #
            # 【执行流程】用外层构造好的 fields 与 index_params 调 create_collection(consistency_level=Strong);
            # 同步函数由 to_thread 放到线程池执行,避免阻塞事件循环。
            def _create() -> None:
                self._client.create_collection(
                    collection_name=self._collection,
                    schema=CollectionSchema(fields=fields),
                    index_params=index_params,
                    consistency_level="Strong",
                )

            await asyncio.to_thread(_create)
            logger.info("Milvus collection %s 已创建(dim=%s)", self._collection, self._vector_size)
        await asyncio.to_thread(self._client.load_collection, self._collection)

    # 【RAG-184】把群消息分块向量点批量写入 Milvus(按主键覆盖)。
    #
    # 【执行流程】points 为空直接返回;按字段名组装 data 列表后在 asyncio.to_thread 里调 Milvus client.upsert 写入,
    # 不等待逐条结果。
    async def upsert(self, points: list[GroupMessageVectorPoint]) -> None:
        if not points:
            return
        data = [
            {
                "id": p.chunk_id,
                "vector": p.vector,
                "conversation_id": p.conversation_id,
                "seq_from": int(p.seq_from),
                "seq_to": int(p.seq_to),
                "chunker_version": int(p.chunker_version),
            }
            for p in points
        ]
        await asyncio.to_thread(self._client.upsert, self._collection, data)

    # 【RAG-185】在 Milvus 中按 conversation_id 强过滤做向量检索并返回命中列表。
    #
    # 【执行流程】top_k<=0 或 conversation_id 为空返回 [];构造 conversation_id == "..." 过滤表达式(内部转义引号),
    # 在 to_thread 中调 search 返回 id/score/seq_from/seq_to;取 results[0] 组装成字典列表。
    #
    # 【潜在问题/优化方向】过滤表达式通过转义引号拼接,若 conversation_id 含反斜杠等特殊字符可能破坏表达式;
    # 更稳妥的是用参数化或严格校验 ID 字符集。
    async def search(
        self, conversation_id: str, vector: list[float], top_k: int
    ) -> list[dict[str, Any]]:
        if top_k <= 0 or not conversation_id:
            return []
        safe_conv = str(conversation_id).replace('"', '\\"')
        filter_expr = f'conversation_id == "{safe_conv}"'

        # 【RAG-244】在 asyncio.to_thread 中同步调用 Milvus search 并返回结果列表。
        #
        # 【执行流程】用集合名、查询向量、limit=max(1, top_k)、conversation_id 过滤表达式、
        # output_fields 与 metric_type 调 client.search;把结果转 list 返回。
        def _search() -> list[Any]:
            return list(
                self._client.search(
                    collection_name=self._collection,
                    data=[vector],
                    limit=max(1, int(top_k)),
                    filter=filter_expr,
                    output_fields=["conversation_id", "seq_from", "seq_to", "chunker_version"],
                    search_params={"metric_type": self._metric},
                )
            )

        results = await asyncio.to_thread(_search)
        hits: list[dict[str, Any]] = []
        for raw in results[0] if results else []:
            hits.append(
                {
                    "chunk_id": str(raw.get("id", "")),
                    "score": float(raw.get("distance", 0.0)),
                    "seq_from": int(raw.get("entity", {}).get("seq_from", 0) or 0),
                    "seq_to": int(raw.get("entity", {}).get("seq_to", 0) or 0),
                }
            )
        return hits

    # 【RAG-186】按 chunk_id 列表从 Milvus 删除对应向量。
    #
    # 【执行流程】列表为空直接返回;在 to_thread 中调用 client.delete(ids=list(chunk_ids));不返回删除计数。
    async def delete_by_ids(self, chunk_ids: list[str]) -> None:
        if not chunk_ids:
            return
        await asyncio.to_thread(self._client.delete, self._collection, ids=list(chunk_ids))
