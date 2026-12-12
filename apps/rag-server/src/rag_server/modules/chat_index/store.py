"""聊天索引的 Milvus 读写(独立集合 agent_chat_index,不污染知识库集合)。

与 agent_core.vector.MilvusVectorStore 同构但字段不同(会话维度),故独立实现;
embed 走 LlmClient.embed(自动计费与分批)。幂等:主键 = server_msg_id,upsert 天然去重。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from pymilvus import CollectionSchema, DataType, FieldSchema, MilvusClient
from pymilvus.milvus_client.index import IndexParams

logger = logging.getLogger("rag_server.chat_index")

COLLECTION = "agent_chat_index"
# 单条索引的消息原文上限(与 biz 事件截断一致,超长只索引语义片段)
MAX_CONTENT_CHARS = 2000


@dataclass(frozen=True)
class ChatHit:
    """检索命中:带会话/时间/私密标记,供引用溯源渲染。"""

    conversation_id: str
    seq: int
    sent_at: int
    is_private: bool
    content: str
    score: float


class ChatIndexStore:
    def __init__(
        self, *, address: str, token: str, vector_size: int, metric: str = "COSINE"
    ) -> None:
        normalized = address if "://" in address else f"http://{address}"
        self._client = MilvusClient(uri=normalized, token=token or None)
        self._vector_size = vector_size
        self._metric = metric

    async def ensure_collection(self) -> None:
        """幂等建集合 + 索引 + load(首次使用/启动时调用)。"""
        has = await asyncio.to_thread(self._client.has_collection, COLLECTION)
        if not has:
            fields = [
                FieldSchema(name="id", dtype=DataType.VARCHAR, is_primary=True, max_length=64),
                FieldSchema(name="vector", dtype=DataType.FLOAT_VECTOR, dim=self._vector_size),
                FieldSchema(name="user_id", dtype=DataType.INT64),
                FieldSchema(name="conversation_id", dtype=DataType.VARCHAR, max_length=100),
                FieldSchema(name="seq", dtype=DataType.INT64),
                FieldSchema(name="sent_at", dtype=DataType.INT64),
                FieldSchema(name="is_private", dtype=DataType.BOOL),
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

    async def upsert_msgs(
        self,
        *,
        embed: Any,
        user_id: int,
        items: list[dict[str, Any]],
    ) -> None:
        """批量索引消息:embed content 后 upsert(主键 server_msg_id 幂等)。

        items 元素:{server_msg_id, conversation_id, seq, sent_at, is_private, content}
        空 content 或非文本直接跳过(索引只收有语义的原文)。
        """
        rows: list[dict[str, Any]] = []
        texts: list[str] = []
        for it in items:
            content = str(it.get("content") or "").strip()[:MAX_CONTENT_CHARS]
            if not content:
                continue
            texts.append(content)
            rows.append(
                {
                    "id": str(it["server_msg_id"]),
                    "user_id": user_id,
                    "conversation_id": str(it["conversation_id"]),
                    "seq": int(it.get("seq") or 0),
                    "sent_at": int(it.get("sent_at") or 0),
                    "is_private": bool(it.get("is_private", False)),
                    "content": content,
                }
            )
        if not rows:
            return
        vectors = await embed(texts)
        for row, vector in zip(rows, vectors, strict=True):
            row["vector"] = vector
        await asyncio.to_thread(self._client.upsert, COLLECTION, rows)
        logger.info("聊天索引 upsert %d 条 user=%s", len(rows), user_id)

    async def clear_user(self, user_id: int) -> None:
        """清空用户索引(关闭开关时调用;Milvus delete 是软删,检索入口另有开关闸)。"""
        await asyncio.to_thread(self._client.delete, COLLECTION, filter=f"user_id == {user_id}")
        logger.info("聊天索引已清空 user=%s", user_id)

    async def search(
        self,
        *,
        embed: Any,
        user_id: int,
        query: str,
        top_k: int,
        conversation_id: str | None = None,
    ) -> list[ChatHit]:
        """语义检索:强制 user_id 过滤(多租户唯一出口),可选按会话收窄。"""
        vector = (await embed(query))[0]
        filt = f"user_id == {user_id}"
        if conversation_id:
            filt += f' and conversation_id == "{conversation_id}"'

        def _search() -> list[Any]:
            return list(
                self._client.search(
                    collection_name=COLLECTION,
                    data=[vector],
                    limit=top_k,
                    filter=filt,
                    output_fields=[
                        "conversation_id",
                        "seq",
                        "sent_at",
                        "is_private",
                        "content",
                    ],
                    search_params={"metric_type": self._metric},
                )
            )

        results = await asyncio.to_thread(_search)
        hits: list[ChatHit] = []
        for raw in results[0] if results else []:
            entity = raw.get("entity", {})
            hits.append(
                ChatHit(
                    conversation_id=str(entity.get("conversation_id", "")),
                    seq=int(entity.get("seq") or 0),
                    sent_at=int(entity.get("sent_at") or 0),
                    is_private=bool(entity.get("is_private", False)),
                    content=str(entity.get("content", ""))[:MAX_CONTENT_CHARS],
                    score=float(raw.get("distance", 0.0)),
                )
            )
        return hits
