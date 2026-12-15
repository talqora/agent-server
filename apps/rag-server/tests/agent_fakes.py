"""Agent 域单测共用的内存 fake(不依赖 Postgres / Milvus / Pulsar / biz)。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_core.billing import billing_local_user_id
from rag_server.modules.agents.knowledge_store import (
    KnowledgeHit,
    KnowledgePoint,
)
from rag_server.modules.bridge.client import BizAPIError


def now() -> datetime:
    return datetime.now(UTC)


class FakeRepo:
    """AgentRepository 的内存实现(方法与生产实现一一对应)。"""

    def __init__(self) -> None:
        self.agents: dict[int, Any] = {}
        self.items: dict[int, Any] = {}
        self.documents: dict[int, Any] = {}
        self.chunks: dict[int, Any] = {}
        self.knowledge_events: list[Any] = []
        self._seq = 0

    def _next_id(self) -> int:
        self._seq += 1
        return self._seq

    # ── Agent ──

    async def list_agents(self, owner_user_id: int) -> list[Any]:
        return [
            a
            for a in sorted(self.agents.values(), key=lambda r: int(r.id))
            if int(a.owner_user_id) == int(owner_user_id) and a.status != "deleted"
        ]

    async def count_agents(self, owner_user_id: int) -> int:
        return len(await self.list_agents(owner_user_id))

    async def count_knowledge(self, agent_id: int) -> int:
        items = [i for i in self.items.values() if int(i.agent_id) == int(agent_id)]
        docs = [d for d in self.documents.values() if int(d.agent_id) == int(agent_id)]
        return len(items) + len(docs)

    async def get_agent(self, agent_id: int) -> Any | None:
        return self.agents.get(int(agent_id))

    async def get_active_agent_by_biz_bot(self, biz_bot_user_id: int) -> Any | None:
        for agent in self.agents.values():
            if (
                agent.biz_bot_user_id is not None
                and int(agent.biz_bot_user_id) == int(biz_bot_user_id)
                and agent.status == "active"
            ):
                return agent
        return None

    async def list_agents_by_status(self, status: str) -> list[Any]:
        return [
            a for a in sorted(self.agents.values(), key=lambda r: int(r.id)) if a.status == status
        ]

    async def list_deleted_agents_to_clean(self) -> list[Any]:
        return [
            a
            for a in sorted(self.agents.values(), key=lambda r: int(r.id))
            if a.status == "deleted" and getattr(a, "cleaned_at", None) is None
        ]

    async def create_agent(
        self,
        *,
        owner_user_id: int,
        name: str,
        avatar: str | None,
        description: str | None,
        instructions: str,
        status: str,
    ) -> Any:
        agent_id = self._next_id()
        timestamp = now()
        agent = SimpleNamespace(
            id=agent_id,
            owner_user_id=owner_user_id,
            biz_bot_user_id=None,
            name=name,
            avatar=avatar,
            description=description,
            instructions=instructions,
            status=status,
            cleaned_at=None,
            created_at=timestamp,
            updated_at=timestamp,
        )
        self.agents[agent_id] = agent
        return agent

    async def update_agent_fields(self, agent_id: int, values: dict[str, Any]) -> Any | None:
        agent = self.agents.get(int(agent_id))
        if agent is None:
            return None
        for key, value in values.items():
            setattr(agent, key, value)
        agent.updated_at = now()
        return agent

    # ── 知识条目 ──

    async def list_items(self, agent_id: int) -> list[Any]:
        return [
            i
            for i in sorted(self.items.values(), key=lambda r: int(r.id))
            if int(i.agent_id) == int(agent_id)
        ]

    async def get_item(self, item_id: int) -> Any | None:
        return self.items.get(int(item_id))

    async def create_item(self, *, agent_id: int, title: str, content: str, status: str) -> Any:
        item_id = self._next_id()
        timestamp = now()
        item = SimpleNamespace(
            id=item_id,
            agent_id=agent_id,
            title=title,
            content=content,
            status=status,
            error_msg=None,
            created_at=timestamp,
            updated_at=timestamp,
        )
        self.items[item_id] = item
        return item

    async def update_item_fields(self, item_id: int, values: dict[str, Any]) -> Any | None:
        item = self.items.get(int(item_id))
        if item is None:
            return None
        for key, value in values.items():
            setattr(item, key, value)
        item.updated_at = now()
        return item

    async def delete_item(self, item_id: int) -> None:
        self.items.pop(int(item_id), None)

    # ── 知识文档 ──

    async def list_documents(self, agent_id: int) -> list[Any]:
        return [
            d
            for d in sorted(self.documents.values(), key=lambda r: int(r.id))
            if int(d.agent_id) == int(agent_id)
        ]

    async def get_document(self, document_id: int) -> Any | None:
        return self.documents.get(int(document_id))

    async def create_document(
        self,
        *,
        agent_id: int,
        filename: str,
        mime_type: str,
        size_bytes: int,
        storage_path: str,
        status: str,
    ) -> Any:
        doc_id = self._next_id()
        timestamp = now()
        doc = SimpleNamespace(
            id=doc_id,
            agent_id=agent_id,
            filename=filename,
            mime_type=mime_type,
            size_bytes=size_bytes,
            storage_path=storage_path,
            status=status,
            error_msg=None,
            chunk_count=0,
            created_at=timestamp,
            updated_at=timestamp,
        )
        self.documents[doc_id] = doc
        return doc

    async def update_document_fields(self, document_id: int, values: dict[str, Any]) -> Any | None:
        doc = self.documents.get(int(document_id))
        if doc is None:
            return None
        for key, value in values.items():
            setattr(doc, key, value)
        doc.updated_at = now()
        return doc

    async def delete_document(self, document_id: int) -> None:
        self.documents.pop(int(document_id), None)

    # ── 知识分片 ──

    async def list_chunks_by_source(
        self, *, agent_id: int, source_type: str, source_id: int
    ) -> list[Any]:
        rows = [
            c
            for c in self.chunks.values()
            if int(c.agent_id) == int(agent_id)
            and c.source_type == source_type
            and int(c.source_id) == int(source_id)
        ]
        return sorted(rows, key=lambda c: int(c.chunk_index))

    async def create_chunk(
        self,
        *,
        agent_id: int,
        source_type: str,
        source_id: int,
        chunk_index: int,
        content: str,
        token_count: int,
        vector_id: str,
    ) -> int:
        chunk_id = self._next_id()
        self.chunks[chunk_id] = SimpleNamespace(
            id=chunk_id,
            agent_id=agent_id,
            source_type=source_type,
            source_id=source_id,
            chunk_index=chunk_index,
            content=content,
            token_count=token_count,
            vector_id=vector_id,
            created_at=now(),
        )
        return chunk_id

    async def delete_chunks_by_source(self, *, source_type: str, source_id: int) -> None:
        for chunk_id in [
            cid
            for cid, c in self.chunks.items()
            if c.source_type == source_type and int(c.source_id) == int(source_id)
        ]:
            self.chunks.pop(chunk_id, None)

    async def delete_chunks_by_agent(self, agent_id: int) -> None:
        for chunk_id in [cid for cid, c in self.chunks.items() if int(c.agent_id) == int(agent_id)]:
            self.chunks.pop(chunk_id, None)

    async def delete_items_by_agent(self, agent_id: int) -> None:
        for item_id in [i for i, row in self.items.items() if int(row.agent_id) == int(agent_id)]:
            self.items.pop(item_id, None)

    async def delete_documents_by_agent(self, agent_id: int) -> None:
        for doc_id in [
            d for d, row in self.documents.items() if int(row.agent_id) == int(agent_id)
        ]:
            self.documents.pop(doc_id, None)

    # ── 知识变更历史 ──

    async def add_knowledge_event(
        self,
        *,
        agent_id: int,
        action: str,
        target_type: str,
        target_id: int | None,
        title: str,
        detail: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> Any:
        event_id = self._next_id()
        event = SimpleNamespace(
            id=event_id,
            agent_id=agent_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            title=title[:160],
            detail=detail,
            data=data or {},
            created_at=now(),
        )
        self.knowledge_events.append(event)
        return event

    async def list_knowledge_events(
        self, agent_id: int, *, limit: int, before_id: int | None = None
    ) -> list[Any]:
        rows = [
            e for e in self.knowledge_events if int(e.agent_id) == int(agent_id)
        ]
        if before_id is not None:
            rows = [e for e in rows if int(e.id) < int(before_id)]
        rows.sort(key=lambda e: int(e.id), reverse=True)
        return rows[:limit]

    async def delete_knowledge_events_by_agent(self, agent_id: int) -> None:
        self.knowledge_events = [
            e for e in self.knowledge_events if int(e.agent_id) != int(agent_id)
        ]

    async def get_chunks_by_ids(self, *, agent_id: int, chunk_ids: list[int]) -> list[Any]:
        wanted = {int(cid) for cid in chunk_ids}
        return [
            c
            for c in self.chunks.values()
            if int(c.agent_id) == int(agent_id) and int(c.id) in wanted
        ]

    async def get_source_titles(self, *, source_type: str, source_ids: list[int]) -> dict[int, str]:
        wanted = {int(sid) for sid in source_ids}
        if source_type == "text":
            return {
                int(i): str(row.title or "") for i, row in self.items.items() if int(i) in wanted
            }
        if source_type == "doc":
            return {
                int(d): str(row.filename or "")
                for d, row in self.documents.items()
                if int(d) in wanted
            }
        return {}


class FakeLlm:
    def __init__(
        self,
        *,
        reply: str = "你好,我是 Agent",
        raise_on_chat: bool = False,
        raise_on_embed: bool = False,
    ) -> None:
        self.reply = reply
        self.raise_on_chat = raise_on_chat
        self.raise_on_embed = raise_on_embed
        self.embed_calls: list[list[str]] = []
        self.calls: list[list[Any]] = []
        self.billing_local_ids: list[int | None] = []

    async def embed(self, input: str | list[str]) -> list[list[float]]:
        batch = [input] if isinstance(input, str) else input
        self.embed_calls.append(list(batch))
        if self.raise_on_embed:
            raise RuntimeError("embedding 服务不可用")
        return [[0.1, 0.2, 0.3] for _ in batch]

    async def chat(self, messages: Any, *, temperature: float | None = None) -> str:
        if self.raise_on_chat:
            raise RuntimeError("LLM 服务不可用")
        self.calls.append(list(messages))
        self.billing_local_ids.append(billing_local_user_id.get())
        return self.reply


class FakeStore:
    def __init__(self) -> None:
        self.points: dict[str, KnowledgePoint] = {}
        self.upsert_calls: list[list[KnowledgePoint]] = []
        self.delete_ids_calls: list[list[str]] = []
        self.delete_agent_calls: list[int] = []
        self.search_calls: list[dict[str, Any]] = []
        self.search_results: list[KnowledgeHit] | None = None
        self.pinged = 0
        self.fail_delete_ids = False

    async def upsert_chunks(self, points: list[KnowledgePoint]) -> None:
        self.upsert_calls.append(list(points))
        for point in points:
            self.points[point.id] = point

    async def delete_by_ids(self, vector_ids: list[str]) -> None:
        self.delete_ids_calls.append(list(vector_ids))
        if self.fail_delete_ids:
            raise RuntimeError("删除向量失败")
        for vector_id in vector_ids:
            self.points.pop(vector_id, None)

    async def delete_by_agent(self, agent_id: int) -> None:
        self.delete_agent_calls.append(int(agent_id))
        for point_id in [pid for pid, p in self.points.items() if int(p.agent_id) == int(agent_id)]:
            self.points.pop(point_id, None)

    async def search_by_agent(
        self, agent_id: int, vector: list[float], top_k: int
    ) -> list[KnowledgeHit]:
        self.search_calls.append({"agent_id": agent_id, "vector": vector, "top_k": top_k})
        if self.search_results is not None:
            return list(self.search_results)[:top_k]
        return []

    async def ping(self) -> None:
        self.pinged += 1


class FakeBiz:
    def __init__(self) -> None:
        self.provision_calls: list[dict[str, Any]] = []
        self.profile_calls: list[dict[str, Any]] = []
        self.revoke_calls: list[dict[str, Any]] = []
        self.fail_provision = False
        self.fail_profile = False
        self.fail_revoke = False
        self.next_bot_id = 5000
        self.on_revoke: Any = None
        # pull/send(for responder tests)
        self.messages: list[dict[str, Any]] = [
            {"id": 123, "senderId": 42, "content": "@小助手 你好", "type": "text"}
        ]
        self.group_info: dict[str, Any] | None = {"name": "项目群", "members": []}
        self.pulls: list[dict[str, Any]] = []
        self.sends: list[dict[str, Any]] = []
        self.raise_on_pull = False
        self.raise_on_send_bot: int | None = None
        self.raise_on_group_info = False

    async def provision_agent(
        self, agent_id: int, owner_user_id: int, name: str, avatar: str | None = None
    ) -> dict[str, Any]:
        self.provision_calls.append(
            {
                "agent_id": agent_id,
                "owner_user_id": owner_user_id,
                "name": name,
                "avatar": avatar,
            }
        )
        if self.fail_provision:
            raise BizAPIError(500, "biz provision 失败")
        self.next_bot_id += 1
        return {
            "success": True,
            "data": {
                "botUserId": self.next_bot_id,
                "username": f"agent_user_{agent_id}",
            },
        }

    async def update_agent_profile(
        self, agent_id: int, name: str | None = None, avatar: str | None = None
    ) -> dict[str, Any]:
        self.profile_calls.append({"agent_id": agent_id, "name": name, "avatar": avatar})
        if self.fail_profile:
            raise BizAPIError(500, "biz profile 失败")
        return {"success": True}

    async def revoke_agent(self, agent_id: int, owner_user_id: int) -> dict[str, Any]:
        self.revoke_calls.append({"agent_id": agent_id, "owner_user_id": owner_user_id})
        if self.on_revoke is not None:
            self.on_revoke(agent_id, owner_user_id)
        if self.fail_revoke:
            raise BizAPIError(500, "biz revoke 失败")
        return {"success": True}

    async def pull_messages_bot(
        self, conversation_id: str, limit: int, before_seq: int, bot_user_id: int
    ) -> dict[str, Any]:
        self.pulls.append(
            {
                "conversation_id": conversation_id,
                "limit": limit,
                "before_seq": before_seq,
                "bot_user_id": bot_user_id,
            }
        )
        if self.raise_on_pull:
            raise BizAPIError(500, "pull 失败")
        return {"success": True, "data": self.messages, "hasMore": False, "beforeSeq": 0}

    async def pull_group_info(self, group_id: int, bot_user_id: int) -> dict[str, Any]:
        if self.group_info is None or self.raise_on_group_info:
            raise BizAPIError(500, "group info 失败")
        return {"success": True, "data": self.group_info}

    async def send_message_bot(
        self,
        bot_user_id: int,
        conversation_id: str,
        client_msg_id: str,
        content: str,
        msg_type: str = "text",
        mentions: list[Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.sends.append(
            {
                "bot_user_id": bot_user_id,
                "conversation_id": conversation_id,
                "client_msg_id": client_msg_id,
                "content": content,
                "mentions": mentions,
            }
        )
        if self.raise_on_send_bot == bot_user_id:
            raise BizAPIError(500, "send 失败")
        return {"success": True, "data": {"serverMsgId": 1, "seq": 1, "deduped": False}}


class FakeProducer:
    def __init__(self) -> None:
        self.sent: list[Any] = []
        self.fail = False

    async def send(self, job: Any) -> None:
        if self.fail:
            raise RuntimeError("队列不可用")
        self.sent.append(job)


class FakeUserStore:
    def __init__(self, mapping: dict[int, str] | None = None) -> None:
        self.mapping = mapping or {}

    async def find_subject_by_id(self, user_id: int) -> str | None:
        return self.mapping.get(int(user_id))


class FakeRetriever:
    def __init__(self, chunks: list[Any] | None = None, *, raise_on_retrieve: bool = False) -> None:
        self.chunks = chunks or []
        self.raise_on_retrieve = raise_on_retrieve
        self.calls: list[dict[str, Any]] = []

    async def retrieve(self, agent_id: int, query: str, top_k: int) -> list[Any]:
        self.calls.append({"agent_id": agent_id, "query": query, "top_k": top_k})
        if self.raise_on_retrieve:
            raise RuntimeError("检索失败")
        return list(self.chunks)


def make_settings(tmp_path: Path | None = None, **overrides: Any) -> Any:
    base: dict[str, Any] = {
        "max_agents_per_user": 10,
        "document_max_bytes": 1024 * 1024,
        "document_storage_dir": str(tmp_path / "storage") if tmp_path else "/tmp/rag-test-storage",
        "chunk_size": 50,
        "chunk_overlap": 10,
        "embed_batch": 2,
        "milvus_address": "localhost:19530",
        "milvus_token": "",
        "milvus_collection": "agent_knowledge_chunks",
        "milvus_vector_size": 3,
        "rag_top_k": 4,
        "group_agent_context_limit": 20,
        "group_agent_rate_limit_per_min": 3,
        "group_agent_context_max_chars": 2400,
        "group_agent_knowledge_max_chars": 3000,
        "group_agent_reply_max_chars": 500,
        "eval_case_concurrency": 3,
        "eval_datasets_dir": "",
        "eval_answer_temperature": 0.0,
        "eval_judge_base_url": "",
        "eval_judge_api_key": "",
        "eval_judge_model": "",
    }
    base.update(overrides)
    return SimpleNamespace(**base)
