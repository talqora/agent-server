"""知识库向量存储(Milvus 集合 knowledge_base_chunks).

字段: id(VARCHAR PK) / vector(FLOAT_VECTOR) / owner_user_id(INT64) / kb_id(INT64) /
chunk_id(INT64) / chunk_index(INT64).

纪律:
- search_authorized 是唯一检索出口:filter 写死 owner_user_id 与 kb_id in 授权集合,
  参数由服务端授权解析后传入,不信任前端任意 kb 列表;
- 启动 ensure_collection 幂等(建集合 + 索引 + load);已存在时校验向量维度,不一致启动报错;
- pymilvus 是同步客户端 → 统一 asyncio.to_thread 包装。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pymilvus import (
    CollectionSchema,
    DataType,
    FieldSchema,
    Function,
    FunctionType,
    MilvusClient,
)
from pymilvus.milvus_client.index import IndexParams

logger = logging.getLogger("rag_server.knowledge.store")


@dataclass(frozen=True)
class KnowledgePoint:
    """写入向量库的一个点:主键 + 向量 + owner/kb/chunk 定位字段(+v2 BM25 文本)."""

    id: str
    vector: list[float]
    owner_user_id: int
    kb_id: int
    chunk_id: int
    chunk_index: int
    text: str = ""


@dataclass(frozen=True)
class KnowledgeHit:
    """检索命中:定位字段 + 相似度分;正文回 PG 取."""

    owner_user_id: int
    kb_id: int
    chunk_id: int
    chunk_index: int
    score: float


class KnowledgeChunkStore:
    def __init__(
        self,
        *,
        address: str,
        token: str = "",
        collection: str = "knowledge_base_chunks",
        vector_size: int,
        metric_type: str = "COSINE",
        schema_version: int = 1,
        analyzer: str = "english",
        text_max_length: int = 8192,
    ) -> None:
        # 兼容 host:port 写法:pymilvus MilvusClient 需要 scheme 前缀
        normalized = address if "://" in address else f"http://{address}"
        self._client = MilvusClient(uri=normalized, token=token or None)
        self._collection = collection
        self._vector_size = vector_size
        self._metric = metric_type
        self._schema_version = max(1, int(schema_version or 1))
        self._analyzer = str(analyzer or "english")
        self._text_max_length = max(256, int(text_max_length or 65535))

    @property
    def collection(self) -> str:
        return self._collection

    @property
    def schema_version(self) -> int:
        return self._schema_version

    @property
    def analyzer(self) -> str:
        return self._analyzer

    # 【RAG-03】启动时幂等确保知识库 Milvus 集合存在、维度匹配且已加载。
    #
    # 【执行流程】查集合是否存在→不存在建 schema/AUTOINDEX/Strong 集合→存在则校验 vector 维度与配置一致→
    # 最后 ensure load;Milvus 异常直接抛出使启动失败。
    async def ensure_collection(self) -> None:
        """幂等:不存在则建集合 + 索引;无论新建与否都确保已 load.

        schema_version=1 为旧版(dense 单路);schema_version=2 新增 text 字段 +
        Milvus BM25 Function 生成的 sparse 字段与 SPARSE_INVERTED_INDEX,供混合检索使用。
        """
        has = await asyncio.to_thread(self._client.has_collection, self._collection)
        if not has:
            fields = [
                FieldSchema(name="id", dtype=DataType.VARCHAR, is_primary=True, max_length=64),
                FieldSchema(name="vector", dtype=DataType.FLOAT_VECTOR, dim=self._vector_size),
                FieldSchema(name="owner_user_id", dtype=DataType.INT64),
                FieldSchema(name="kb_id", dtype=DataType.INT64),
                FieldSchema(name="chunk_id", dtype=DataType.INT64),
                FieldSchema(name="chunk_index", dtype=DataType.INT64),
            ]
            if self._schema_version >= 2:
                fields.extend(
                    [
                        FieldSchema(
                            name="text",
                            dtype=DataType.VARCHAR,
                            max_length=self._text_max_length,
                            enable_analyzer=True,
                            analyzer_params={"type": self._analyzer},
                        ),
                        FieldSchema(name="sparse", dtype=DataType.SPARSE_FLOAT_VECTOR),
                    ]
                )
            schema = CollectionSchema(fields=fields)
            if self._schema_version >= 2:
                schema.add_function(
                    Function(
                        name="bm25_fn",
                        function_type=FunctionType.BM25,
                        input_field_names=["text"],
                        output_field_names=["sparse"],
                    )
                )
            index_params = IndexParams()
            index_params.add_index(
                field_name="vector", index_type="AUTOINDEX", metric_type=self._metric
            )
            if self._schema_version >= 2:
                index_params.add_index(
                    field_name="sparse",
                    index_type="SPARSE_INVERTED_INDEX",
                    metric_type="BM25",
                )

            def _create() -> None:
                self._client.create_collection(
                    collection_name=self._collection,
                    schema=schema,
                    index_params=index_params,
                    consistency_level="Strong",
                )

            await asyncio.to_thread(_create)
            logger.info(
                "Milvus collection %s 已创建(dim=%s schema_v=%s analyzer=%s)",
                self._collection,
                self._vector_size,
                self._schema_version,
                self._analyzer,
            )
        else:
            await self._verify_dimension()
            if self._schema_version >= 2:
                await self._verify_bm25_schema()
        await asyncio.to_thread(self._client.load_collection, self._collection)

    async def _verify_bm25_schema(self) -> None:
        """v2 集合必须含 text/sparse 字段,否则提示版本不匹配而不是运行时才报错."""
        desc: Any = await asyncio.to_thread(self._client.describe_collection, self._collection)
        if not isinstance(desc, dict):
            return
        names = {
            str(raw.get("name"))
            for raw in (desc.get("fields") or [])
            if isinstance(raw, dict)
        }
        if not {"text", "sparse"}.issubset(names):
            raise RuntimeError(
                f"Milvus collection {self._collection} 缺少 BM25 字段(text/sparse),"
                "需要新的 v2 集合名重建索引"
            )

    async def _verify_dimension(self) -> None:
        """已存在集合:读取向量字段维度,与配置不一致则启动报错."""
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
                    f"existing={existing_dim}, config={self._vector_size}"
                )
            return

    async def _wait_loaded(self) -> None:
        for _ in range(60):
            state: Any = await asyncio.to_thread(
                self._client.get_load_state, self._collection
            )
            value = state.get("state") if isinstance(state, dict) else state
            if "Loaded" in str(value):
                return
            await asyncio.sleep(0.5)
        raise RuntimeError(f"Milvus collection {self._collection} 载入超时")

    # 【RAG-94】批量 upsert 向量点(按主键幂等)。
    #
    # 【执行流程】空列表直接返回;把 KnowledgePoint 转成含 owner/kb/chunk 字段的字典列表,在线程池调 Milvus upsert。
    async def upsert_chunks(self, points: list[KnowledgePoint]) -> None:
        """批量写入(upsert 按主键幂等;集合 Strong 一致,返回后即可检索)."""
        if not points:
            return
        data = []
        for p in points:
            row: dict[str, Any] = {
                "id": p.id,
                "vector": p.vector,
                "owner_user_id": p.owner_user_id,
                "kb_id": p.kb_id,
                "chunk_id": p.chunk_id,
                "chunk_index": p.chunk_index,
            }
            if self._schema_version >= 2:
                row["text"] = (p.text or " ")[: self._text_max_length]
            data.append(row)
        await asyncio.to_thread(self._client.upsert, self._collection, data)

    # 【RAG-37】知识向量检索唯一出口:强制按 owner_user_id 与授权 kb_id 过滤。
    #
    # 【执行流程】校验 owner 正整数并清洗 kb_ids→为空或 top_k<=0 返回空→拼 filter 表达式(owner + kb_id in 集合)→
    # 线程池调 Milvus search→把 distance 转为 KnowledgeHit 列表返回。
    async def search_authorized(
        self,
        owner_user_id: int,
        kb_ids: Sequence[int],
        vector: list[float],
        top_k: int,
    ) -> list[KnowledgeHit]:
        """授权向量检索:filter 强制 owner + kb_id in 授权集合,无授权返回空."""
        safe_owner = int(owner_user_id)
        if safe_owner <= 0:
            raise ValueError("owner_user_id 必须为正整数")
        allowed = sorted({int(kb) for kb in kb_ids if int(kb) > 0})
        if not allowed or top_k <= 0:
            return []
        safe_top_k = max(1, int(top_k))
        kb_expr = ", ".join(str(kb) for kb in allowed)
        filter_expr = f"owner_user_id == {safe_owner} and kb_id in [{kb_expr}]"

        def _search() -> list[Any]:
            return list(
                self._client.search(
                    collection_name=self._collection,
                    data=[vector],
                    anns_field="vector",
                    limit=safe_top_k,
                    filter=filter_expr,
                    output_fields=["owner_user_id", "kb_id", "chunk_id", "chunk_index"],
                    search_params={"metric_type": self._metric},
                )
            )

        results = await asyncio.to_thread(_search)
        return self._hits_from_milvus(results)

    async def search_authorized_sparse(
        self,
        owner_user_id: int,
        kb_ids: Sequence[int],
        query_text: str,
        top_k: int,
    ) -> list[KnowledgeHit]:
        """授权 BM25 稀疏检索(v2 集合):filter 与 dense 检索完全一致,前置 owner+kb 过滤。"""
        safe_owner = int(owner_user_id)
        if safe_owner <= 0:
            raise ValueError("owner_user_id 必须为正整数")
        allowed = sorted({int(kb) for kb in kb_ids if int(kb) > 0})
        text = str(query_text or "").strip()
        if not allowed or top_k <= 0 or not text:
            return []
        if self._schema_version < 2:
            raise RuntimeError("知识库集合为 v1 schema,不支持 BM25 sparse 检索")
        safe_top_k = max(1, int(top_k))
        kb_expr = ", ".join(str(kb) for kb in allowed)
        filter_expr = f"owner_user_id == {safe_owner} and kb_id in [{kb_expr}]"

        def _search() -> list[Any]:
            return list(
                self._client.search(
                    collection_name=self._collection,
                    data=[text],
                    anns_field="sparse",
                    limit=safe_top_k,
                    filter=filter_expr,
                    output_fields=["owner_user_id", "kb_id", "chunk_id", "chunk_index"],
                    search_params={"metric_type": "BM25"},
                )
            )

        results = await asyncio.to_thread(_search)
        return self._hits_from_milvus(results)

    @staticmethod
    def _hits_from_milvus(results: Any) -> list[KnowledgeHit]:
        hits: list[KnowledgeHit] = []
        for raw in results[0] if results else []:
            entity = raw.get("entity", {})
            hits.append(
                KnowledgeHit(
                    owner_user_id=int(entity["owner_user_id"]),
                    kb_id=int(entity["kb_id"]),
                    chunk_id=int(entity["chunk_id"]),
                    chunk_index=int(entity["chunk_index"]),
                    score=float(raw.get("distance", 0.0)),
                )
            )
        return hits

    # 【RAG-95】按向量主键批量删除(删条目/文档/摄取重试清场)。
    #
    # 【执行流程】空列表直接返回,否则在线程池按 ids 调 Milvus delete。
    async def delete_by_ids(self, vector_ids: list[str]) -> None:
        """按向量主键批量删除(删条目/文档/摄取重试清场)."""
        if not vector_ids:
            return
        await asyncio.to_thread(self._client.delete, self._collection, ids=list(vector_ids))

    # 【RAG-96】删除某知识库的全部向量(删除知识库时清场)。
    #
    # 【执行流程】校验 kb_id 正整数→线程池按 filter kb_id 调 Milvus delete→记日志。
    async def delete_by_kb(self, kb_id: int) -> None:
        """删除某知识库的全部向量(删除知识库时清理)."""
        safe_kb_id = int(kb_id)
        if safe_kb_id <= 0:
            raise ValueError("kb_id 必须为正整数")
        await asyncio.to_thread(
            self._client.delete, self._collection, filter=f"kb_id == {safe_kb_id}"
        )
        logger.info("已清理知识库向量 kb=%s", safe_kb_id)

    async def ping(self) -> None:
        await asyncio.to_thread(self._client.list_collections)
