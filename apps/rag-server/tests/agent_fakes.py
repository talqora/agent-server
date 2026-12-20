"""Agent/知识库域单测共用的内存 fake(不依赖 Postgres / Milvus / Pulsar / biz / COS)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_core.billing import billing_local_user_id
from rag_server.modules.bridge.client import BizAPIError
from rag_server.modules.knowledge.document_storage import DocumentStorageError
from rag_server.modules.knowledge.store import KnowledgeHit, KnowledgePoint


def now() -> datetime:
    return datetime.now(UTC)


class FakeRepo:
    """AgentRepository 内存实现."""

    def __init__(self) -> None:
        self.agents: dict[int, Any] = {}
        self.grant_counts: dict[int, int] = {}
        self._seq = 0

    def _next_id(self) -> int:
        self._seq += 1
        return self._seq

    async def list_agents(self, owner_user_id: int) -> list[Any]:
        return [
            a
            for a in sorted(self.agents.values(), key=lambda r: int(r.id))
            if int(a.owner_user_id) == int(owner_user_id) and a.status != "deleted"
        ]

    async def count_agents(self, owner_user_id: int) -> int:
        return len(await self.list_agents(owner_user_id))

    async def count_knowledge_base_grants(self, agent_id: int) -> int:
        return int(self.grant_counts.get(int(agent_id), 0))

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
        return sorted(
            [a for a in self.agents.values() if a.status == status],
            key=lambda a: int(a.id),
        )

    async def list_deleted_agents_to_clean(self) -> list[Any]:
        return sorted(
            [
                a
                for a in self.agents.values()
                if a.status == "deleted" and a.cleaned_at is None
            ],
            key=lambda a: int(a.id),
        )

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

    async def delete_knowledge_grants(self, agent_id: int) -> None:
        self.grant_counts.pop(int(agent_id), 0)


class FakeKnowledgeRepo:
    """KnowledgeBaseRepository 内存实现(共享 FakeRepo 校验 Agent 归属)."""

    def __init__(self, agent_repo: FakeRepo | None = None) -> None:
        self.agent_repo = agent_repo
        self.bases: dict[int, Any] = {}
        self.items: dict[int, Any] = {}
        self.documents: dict[int, Any] = {}
        self.chunks: dict[int, Any] = {}
        self.events: list[Any] = []
        self.grants: dict[tuple[int, int], str] = {}
        self._seq = 0

    def _next_id(self) -> int:
        self._seq += 1
        return self._seq

    # ── 知识库 ──

    async def list_bases(self, owner_user_id: int) -> list[Any]:
        return sorted(
            [b for b in self.bases.values() if int(b.owner_user_id) == int(owner_user_id)],
            key=lambda b: int(b.id),
        )

    async def count_bases(self, owner_user_id: int) -> int:
        return len(await self.list_bases(owner_user_id))

    async def get_base(self, kb_id: int) -> Any | None:
        return self.bases.get(int(kb_id))

    async def create_base(self, *, owner_user_id: int, name: str, description: str) -> Any:
        kb_id = self._next_id()
        timestamp = now()
        kb = SimpleNamespace(
            id=kb_id,
            owner_user_id=owner_user_id,
            name=name,
            description=description,
            created_at=timestamp,
            updated_at=timestamp,
        )
        self.bases[kb_id] = kb
        return kb

    async def update_base_fields(self, kb_id: int, values: dict[str, Any]) -> Any | None:
        kb = self.bases.get(int(kb_id))
        if kb is None:
            return None
        for key, value in values.items():
            setattr(kb, key, value)
        kb.updated_at = now()
        return kb

    async def delete_base(self, kb_id: int) -> None:
        kid = int(kb_id)
        self.bases.pop(kid, None)
        for store in (self.items, self.documents, self.chunks):
            for key in [k for k, v in store.items() if int(v.kb_id) == kid]:
                store.pop(key, None)
        self.events = [e for e in self.events if int(e.kb_id) != kid]
        self.grants = {
            key: val for key, val in self.grants.items() if int(key[1]) != kid
        }

    async def count_items(self, kb_id: int) -> int:
        return sum(1 for v in self.items.values() if int(v.kb_id) == int(kb_id))

    async def count_documents(self, kb_id: int) -> int:
        return sum(1 for v in self.documents.values() if int(v.kb_id) == int(kb_id))

    async def count_chunks(self, kb_id: int) -> int:
        return sum(1 for v in self.chunks.values() if int(v.kb_id) == int(kb_id))

    async def list_owned_kb_ids(
        self, owner_user_id: int, kb_ids: list[int] | tuple[int, ...] | None = None
    ) -> list[int]:
        candidates = set(int(k) for k in kb_ids) if kb_ids is not None else None
        return sorted(
            int(b.id)
            for b in self.bases.values()
            if int(b.owner_user_id) == int(owner_user_id)
            and (candidates is None or int(b.id) in candidates)
        )

    # ── 文本条目 ──

    async def list_items(self, kb_id: int) -> list[Any]:
        return sorted(
            [i for i in self.items.values() if int(i.kb_id) == int(kb_id)],
            key=lambda i: int(i.id),
            reverse=True,
        )

    async def get_item(self, item_id: int) -> Any | None:
        return self.items.get(int(item_id))

    async def create_item(
        self, *, kb_id: int, title: str, content: str, status: str
    ) -> Any:
        item_id = self._next_id()
        timestamp = now()
        item = SimpleNamespace(
            id=item_id,
            kb_id=kb_id,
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

    # ── 文档 ──

    async def list_documents(self, kb_id: int) -> list[Any]:
        return sorted(
            [d for d in self.documents.values() if int(d.kb_id) == int(kb_id)],
            key=lambda d: int(d.id),
            reverse=True,
        )

    async def get_document(self, document_id: int) -> Any | None:
        return self.documents.get(int(document_id))

    async def create_document(
        self,
        *,
        kb_id: int,
        filename: str,
        mime_type: str,
        size_bytes: int,
        object_key: str,
        status: str,
    ) -> Any:
        doc_id = self._next_id()
        timestamp = now()
        doc = SimpleNamespace(
            id=doc_id,
            kb_id=kb_id,
            filename=filename,
            mime_type=mime_type,
            size_bytes=size_bytes,
            object_key=object_key,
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

    # ── 分片 ──

    async def list_chunks_by_source(
        self, *, kb_id: int, source_type: str, source_id: int
    ) -> list[Any]:
        rows = [
            c
            for c in self.chunks.values()
            if int(c.kb_id) == int(kb_id)
            and c.source_type == source_type
            and int(c.source_id) == int(source_id)
        ]
        return sorted(rows, key=lambda c: int(c.chunk_index))

    async def create_chunk(
        self,
        *,
        kb_id: int,
        source_type: str,
        source_id: int,
        chunk_index: int,
        content: str,
        token_count: int,
        vector_id: str,
        doc_id: str | None = None,
        search_text: str | None = None,
        title: str | None = None,
        section_path: str | None = None,
        chunk_type: str | None = None,
        parent_chunk_id: int | None = None,
        page_start: int | None = None,
        page_end: int | None = None,
        content_hash: str | None = None,
        parser_version: str | None = None,
        chunker_version: str | None = None,
    ) -> Any:
        chunk_id = self._next_id()
        chunk = SimpleNamespace(
            id=chunk_id,
            kb_id=kb_id,
            source_type=source_type,
            source_id=source_id,
            chunk_index=chunk_index,
            content=content,
            token_count=token_count,
            vector_id=vector_id,
            doc_id=doc_id,
            search_text=search_text,
            title=title,
            section_path=section_path,
            chunk_type=chunk_type,
            parent_chunk_id=parent_chunk_id,
            page_start=page_start,
            page_end=page_end,
            content_hash=content_hash,
            parser_version=parser_version,
            chunker_version=chunker_version,
            created_at=now(),
        )
        self.chunks[chunk_id] = chunk
        return chunk

    async def get_chunks_by_ids(
        self, *, kb_ids: list[int] | tuple[int, ...], chunk_ids: list[int]
    ) -> list[Any]:
        allowed_kb = {int(k) for k in kb_ids}
        wanted = {int(c) for c in chunk_ids}
        return [
            c
            for c in self.chunks.values()
            if int(c.id) in wanted and int(c.kb_id) in allowed_kb
        ]

    async def delete_chunks_by_source(
        self, *, kb_id: int, source_type: str, source_id: int
    ) -> None:
        for cid in [
            cid
            for cid, c in self.chunks.items()
            if int(c.kb_id) == int(kb_id)
            and c.source_type == source_type
            and int(c.source_id) == int(source_id)
        ]:
            self.chunks.pop(cid, None)

    async def get_kb_names(self, kb_ids: list[int] | tuple[int, ...]) -> dict[int, str]:
        wanted = {int(k) for k in kb_ids}
        return {
            int(b.id): str(b.name)
            for b in self.bases.values()
            if int(b.id) in wanted
        }

    async def get_source_titles(
        self,
        *,
        kb_ids: list[int] | tuple[int, ...],
        source_type: str,
        source_ids: list[int],
    ) -> dict[int, str]:
        wanted_kb = {int(k) for k in kb_ids}
        wanted_ids = {int(i) for i in source_ids}
        if source_type == "text":
            return {
                int(i.id): str(i.title or "")
                for i in self.items.values()
                if int(i.kb_id) in wanted_kb and int(i.id) in wanted_ids
            }
        return {
            int(d.id): str(d.filename or "")
            for d in self.documents.values()
            if int(d.kb_id) in wanted_kb and int(d.id) in wanted_ids
        }

    # ── 历史 ──

    async def add_event(
        self,
        *,
        kb_id: int,
        action: str,
        target_type: str,
        target_id: int | None,
        title: str,
        detail: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> Any:
        event = SimpleNamespace(
            id=self._next_id(),
            kb_id=kb_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            title=title[:160],
            detail=detail,
            data=data or {},
            created_at=now(),
        )
        self.events.append(event)
        return event

    async def list_events(
        self, kb_id: int, *, limit: int, before_id: int | None = None
    ) -> list[Any]:
        rows = [e for e in self.events if int(e.kb_id) == int(kb_id)]
        if before_id is not None:
            rows = [e for e in rows if int(e.id) < int(before_id)]
        rows.sort(key=lambda e: int(e.id), reverse=True)
        return rows[:limit]

    # ── Agent 授权 ──

    def _agent_owned(self, owner_user_id: int, agent_id: int) -> Any | None:
        if self.agent_repo is None:
            return None
        agent = self.agent_repo.agents.get(int(agent_id))
        if (
            agent is None
            or int(agent.owner_user_id) != int(owner_user_id)
            or agent.status == "deleted"
        ):
            return None
        return agent

    async def list_agent_grants(
        self, *, owner_user_id: int, agent_id: int
    ) -> list[tuple[Any, str]]:
        if self._agent_owned(owner_user_id, agent_id) is None:
            return []
        rows: list[tuple[Any, str]] = []
        for (aid, kid), permission in sorted(self.grants.items()):
            if int(aid) != int(agent_id):
                continue
            kb = self.bases.get(int(kid))
            if kb is not None and int(kb.owner_user_id) == int(owner_user_id):
                rows.append((kb, permission))
        rows.sort(key=lambda pair: int(pair[0].id))
        return rows

    async def get_agent_authorized_kb_ids(
        self, *, agent_id: int, owner_user_id: int
    ) -> list[int]:
        if self._agent_owned(owner_user_id, agent_id) is None:
            return []
        return sorted(
            int(kid)
            for (aid, kid), permission in self.grants.items()
            if int(aid) == int(agent_id)
            and permission == "query"
            and int(kid) in self.bases
            and int(self.bases[int(kid)].owner_user_id) == int(owner_user_id)
        )

    async def replace_agent_grants(
        self,
        *,
        owner_user_id: int,
        agent_id: int,
        kb_ids: list[int] | tuple[int, ...],
        permission: str = "query",
    ) -> bool:
        if self._agent_owned(owner_user_id, agent_id) is None:
            return False
        unique = sorted({int(k) for k in kb_ids if int(k) > 0})
        for kb_id in unique:
            kb = self.bases.get(kb_id)
            if kb is None or int(kb.owner_user_id) != int(owner_user_id):
                return False
        for key in [k for k in self.grants if int(k[0]) == int(agent_id)]:
            self.grants.pop(key, None)
        for kb_id in unique:
            self.grants[(int(agent_id), kb_id)] = permission
        if self.agent_repo is not None:
            self.agent_repo.grant_counts[int(agent_id)] = len(unique)
        return True


class FakeLlm:
    def __init__(
        self,
        *,
        reply: str = "你好,我是 Agent",
        replies: list[str] | None = None,
        raise_on_chat: bool = False,
        raise_on_embed: bool = False,
        chat_errors: list[Exception | None] | None = None,
    ) -> None:
        self.reply = reply
        self.replies = list(replies) if replies is not None else None
        self.raise_on_chat = raise_on_chat
        self.raise_on_embed = raise_on_embed
        self.chat_errors = list(chat_errors or [])
        self.embed_calls: list[list[str]] = []
        self.calls: list[list[Any]] = []
        self.billing_local_ids: list[int | None] = []
        self.temperatures: list[float | None] = []
        self.max_tokens: list[int | None] = []
        self.chat_model = "fake-chat"

    async def embed(self, input: str | list[str]) -> list[list[float]]:
        batch = [input] if isinstance(input, str) else input
        self.embed_calls.append(list(batch))
        if self.raise_on_embed:
            raise RuntimeError("embedding 服务不可用")
        return [[0.1, 0.2, 0.3] for _ in batch]

    async def chat_with_usage(
        self,
        messages: Any,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Any:
        self.calls.append(list(messages))
        self.temperatures.append(temperature)
        self.max_tokens.append(max_tokens)
        self.billing_local_ids.append(billing_local_user_id.get())
        if self.chat_errors:
            err = self.chat_errors.pop(0)
            if err is not None:
                raise err
        if self.raise_on_chat:
            raise RuntimeError("LLM 服务不可用")
        content = self.replies.pop(0) if self.replies else self.reply
        return SimpleNamespace(
            content=content,
            prompt_tokens=12,
            completion_tokens=3,
            latency_ms=5,
        )

    async def chat(
        self,
        messages: Any,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        result = await self.chat_with_usage(
            messages, temperature=temperature, max_tokens=max_tokens
        )
        return str(result.content)


class FakeStore:
    """KnowledgeChunkStore 内存 fake(支持授权检索记录与按库删除)."""

    def __init__(self) -> None:
        self.points: dict[str, KnowledgePoint] = {}
        self.upsert_calls: list[list[KnowledgePoint]] = []
        self.delete_ids_calls: list[list[str]] = []
        self.delete_kb_calls: list[int] = []
        self.search_calls: list[dict[str, Any]] = []
        self.search_results: list[KnowledgeHit] | None = None
        self.pinged = 0
        self.fail_delete_ids = False
        self.fail_delete_kb = False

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

    async def delete_by_kb(self, kb_id: int) -> None:
        self.delete_kb_calls.append(int(kb_id))
        if self.fail_delete_kb:
            raise RuntimeError("删除知识库向量失败")
        for pid in [pid for pid, p in self.points.items() if int(p.kb_id) == int(kb_id)]:
            self.points.pop(pid, None)

    async def search_authorized(
        self,
        owner_user_id: int,
        kb_ids: list[int] | tuple[int, ...],
        vector: list[float],
        top_k: int,
    ) -> list[KnowledgeHit]:
        self.search_calls.append(
            {
                "owner_user_id": owner_user_id,
                "kb_ids": list(kb_ids),
                "vector": vector,
                "top_k": top_k,
            }
        )
        if self.search_results is not None:
            allowed = {int(k) for k in kb_ids}
            owner = int(owner_user_id)
            return [
                hit
                for hit in self.search_results
                if int(hit.owner_user_id) == owner and int(hit.kb_id) in allowed
            ][:top_k]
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
        self.messages: list[dict[str, Any]] = [
            {"id": 123, "senderId": 42, "content": "@小助手 你好", "type": "text"}
        ]
        self.group_info: dict[str, Any] | None = {"name": "项目群", "members": []}
        self.pulls: list[dict[str, Any]] = []
        self.sends: list[dict[str, Any]] = []
        self.raise_on_pull = False
        self.raise_on_send_bot: int | None = None
        self.raise_on_group_info = False
        self.has_more = False
        self.next_before_seq = 0
        self.groups: list[int] = []
        self.raise_on_list_groups = False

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
            "data": {"botUserId": self.next_bot_id, "username": f"agent_user_{agent_id}"},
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
        self,
        conversation_id: str,
        limit: int,
        before_seq: int,
        bot_user_id: int,
        *,
        after_seq: int | None = None,
    ) -> dict[str, Any]:
        record: dict[str, Any] = {
            "conversation_id": conversation_id,
            "limit": limit,
            "before_seq": before_seq,
            "bot_user_id": bot_user_id,
        }
        if after_seq is not None:
            record["after_seq"] = after_seq
        self.pulls.append(record)
        if self.raise_on_pull:
            raise BizAPIError(500, "pull 失败")
        data = list(self.messages)
        if after_seq is not None:
            data = [
                m for m in data if int(m.get("seq", 0)) > int(after_seq)
            ]
            data.sort(key=lambda m: int(m.get("seq", 0)))
            if len(data) > limit:
                page = data[:limit]
                return {
                    "success": True,
                    "data": page,
                    "hasMore": True,
                    "nextAfterSeq": int(page[-1].get("seq", 0)),
                    "beforeSeq": 0,
                }
            return {
                "success": True,
                "data": data,
                "hasMore": False,
                "nextAfterSeq": int(data[-1].get("seq", 0)) if data else int(after_seq),
                "beforeSeq": 0,
            }
        if before_seq > 0:
            data = [
                m
                for m in data
                if int(m.get("seq", 0)) < before_seq
            ]
        return {
            "success": True,
            "data": data,
            "hasMore": self.has_more,
            "beforeSeq": self.next_before_seq,
        }

    async def list_bot_groups(self, bot_user_id: int) -> dict[str, Any]:
        if self.raise_on_list_groups:
            raise BizAPIError(500, "list groups 失败")
        return {
            "success": True,
            "data": [{"groupId": int(gid)} for gid in self.groups],
        }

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


class FakeDocumentStorage:
    """对象存储内存 fake:dict[key, bytes],可注入失败模拟 COS/S3 异常."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}
        self.deleted_keys: list[str] = []
        self.fail_put = False
        self.fail_get = False
        self.fail_delete = False

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        if self.fail_put:
            raise DocumentStorageError("对象存储写入失败(Test)")
        self.objects[key] = data
        self.content_types[key] = content_type

    async def get_bytes(self, key: str) -> bytes:
        if self.fail_get or key not in self.objects:
            raise DocumentStorageError("对象存储读取失败(NoSuchKey)")
        return self.objects[key]

    async def delete(self, key: str) -> None:
        if self.fail_delete:
            raise DocumentStorageError("对象存储删除失败(Test)")
        self.deleted_keys.append(key)
        self.objects.pop(key, None)

    async def close(self) -> None:
        return None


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

    async def retrieve_for_agent(
        self,
        agent_id: int,
        owner_user_id: int,
        query: str,
        top_k: int,
        *,
        expand_context: bool = False,
    ) -> list[Any]:
        call: dict[str, Any] = {
            "agent_id": agent_id,
            "owner_user_id": owner_user_id,
            "query": query,
            "top_k": top_k,
        }
        if expand_context:
            call["expand_context"] = True
        self.calls.append(call)
        if self.raise_on_retrieve:
            raise RuntimeError("检索失败")
        return list(self.chunks)


def make_settings(tmp_path: Path | None = None, **overrides: Any) -> Any:
    base: dict[str, Any] = {
        "max_agents_per_user": 10,
        "max_knowledge_bases_per_user": 20,
        "document_max_bytes": 1024 * 1024,
        "document_s3_endpoint": "http://localhost:4566",
        "document_s3_region": "us-east-1",
        "document_s3_bucket": "agent-documents",
        "document_s3_access_key": "minioadmin",
        "document_s3_secret_key": "minioadmin",
        "document_s3_prefix": "agent-documents/",
        "document_s3_force_path_style": True,
        "document_s3_connect_timeout_seconds": 10.0,
        "document_s3_read_timeout_seconds": 60.0,
        "chunk_size": 50,
        "chunk_overlap": 10,
        "embed_batch": 2,
        "milvus_address": "localhost:19530",
        "milvus_token": "",
        "milvus_collection": "knowledge_base_chunks",
        "milvus_vector_size": 3,
        "rag_top_k": 4,
        "group_agent_context_limit": 40,
        "group_agent_rate_limit_per_min": 3,
        "group_agent_context_max_chars": 2400,
        "llm_context_window_tokens": 1048576,
        "group_agent_model_safety_tokens": 256,
        "group_agent_history_max_messages": 12,
        "group_agent_history_max_chars": 3200,
        "group_agent_history_message_max_chars": 300,
        "group_agent_current_max_chars": 3000,
        "group_agent_current_middle_max_chars": 1200,
        "group_agent_current_middle_block_max_chars": 400,
        "group_agent_gap_bridge_enabled": True,
        "group_agent_gap_max_messages": 12,
        "group_agent_gap_max_chars": 2000,
        "group_agent_gap_message_max_chars": 300,
        "group_agent_gap_sync_summary_enabled": True,
        "group_agent_gap_sync_summary_timeout_seconds": 6.0,
        "group_agent_knowledge_max_chars": 3000,
        "group_agent_knowledge_chunk_max_chars": 1200,
        "group_agent_memory_max_chars": 600,
        "group_agent_memory_max_items": 8,
        "group_agent_memory_max_chars_per_item": 200,
        "group_agent_memory_max_per_group": 50,
        "group_agent_memory_trigger_messages": 8,
        "group_agent_memory_trigger_chars": 1600,
        "group_agent_memory_batch_messages": 100,
        "group_agent_memory_batch_chars": 20000,
        "group_agent_memory_max_ops_per_run": 10,
        "group_agent_memory_manage_enabled": True,
        "group_agent_summary_max_chars": 800,
        "group_agent_summary_trigger_messages": 12,
        "group_agent_summary_trigger_chars": 3200,
        "group_agent_summary_batch_messages": 100,
        "group_agent_summary_batch_chars": 20000,
        "group_agent_summary_max_batches_per_run": 5,
        "group_agent_summary_pull_max_pages": 20,
        "group_agent_summary_rescan_enabled": True,
        "group_agent_summary_rescan_interval_seconds": 60,
        "group_agent_prompt_max_tokens": 16000,
        "group_agent_reserve_output_tokens": 512,
        "group_agent_max_tokens": 512,
        "group_agent_temperature": None,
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
