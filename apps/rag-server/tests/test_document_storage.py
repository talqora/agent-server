"""文档对象存储(COS/S3 兼容)与配置校验单测."""

from __future__ import annotations

import io
from typing import Any

import pytest
from botocore.exceptions import ClientError
from rag_server.modules.knowledge.document_storage import (
    DocumentStorageError,
    S3DocumentStorage,
    build_document_key,
)
from rag_server.settings import Settings


class FakeBody:
    def __init__(self, data: bytes) -> None:
        self._stream = io.BytesIO(data)
        self.closed = False

    def read(self) -> bytes:
        return self._stream.read()

    def close(self) -> None:
        self.closed = True


class FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.content_types: dict[tuple[str, str], str] = {}
        self.deleted: list[tuple[str, str]] = []
        self.fail_get = False
        self.fail_put = False
        self.fail_delete = False
        self.last_body: FakeBody | None = None
        self.closed = False

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        if self.fail_put:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "PutObject")
        self.objects[(Bucket, Key)] = Body
        self.content_types[(Bucket, Key)] = ContentType

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if self.fail_get or (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        self.last_body = FakeBody(self.objects[(Bucket, Key)])
        return {"Body": self.last_body}

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        if self.fail_delete:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "DeleteObject")
        self.deleted.append((Bucket, Key))
        self.objects.pop((Bucket, Key), None)

    def close(self) -> None:
        self.closed = True


def make_storage(client: FakeS3Client) -> S3DocumentStorage:
    return S3DocumentStorage(
        endpoint="http://localhost:4566",
        region="us-east-1",
        bucket="agent-documents",
        access_key="minioadmin",
        secret_key="minioadmin",
        force_path_style=True,
        client=client,
    )


async def test_s3_storage_put_get_delete_roundtrip() -> None:
    client = FakeS3Client()
    storage = make_storage(client)
    key = build_document_key("agent-documents/", 7, "指南.md")
    assert key.startswith("agent-documents/knowledge-bases/7/")
    assert key.endswith("-指南.md")

    await storage.put_bytes(key, b"hello", "text/markdown")
    assert client.objects[("agent-documents", key)] == b"hello"
    assert client.content_types[("agent-documents", key)] == "text/markdown"

    assert await storage.get_bytes(key) == b"hello"
    assert client.last_body is not None and client.last_body.closed is True

    await storage.delete(key)
    assert ("agent-documents", key) in client.deleted
    assert ("agent-documents", key) not in client.objects

    await storage.close()
    assert client.closed is True


async def test_s3_storage_wraps_errors() -> None:
    client = FakeS3Client()
    storage = make_storage(client)

    client.fail_put = True
    with pytest.raises(DocumentStorageError, match="写入失败"):
        await storage.put_bytes("agent-documents/a.txt", b"x", "text/plain")

    client.fail_get = True
    with pytest.raises(DocumentStorageError, match="读取失败"):
        await storage.get_bytes("agent-documents/a.txt")

    client.fail_delete = True
    with pytest.raises(DocumentStorageError, match="删除失败"):
        await storage.delete("agent-documents/a.txt")


def test_build_document_key_strips_path_and_normalizes_prefix() -> None:
    key = build_document_key("/agent-documents/", 12, "../a/b\\c.txt")
    assert key.startswith("agent-documents/knowledge-bases/12/")
    assert key.endswith("-c.txt")
    assert ".." not in key
    assert "/b" not in key
    key_no_prefix = build_document_key("", 3, "x.txt")
    assert key_no_prefix.startswith("knowledge-bases/3/")


def test_settings_production_requires_cos_config() -> None:
    with pytest.raises(ValueError, match="DOCUMENT_S3_ENDPOINT"):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            env="production",
            database_url="postgresql+asyncpg://u:p@localhost/db",
            jwt_secret="x" * 40,
        )


def test_settings_production_rejects_local_or_weak_storage() -> None:
    base: dict[str, Any] = {
        "_env_file": None,
        "env": "production",
        "database_url": "postgresql+asyncpg://u:p@localhost/db",
        "jwt_secret": "x" * 40,
        "document_s3_endpoint": "http://localhost:4566",
        "document_s3_region": "ap-nanjing",
        "document_s3_bucket": "private-bucket",
        "document_s3_access_key": "real-ak",
        "document_s3_secret_key": "real-sk",
        "document_s3_force_path_style": False,
    }
    with pytest.raises(ValueError, match="本机地址"):
        Settings(**base)  # type: ignore[call-arg]
    base["document_s3_endpoint"] = "https://cos.ap-nanjing.myqcloud.com"
    base["document_s3_access_key"] = "minioadmin"
    with pytest.raises(ValueError, match="minioadmin"):
        Settings(**base)  # type: ignore[call-arg]
    base["document_s3_access_key"] = "real-ak"
    settings = Settings(**base)  # type: ignore[call-arg]
    assert settings.document_s3_bucket == "private-bucket"
    assert not hasattr(settings, "document_storage_dir")
