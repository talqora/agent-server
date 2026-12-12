"""记忆向量读写(Milvus 集合 agent_memories,与聊天索引同构独立)。

幂等:主键 = memory 行 id 字符串(f"mem-{id}"),先写 PG 拿 id 再 upsert 向量;
删除走「软删行 + 删向量」双写(PG 行为权威,向量删失败不阻断)。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from pymilvus import CollectionSchema, DataType, FieldSchema, MilvusClient
from pymilvus.milvus_client.index import IndexParams

logger = logging.getLogger("rag_server.memory")

COLLECTION = "agent_memories"
MAX_CONTENT_CHARS = 2000


@dataclass(frozen=True)
class MemoryHit:
    memory_id: int
    kind: str
    content: str
    score: float


class MemoryStore:
    def __init__(
        self, *, address: str, token: str, vector_size: int, metric: str = "COSINE"
    ) -> None:
        normalized = address if "://" in address else f"http://{address}"
        self._client = MilvusClient(uri=normalized, token=token or None)
        self._vector_size = vector_size
        self._metric = metric

    async def ensure_collection(self) -> None:
        has = await asyncio.to_thread(self._client.has_collection, COLLECTION)
        if not has:
            fields = [
                FieldSchema(name="id", dtype=DataType.VARCHAR, is_primary=True, max_length=64),
                FieldSchema(name="vector", dtype=DataType.FLOAT_VECTOR, dim=self._vector_size),
                FieldSchema(name="user_id", dtype=DataType.INT64),
                FieldSchema(name="memory_id", dtype=DataType.INT64),
                FieldSchema(name="kind", dtype=DataType.VARCHAR, max_length=16),
                FieldSchema(name="content", dtype=DataType.VARCHAR, max_length=MAX_CONTENT_CHARS),
            ]
            index_params = IndexParams()
            index_params.add_index(
                field_name="vector", index_type="AUTOINDEX", metric_type=self._metric
            )

            def _create() -> None:
                self._client.create_collection(
                    collection_name=COLLECTION,
                    schema=CollectionSchema(fields=fields),
                    index_params=index_params,
                    consistency_level="Strong",
                )

            await asyncio.to_thread(_create)
            logger.info("Milvus collection %s 已创建(dim=%s)", COLLECTION, self._vector_size)
        await asyncio.to_thread(self._client.load_collection, COLLECTION)

    async def upsert_memory(
        self, *, embed: Any, user_id: int, memory_id: int, kind: str, content: str
    ) -> None:
        vector = (await embed(content[:MAX_CONTENT_CHARS]))[0]
        await asyncio.to_thread(
            self._client.upsert,
            COLLECTION,
            [
                {
                    "id": f"mem-{memory_id}",
                    "vector": vector,
                    "user_id": user_id,
                    "memory_id": memory_id,
                    "kind": kind,
                    "content": content[:MAX_CONTENT_CHARS],
                }
            ],
        )

    async def delete_memory(self, memory_id: int) -> None:
        await asyncio.to_thread(self._client.delete, COLLECTION, ids=[f"mem-{memory_id}"])

    async def clear_user(self, user_id: int) -> None:
        await asyncio.to_thread(self._client.delete, COLLECTION, filter=f"user_id == {user_id}")

    async def search(self, *, embed: Any, user_id: int, query: str, top_k: int) -> list[MemoryHit]:
        vector = (await embed(query))[0]

        def _search() -> list[Any]:
            return list(
                self._client.search(
                    collection_name=COLLECTION,
                    data=[vector],
                    limit=top_k,
                    filter=f"user_id == {user_id}",
                    output_fields=["memory_id", "kind", "content"],
                    search_params={"metric_type": self._metric},
                )
            )

        results = await asyncio.to_thread(_search)
        hits: list[MemoryHit] = []
        for raw in results[0] if results else []:
            entity = raw.get("entity", {})
            hits.append(
                MemoryHit(
                    memory_id=int(entity.get("memory_id") or 0),
                    kind=str(entity.get("kind", "")),
                    content=str(entity.get("content", ""))[:MAX_CONTENT_CHARS],
                    score=float(raw.get("distance", 0.0)),
                )
            )
        return hits
