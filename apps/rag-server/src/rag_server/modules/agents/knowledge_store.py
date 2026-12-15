"""Agent 知识向量存储(Milvus 集合 agent_knowledge_chunks)。

字段: id(VARCHAR PK) / vector(FLOAT_VECTOR) / agent_id(INT64) / chunk_id(INT64) /
chunk_index(INT64)。

纪律:
- search_by_agent 是 Agent 知识检索的唯一出口,agent_id 过滤写死在这一层(参数先转 int);
- 启动 ensure_collection 幂等(建集合 + 索引 + load);已存在时校验向量维度,不一致启动报错;
- pymilvus 是同步客户端 → 统一 asyncio.to_thread 包装。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from pymilvus import CollectionSchema, DataType, FieldSchema, MilvusClient
from pymilvus.milvus_client.index import IndexParams

logger = logging.getLogger("rag_server.agents.knowledge_store")


@dataclass(frozen=True)
class KnowledgePoint:
    """写入向量库的一个点:主键(vector_id) + 向量 + 标量负载。"""

    id: str
    vector: list[float]
    agent_id: int
    chunk_id: int
    chunk_index: int


@dataclass(frozen=True)
class KnowledgeHit:
    """检索命中:chunk_id 回查 PG 原文 + 相似度分。"""

    chunk_id: int
    chunk_index: int
    agent_id: int
    score: float


class AgentKnowledgeStore:
    def __init__(
        self,
        *,
        address: str,
        token: str = "",
        collection: str = "agent_knowledge_chunks",
        vector_size: int,
        metric_type: str = "COSINE",
    ) -> None:
        normalized = address if "://" in address else f"http://{address}"
        self._client = MilvusClient(uri=normalized, token=token or None)
        self._collection = collection
        self._vector_size = vector_size
        self._metric = metric_type

    @property
    def collection(self) -> str:
        return self._collection

    # 【RAG-03】幂等地准备 Milvus 向量集合,保证启动后检索可用。
    #
    # 【执行流程】先 has_collection 判断集合是否存在;不存在就定义字段(id/vector/agent_id/chunk_id/chunk_index)
    # 和 AUTOINDEX 索引并创建(consistency_level=Strong 表示写入后立刻可见);已存在就调 _verify_dimension
    # 核对向量维度与配置 milvus_vector_size 一致,不一致直接抛错阻止启动;最后 load_collection 把集合加载进内存
    # ——pymilvus 是同步客户端,统一用 asyncio.to_thread 丢到线程池执行,避免阻塞事件循环。
    async def ensure_collection(self) -> None:
        """幂等:不存在则建集合 + 索引;已存在则校验维度;无论新建与否都确保已 load。"""
        has = await asyncio.to_thread(self._client.has_collection, self._collection)
        if not has:
            fields = [
                FieldSchema(name="id", dtype=DataType.VARCHAR, is_primary=True, max_length=64),
                FieldSchema(name="vector", dtype=DataType.FLOAT_VECTOR, dim=self._vector_size),
                FieldSchema(name="agent_id", dtype=DataType.INT64),
                FieldSchema(name="chunk_id", dtype=DataType.INT64),
                FieldSchema(name="chunk_index", dtype=DataType.INT64),
            ]
            index_params = IndexParams()
            index_params.add_index(
                field_name="vector", index_type="AUTOINDEX", metric_type=self._metric
            )

            def _create() -> None:
                self._client.create_collection(
                    collection_name=self._collection,
                    schema=CollectionSchema(fields=fields),
                    index_params=index_params,
                    consistency_level="Strong",
                )

            await asyncio.to_thread(_create)
            logger.info("Milvus collection %s 已创建(dim=%s)", self._collection, self._vector_size)
        else:
            await self._verify_dimension()
        await asyncio.to_thread(self._client.load_collection, self._collection)

    async def _verify_dimension(self) -> None:
        """已存在集合:读取向量字段维度,与配置不一致则启动报错。"""
        desc: Any = await asyncio.to_thread(self._client.describe_collection, self._collection)
        if not isinstance(desc, dict):
            return
        raw_fields = desc.get("fields")
        if not isinstance(raw_fields, list):
            return
        for raw_field in raw_fields:
            if not isinstance(raw_field, dict) or raw_field.get("name") != "vector":
                continue
            raw_params = raw_field.get("params")
            raw_dim: Any = (
                raw_params.get("dim") if isinstance(raw_params, dict) else raw_field.get("dim")
            )
            if raw_dim is None:
                return
            try:
                existing_dim = int(raw_dim)
            except (TypeError, ValueError):
                return
            if existing_dim != self._vector_size:
                raise RuntimeError(
                    f"Milvus collection {self._collection} 向量维度不一致: "
                    f"现有 dim={existing_dim}, 配置 milvus_vector_size={self._vector_size}"
                    "(请更换集合名或重建集合)"
                )
            return

    # 【RAG-36】把一批知识分片向量批量写入(upsert)Milvus,按主键幂等。
    #
    # 【执行流程】空列表直接返回;否则把每个 KnowledgePoint 转成 Milvus 行字典(id 为主键,vector 为向量,
    # agent_id/chunk_id/chunk_index 为标量负载,供后续过滤与回查),用 asyncio.to_thread 调同步客户端 upsert。
    # upsert 是"主键存在就覆盖、不存在就插入",配合集合 Strong 一致,函数返回后新向量即可被检索到。
    async def upsert_chunks(self, points: list[KnowledgePoint]) -> None:
        """批量写入(upsert 按主键幂等;集合 Strong 一致,返回后即可检索)。"""
        if not points:
            return
        data = [
            {
                "id": p.id,
                "vector": p.vector,
                "agent_id": int(p.agent_id),
                "chunk_id": int(p.chunk_id),
                "chunk_index": int(p.chunk_index),
            }
            for p in points
        ]
        await asyncio.to_thread(self._client.upsert, self._collection, data)

    # 【RAG-37】按 agent_id 强制过滤做向量相似检索,是 Agent 知识隔离的唯一检索出口。
    #
    # 【执行流程】先校验 agent_id 为正整数、top_k 至少为 1;再在 search 里写死 filter="agent_id == N"
    # (隔离写死在这一层,调用方无法绕过),检索字段只回传 chunk_id/chunk_index/agent_id;
    # 最后把 Milvus 返回的距离 score 与字段组装成 KnowledgeHit 列表返回(score 供后续排序与参考资料标注)。
    async def search_by_agent(
        self, agent_id: int, vector: list[float], top_k: int
    ) -> list[KnowledgeHit]:
        """向量检索,强制按 agent_id 过滤——Agent 知识隔离的唯一出口。"""
        safe_agent_id = int(agent_id)
        if safe_agent_id <= 0:
            raise ValueError("agent_id 必须为正整数")
        safe_top_k = max(1, int(top_k))

        def _search() -> list[Any]:
            return list(
                self._client.search(
                    collection_name=self._collection,
                    data=[vector],
                    limit=safe_top_k,
                    filter=f"agent_id == {safe_agent_id}",
                    output_fields=["agent_id", "chunk_id", "chunk_index"],
                    search_params={"metric_type": self._metric},
                )
            )

        results = await asyncio.to_thread(_search)
        hits: list[KnowledgeHit] = []
        for raw in results[0] if results else []:
            entity = raw.get("entity", {})
            hits.append(
                KnowledgeHit(
                    chunk_id=int(entity["chunk_id"]),
                    chunk_index=int(entity["chunk_index"]),
                    agent_id=int(entity["agent_id"]),
                    score=float(raw.get("distance", 0.0)),
                )
            )
        return hits

    async def delete_by_ids(self, vector_ids: list[str]) -> None:
        """按向量主键批量删除(删条目/文档/摄取重试清场)。"""
        if not vector_ids:
            return
        await asyncio.to_thread(self._client.delete, self._collection, ids=list(vector_ids))

    async def delete_by_agent(self, agent_id: int) -> None:
        """删除某 Agent 的全部知识向量(删除 Agent 时清理)。"""
        safe_agent_id = int(agent_id)
        await asyncio.to_thread(
            self._client.delete, self._collection, filter=f"agent_id == {safe_agent_id}"
        )
        logger.info("已清理 Agent 知识向量 agent=%s", safe_agent_id)

    async def ping(self) -> None:
        """健康检查:列集合(会发起一次 gRPC 调用)。"""
        await asyncio.to_thread(self._client.list_collections)
