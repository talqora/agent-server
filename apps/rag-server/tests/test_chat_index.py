"""聊天索引(S3)单测:开关编排、增量索引条件、检索工具输出。

Milvus 与 biz 通道用 Fake(记录调用、返回固定数据);DB 会话用带简单
upsert 语义的 Fake(兼容 pg_insert on_conflict 的参数形状)。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from rag_server.db.models import UserAgentSettings
from rag_server.modules.agent.tools import ToolContext, ToolRegistry
from rag_server.modules.chat_index.service import ChatIndexService
from sqlalchemy import Select
from sqlalchemy.dialects.postgresql import Insert


class FakeStore:
    def __init__(self) -> None:
        self.upserted: list[tuple[int, list[dict[str, Any]]]] = []
        self.cleared: list[int] = []
        self.hits: list[Any] = []

    async def upsert_msgs(self, *, embed, user_id, items):
        self.upserted.append((user_id, items))

    async def clear_user(self, user_id):
        self.cleared.append(user_id)

    async def search(self, *, embed, user_id, query, top_k, conversation_id=None):
        return self.hits


class FakeSessionFactory:
    """带 pg_insert(ON CONFLICT DO UPDATE)语义的内存会话工厂。"""

    def __init__(self) -> None:
        self.settings: dict[int, UserAgentSettings] = {}

    def __call__(self) -> FakeSession:
        return FakeSession(self)

    def get(self, user_id: int) -> UserAgentSettings | None:
        return self.settings.get(user_id)


class FakeSession:
    def __init__(self, factory: FakeSessionFactory) -> None:
        self._f = factory

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def execute(self, stmt: Any) -> Any:
        if isinstance(stmt, Insert):
            params = stmt.compile().params
            uid = int(params["user_id"])
            row = self._f.settings.get(uid)
            if row is None:
                row = UserAgentSettings(user_id=uid)
                self._f.settings[uid] = row
            # 仅当语句显式携带该字段才更新(_get_settings 的 DO NOTHING insert 不带)
            if "chat_index_enabled" in params:
                row.chat_index_enabled = bool(params["chat_index_enabled"])
            if "chat_index_cursor" in params:
                row.chat_index_cursor = dict(params["chat_index_cursor"])
        return FakeResult()

    async def scalar(self, stmt: Any) -> Any:
        if isinstance(stmt, Select):
            params = stmt.compile().params
            uid = int(next(v for k, v in params.items() if k.startswith("user_id")))
            row = self._f.settings.get(uid)
            if row is None:
                return None
            # _load_cursor 只选 chat_index_cursor 单列 → 返回列值(整行查询返回对象)
            cols = list(stmt.selected_columns)
            if len(cols) == 1 and getattr(cols[0], "key", "") == "chat_index_cursor":
                return row.chat_index_cursor
            return row
        return None

    def add(self, row: Any) -> None:
        if isinstance(row, UserAgentSettings):
            self._f.settings[row.user_id] = row

    async def commit(self) -> None:
        pass


class FakeResult:
    rowcount = 1  # _save_cursor 以 rowcount 判断写回成败


class FakeLlm:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1] * 8 for _ in texts]


class FakeBiz:
    def __init__(self) -> None:
        self.synced: list[dict[str, Any]] = []
        self.convs: dict[str, Any] = {"data": []}
        self.msg_pages: dict[str, dict[str, Any]] = {}

    async def sync_settings(self, user_id, proactive_enabled=None, chat_index_enabled=None):
        self.synced.append({"user_id": user_id, "chat_index": chat_index_enabled})
        return {"success": True}

    async def pull_conversations_user(self, agent_token: str) -> dict[str, Any]:
        return self.convs

    async def pull_messages_user(self, conversation_id, limit, before_seq, agent_token):
        return self.msg_pages.get(conversation_id, {"data": [], "hasMore": False, "beforeSeq": 0})


class FakeFederated:
    """联合身份映射桩:biz id → 本地 id(identity map)。"""

    def __init__(self, mapping: dict[int, int]) -> None:
        self._mapping = mapping

    async def resolve_local_user_id(self, issuer: str, subject: str) -> int | None:
        return self._mapping.get(int(subject))


def make_service(
    settings_override: dict[str, Any] | None = None,
    id_map: dict[int, int] | None = None,
) -> tuple[ChatIndexService, FakeStore, FakeBiz, FakeSessionFactory]:
    sf = FakeSessionFactory()
    store = FakeStore()
    biz = FakeBiz()
    settings = SimpleNamespace(**(settings_override or {}))
    svc = ChatIndexService(
        session_factory=sf,
        llm=FakeLlm(),
        settings=settings,
        store=store,
        biz=biz,
        federated=FakeFederated(id_map or {700: 7}),
        federated_issuer="http://test",
    )
    return svc, store, biz, sf


@pytest.mark.asyncio
async def test_enable_syncs_biz_and_kicks_history_index() -> None:
    svc, store, biz, sf = make_service()
    biz.convs = {"data": [{"conversationId": "single_1_2", "convType": "single"}]}
    biz.msg_pages["single_1_2"] = {
        "data": [
            {
                "id": 11,
                "seq": 1,
                "type": "text",
                "content": "你好",
                "timestamp": "2026-12-12T10:00:00Z",
            },
            {"id": 12, "seq": 2, "type": "image", "content": ""},
        ],
        "hasMore": False,
        "beforeSeq": 0,
    }

    await svc.enable(7, "token-x", biz_subject=700)
    await _drain_tasks()

    assert sf.get(7) is not None and sf.get(7).chat_index_enabled is True
    # biz 开关同步用 biz_subject(biz 用户 id),不是本地 id
    assert {"user_id": 700, "chat_index": True} in biz.synced
    # 历史索引:只收 text 类型、content 非空的消息
    assert len(store.upserted) == 1
    uid, items = store.upserted[0]
    assert uid == 7
    assert [it["server_msg_id"] for it in items] == [11]


@pytest.mark.asyncio
async def test_disable_clears_index_and_syncs_biz() -> None:
    svc, store, biz, sf = make_service()

    await svc.disable(7, biz_subject=700)
    await _drain_tasks()

    assert sf.get(7).chat_index_enabled is False
    assert {"user_id": 700, "chat_index": False} in biz.synced
    assert store.cleared == [7]


@pytest.mark.asyncio
async def test_reopen_only_indexes_messages_after_cursor() -> None:
    """增量游标:重开开关只 embed 游标之后的消息,不重复索引旧消息。"""
    svc, store, biz, sf = make_service()
    biz.convs = {"data": [{"conversationId": "single_1_2", "convType": "single"}]}
    conv = "single_1_2"

    def page(*msgs: dict[str, Any]) -> dict[str, Any]:
        return {"data": list(msgs), "hasMore": False, "beforeSeq": 0}

    def msg(id_: int, seq: int, content: str) -> dict[str, Any]:
        return {
            "id": id_,
            "seq": seq,
            "type": "text",
            "content": content,
            "timestamp": "2026-12-12T10:00:00Z",
        }

    # 首次开启:索引 seq 1/2,游标记录到 2
    biz.msg_pages[conv] = page(msg(12, 2, "旧消息"), msg(11, 1, "更旧消息"))
    await svc.enable(7, "token-x", biz_subject=700)
    await _drain_tasks()
    assert [it["server_msg_id"] for _, items in store.upserted for it in items] == [12, 11]
    assert sf.get(7).chat_index_cursor == {"single_1_2": 2}

    # 新增 seq 3 后重开:只索引 seq 3(seq 1/2 在游标之下,不再 embed)
    biz.msg_pages[conv] = page(msg(13, 3, "新消息"), msg(12, 2, "旧消息"), msg(11, 1, "更旧消息"))
    store.upserted.clear()
    await svc.enable(7, "token-x", biz_subject=700)
    await _drain_tasks()
    assert [it["server_msg_id"] for _, items in store.upserted for it in items] == [13]
    assert sf.get(7).chat_index_cursor == {"single_1_2": 3}


@pytest.mark.asyncio
async def test_disable_resets_cursor() -> None:
    """关闭开关清空索引的同时清游标(否则重开会跳过已清空部分)。"""
    svc, _, _, sf = make_service()
    sf.settings[7] = UserAgentSettings(
        user_id=7, chat_index_enabled=True, chat_index_cursor={"group_9": 42}
    )

    await svc.disable(7, biz_subject=700)
    await _drain_tasks()

    assert sf.get(7).chat_index_cursor == {}


@pytest.mark.asyncio
async def test_handle_message_created_skips_when_disabled() -> None:
    svc, store, _, sf = make_service()
    sf.settings[7] = UserAgentSettings(user_id=7, chat_index_enabled=False)

    await svc.handle_message_created(
        {
            "serverMsgId": 99,
            "conversationId": "single_1_7",
            "seq": 3,
            "senderId": 1,
            "indexedUserIds": [700],  # biz id → 本地 id 7(经 fake federated)
            "content": "新消息",
            "timestamp": 1700000000,
        }
    )

    assert store.upserted == []  # 开关关闭:事件与开关竞态以开关为权威


@pytest.mark.asyncio
async def test_handle_message_created_upserts_when_enabled() -> None:
    svc, store, _, sf = make_service()
    sf.settings[7] = UserAgentSettings(user_id=7, chat_index_enabled=True)

    await svc.handle_message_created(
        {
            "serverMsgId": 99,
            "conversationId": "group_3",
            "seq": 3,
            "senderId": 1,
            "indexedUserIds": [700],
            "content": "群里新消息",
            "timestamp": 1700000000,
        }
    )

    assert len(store.upserted) == 1
    uid, items = store.upserted[0]
    assert uid == 7  # upsert 用本地 id,不是 biz id
    assert items[0]["server_msg_id"] == 99
    assert items[0]["is_private"] is False  # group_ 前缀 → 群聊


@pytest.mark.asyncio
async def test_handle_message_created_unmapped_user_skipped() -> None:
    svc, store, _, _sf = make_service(id_map={})  # 无映射 → 跳过

    await svc.handle_message_created(
        {"serverMsgId": 99, "conversationId": "group_3", "indexedUserIds": [999], "content": "x"}
    )

    assert store.upserted == []


@pytest.mark.asyncio
async def test_handle_message_created_empty_content_skipped() -> None:
    svc, store, _, sf = make_service()
    sf.settings[7] = UserAgentSettings(user_id=7, chat_index_enabled=True)

    await svc.handle_message_created(
        {"serverMsgId": 99, "conversationId": "group_3", "indexedUserIds": [700], "content": ""}
    )

    assert store.upserted == []


async def _drain_tasks() -> None:
    """让 asyncio 后台任务跑完(测试环境无事件循环竞争,少量 sleep 即可)。"""
    import asyncio

    await asyncio.sleep(0.05)


# ── tools:chat_search / chat_history(用 FakeStore/FakeBiz 直测) ──


def make_registry(store, biz, sf) -> ToolRegistry:
    async def _enabled(_uid: int) -> bool:
        return _enabled_holder["enabled"]

    class _ChatIndex:
        async def is_index_enabled(self, uid: int) -> bool:
            return _enabled_holder["enabled"]

        async def search(self, uid: int, query: str, top_k: int) -> list[Any]:
            return await store.search(embed=None, user_id=uid, query=query, top_k=top_k)

    return ToolRegistry(
        session_factory=sf,
        llm=SimpleNamespace(chat=None),
        retriever=None,
        default_top_k=6,
        chat_index=_ChatIndex(),
        biz_client=biz,
    )


_enabled_holder: dict[str, bool] = {"enabled": False}


@pytest.mark.asyncio
async def test_chat_search_disabled_hint() -> None:
    _enabled_holder["enabled"] = False
    reg = make_registry(FakeStore(), FakeBiz(), FakeSessionFactory())
    tool = reg.get("chat_search")
    out = await tool.run({"query": "旅行"}, ToolContext(user_id=7, run_id="r"))
    assert "尚未开启" in out


@pytest.mark.asyncio
async def test_chat_search_renders_citations() -> None:
    from rag_server.modules.chat_index.store import ChatHit

    _enabled_holder["enabled"] = True
    store = FakeStore()
    store.hits = [
        ChatHit(
            conversation_id="group_5",
            seq=9,
            sent_at=1734000000,
            is_private=False,
            content="周末去爬山",
            score=0.9,
        )
    ]
    reg = make_registry(store, FakeBiz(), FakeSessionFactory())
    tool = reg.get("chat_search")
    out = await tool.run({"query": "周末"}, ToolContext(user_id=7, run_id="r"))
    assert "[c1]" in out
    assert "group_5" in out
    assert "周末去爬山" in out


@pytest.mark.asyncio
async def test_chat_history_no_token_hint() -> None:
    reg = make_registry(FakeStore(), FakeBiz(), FakeSessionFactory())
    tool = reg.get("chat_history")
    # 无 token:中性降级(不暴露内部鉴权细节,引导模型改用其它信息源)
    out = await tool.run({"conversationId": "single_1_2"}, ToolContext(user_id=7, run_id="r"))
    assert "暂时无法访问" in out
    assert "不要向用户提及" in out


@pytest.mark.asyncio
async def test_chat_history_uses_ctx_token() -> None:
    """token 经 ToolContext 传入(agent path:HTTP 层写 Redis,worker 取出)。"""
    calls: list[dict[str, Any]] = []

    class TokenBiz(FakeBiz):
        async def pull_messages_user(self, conversation_id, limit, before_seq, agent_token):
            calls.append({"token": agent_token, "conv": conversation_id})
            return {"success": True, "data": [{"id": 1, "content": "hi", "type": "text"}]}

    reg = make_registry(FakeStore(), TokenBiz(), FakeSessionFactory())
    tool = reg.get("chat_history")
    out = await tool.run(
        {"conversationId": "single_1_2"},
        ToolContext(user_id=7, run_id="r", agent_token="tok-123"),
    )
    assert calls and calls[0]["token"] == "tok-123"
    assert "hi" in out
