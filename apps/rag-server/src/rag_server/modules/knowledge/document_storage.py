"""Agent 知识原始文档的对象存储(COS / S3 兼容私有桶).

职责边界:
- 只存/取/删原始上传文件字节;PG 保存文档元数据与 object_key,分片正文仍由 PG 权威持有;
- 生产走腾讯云 COS(S3 兼容协议),本地开发走 LocalStack S3;
- boto3 是同步客户端,统一用 asyncio.to_thread 包装避免阻塞事件循环;
- 对象 key 由调用方生成并落库(build_document_key),bucket/prefix 只存在于配置中.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, NoReturn, Protocol
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

logger = logging.getLogger("rag_server.agents.document_storage")


class DocumentStorageError(RuntimeError):
    """文档对象存储读写/删除失败."""


class DocumentStorage(Protocol):
    """Agent 原始文档对象存储抽象(便于测试与未来替换实现)."""

    # 【RAG-98】把文档字节写入对象存储。
    #
    # 【执行流程】用 asyncio.to_thread 在线程池执行同步 boto3 put_object(带 ContentType),避免阻塞事件循环。
    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None: ...

    # 【RAG-99】按对象 key 读取文档字节。
    #
    # 【执行流程】线程池调同步 get_object 读流并关闭响应体,返回 bytes。
    async def get_bytes(self, key: str) -> bytes: ...

    # 【RAG-100】按对象 key 删除文档对象。
    #
    # 【执行流程】线程池调同步 delete_object;S3/COS 异常统一包装为 DocumentStorageError 抛出。
    async def delete(self, key: str) -> None: ...

    async def close(self) -> None: ...


# 【RAG-97】生成知识库文档在 COS 中的对象 key。
#
# 【执行流程】取文件名 basename 去路径分隔符→相对路径用 knowledge-bases/<kb_id>/<uuid>-文件名→前缀非空时拼配置前缀。
def build_document_key(prefix: str, kb_id: int, filename: str) -> str:
    """生成落库的对象 key:去掉路径分隔符,前缀可配,uuid 防冲突."""
    base = os.path.basename(filename.replace("\\", "/")).strip() or "upload"
    normalized_prefix = prefix.strip().strip("/")
    relative = f"knowledge-bases/{int(kb_id)}/{uuid4()}-{base}"
    return f"{normalized_prefix}/{relative}" if normalized_prefix else relative


class S3DocumentStorage:
    """基于 boto3 的 S3 兼容对象存储(生产 COS / 本地 LocalStack)."""

    def __init__(
        self,
        *,
        endpoint: str,
        region: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        force_path_style: bool = False,
        connect_timeout: float = 10.0,
        read_timeout: float = 60.0,
        client: Any | None = None,
    ) -> None:
        if not all(str(v or "").strip() for v in (endpoint, region, bucket, access_key, secret_key)):
            raise ValueError(
                "文档对象存储配置不完整:endpoint/region/bucket/access_key/secret_key 均为必填"
            )
        normalized_endpoint = endpoint.strip()
        if "://" not in normalized_endpoint:
            normalized_endpoint = f"https://{normalized_endpoint}"
        self._bucket = bucket
        self._client: Any = client or boto3.client(
            "s3",
            endpoint_url=normalized_endpoint,
            region_name=region,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path" if force_path_style else "virtual"},
                connect_timeout=connect_timeout,
                read_timeout=read_timeout,
                retries={"max_attempts": 3, "mode": "standard"},
            ),
        )

    @staticmethod
    def _error_code(exc: Exception) -> str:
        if isinstance(exc, ClientError) and isinstance(exc.response, dict):
            error = exc.response.get("Error")
            if isinstance(error, dict):
                return str(error.get("Code") or exc.__class__.__name__)
        return exc.__class__.__name__

    def _raise_wrapped(self, action: str, exc: Exception) -> NoReturn:
        if isinstance(exc, DocumentStorageError):
            raise exc
        code = self._error_code(exc)
        logger.warning("文档对象存储%s失败 code=%s err=%s", action, code, exc.__class__.__name__)
        raise DocumentStorageError(f"对象存储{action}失败({code})") from exc

    def _put_sync(self, key: str, data: bytes, content_type: str) -> None:
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=data,
                ContentType=content_type or "application/octet-stream",
            )
        except Exception as exc:
            self._raise_wrapped("写入", exc)

    def _get_sync(self, key: str) -> bytes:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            body = response["Body"]
            try:
                raw = body.read()
            finally:
                body.close()
            return bytes(raw)
        except Exception as exc:
            self._raise_wrapped("读取", exc)

    def _delete_sync(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except Exception as exc:
            self._raise_wrapped("删除", exc)

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(self._put_sync, key, data, content_type)

    async def get_bytes(self, key: str) -> bytes:
        return await asyncio.to_thread(self._get_sync, key)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._delete_sync, key)

    async def close(self) -> None:
        close_fn = getattr(self._client, "close", None)
        if callable(close_fn):
            await asyncio.to_thread(close_fn)
