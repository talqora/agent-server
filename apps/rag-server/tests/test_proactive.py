"""主动引擎(S6)单测:决策降级、五类行动、事件幂等、日限额。

LLM 用可编程 Fake(按序返回不同决策);biz/memory/federated 用桩记录调用;
DB 用带 upsert/查询语义的简化 Fake 会话。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from rag_server.db.models import AgentBot, DraftedReply, ProactiveDecision, UserAgentSettings
from rag_server.modules.proactive.service import ProactiveService
from sqlalchemy.dialects.postgresql import Insert


class FakeFederated:
    def __init__(self, mapping: dict[int, int]) -> None:
        self._mapping = mapping

    async def resolve_local_user_id(self, issuer: str, subject: str) -> int | None:
        return self._mapping.get(int(subject))


class FakeLlm:
    def __init__(self) -> None:
        self.replies: list[str] = []

    async def chat(self, messages, temperature=None):
        raw = self.replies.pop(0) if self.replies else '{"decision": "ignore", "content": ""}'
        return raw


class FakeBiz:
    def __init__(self, group_members: list[dict[str, Any]] | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.synced: list[dict[str, Any]] = []
        # 群资料桩(None = 拉取失败,测昵称降级)
        self.group_members = group_members

    async def send_message_bot(
        self,
        bot_user_id,
        conversation_id,
        client_msg_id,
        content,
        msg_type="text",
        mentions=None,
        extra=None,
    ):
        self.sent.append(
            {
                "bot_user_id": bot_user_id,
                "conversation_id": conversation_id,
                "content": content,
                "extra": extra,
            }
        )
        return {"success": True}

    async def pull_group_info(self, group_id, bot_user_id):
        if self.group_members is None:
            raise RuntimeError("群资料拉取失败")
        return {
            "success": True,
            "data": {"groupId": group_id, "name": "g", "members": self.group_members},
        }

    async def sync_settings(self, user_id, proactive_enabled=None, chat_index_enabled=None):
        self.synced.append({"user_id": user_id, "proactive": proactive_enabled})
        return {"success": True}


class FakeMemories:
    def __init__(self) -> None:
        self.added: list[dict[str, Any]] = []

    async def profile_text(self, user_id):
        return ""

    async def retrieve_text(self, user_id, query):
        return ""

    async def add_memory(self, user_id, kind, content, confidence):
        self.added.append({"user_id": user_id, "kind": kind, "content": content})
        return 1


class FakeStore:
    def __init__(self) -> None:
        self.decisions: dict[int, ProactiveDecision] = {}
        self.drafts: dict[int, DraftedReply] = {}
        self.settings: dict[int, UserAgentSettings] = {}
        self.bots: list[AgentBot] = []
        self.today_remind_count = 0  # _remind_allowed 的 count 查询结果桩
        self._next = 100

    def next_id(self) -> int:
        self._next += 1
        return self._next


class FakeSession:
    def __init__(self, store: FakeStore) -> None:
        self._s = store

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    def add(self, row: Any) -> None:
        if isinstance(row, ProactiveDecision):
            row.id = self._s.next_id()
            self._s.decisions[row.event_id] = row
        elif isinstance(row, DraftedReply):
            row.id = self._s.next_id()
            self._s.drafts[row.id] = row
        elif isinstance(row, UserAgentSettings):
            # 模拟 flush 时的 Python default
            if row.chat_index_enabled is None:
                row.chat_index_enabled = False
            if row.proactive_enabled is None:
                row.proactive_enabled = False
            if row.auto_reply_groups is None:
                row.auto_reply_groups = []
            if row.daily_remind_limit is None:
                row.daily_remind_limit = 10
            self._s.settings[row.user_id] = row

    async def flush(self) -> None:
        pass

    async def commit(self) -> None:
        pass

    async def get(self, model: Any, key: Any) -> Any:
        if model is UserAgentSettings:
            return self._s.settings.get(key)
        return None

    async def scalar(self, stmt: Any) -> Any:
        text = str(stmt)
        params = stmt.compile().params
        if "agent_bots" in text:
            return self._s.bots[0] if self._s.bots else None
        if "drafted_replies" in text:
            did = int(next(v for k, v in params.items() if k.startswith("id")))
            return self._s.drafts.get(did)
        if "user_agent_settings" in text:
            uid = int(next(v for k, v in params.items() if k.startswith("user_id")))
            return self._s.settings.get(uid)
        if "proactive_decisions" in text and "count" in text:
            return self._s.today_remind_count
        if "proactive_decisions" in text:
            eid = int(next(v for k, v in params.items() if k.startswith("event_id")))
            return self._s.decisions.get(eid)
        return None

    async def scalars(self, stmt: Any) -> Any:
        text = str(stmt)
        if "drafted_replies" in text:
            return SimpleNamespace(
                all=lambda: [d for d in self._s.drafts.values() if d.status == "draft"]
            )
        return SimpleNamespace(all=lambda: [])

    async def execute(self, stmt: Any) -> Any:
        # pg_insert(UserAgentSettings) upsert 语义(与实现 ON CONFLICT 对齐)
        if isinstance(stmt, Insert) and "user_agent_settings" in str(stmt):
            params = stmt.compile().params
            uid = int(params["user_id"])
            row = self._s.settings.get(uid)
            if row is None:
                row = UserAgentSettings(user_id=uid)
                # 模拟 server_default(与真实 DB 列默认一致,不能留 None)
                row.chat_index_enabled = False
                row.proactive_enabled = False
                row.auto_reply_groups = []
                row.daily_remind_limit = 10
                self._s.settings[uid] = row
            # values 里的字段直接覆盖(参数名无 _1 后缀的是 values 部分)
            if "proactive_enabled" in params:
                row.proactive_enabled = bool(params["proactive_enabled"])
            if "daily_remind_limit" in params:
                row.daily_remind_limit = int(params["daily_remind_limit"])
            if "auto_reply_groups" in params:
                row.auto_reply_groups = params["auto_reply_groups"]
        return SimpleNamespace()


class FakeSessionFactory:
    def __init__(self, store: FakeStore) -> None:
        self._store = store

    def __call__(self) -> FakeSession:
        return FakeSession(self._store)


def make_service(
    llm: FakeLlm | None = None,
    store: FakeStore | None = None,
    id_map: dict[int, int] | None = None,
    biz: FakeBiz | None = None,
) -> tuple[ProactiveService, FakeStore, FakeBiz, FakeMemories, FakeLlm]:
    store = store or FakeStore()
    biz = biz or FakeBiz()
    memories = FakeMemories()
    llm = llm or FakeLlm()
    svc = ProactiveService(
        session_factory=FakeSessionFactory(store),
        llm=llm,
        settings=SimpleNamespace(),
        biz=biz,
        memories=memories,
        federated=FakeFederated(id_map or {700: 7}),
        federated_issuer="http://test",
    )
    return svc, store, biz, memories, llm


def event(biz_uid: int = 700, **overrides: Any) -> dict[str, Any]:
    base = {
        "serverMsgId": 501,
        "conversationId": "group_9",
        "seq": 3,
        "senderId": 42,
        "mentionedUserIds": [biz_uid],
    }
    base.update(overrides)
    return base


@pytest.mark.asyncio
async def test_ignore_decision_no_action() -> None:
    llm = FakeLlm()
    llm.replies = ['{"decision": "ignore", "content": ""}']
    svc, store, biz, mem, _ = make_service(llm=llm)

    await svc.handle_user_mentioned(event())

    assert biz.sent == [] and mem.added == [] and store.drafts == {}
    assert store.decisions[501].decision == "ignore"


@pytest.mark.asyncio
async def test_remind_sends_assistant_message() -> None:
    llm = FakeLlm()
    llm.replies = ['{"decision": "remind", "content": "有人在群里找你"}']
    svc, store, biz, _, _ = make_service(llm=llm)

    await svc.handle_user_mentioned(event())

    assert len(biz.sent) == 1
    sent = biz.sent[0]
    assert sent["bot_user_id"] == 10302
    assert sent["conversation_id"] == "single_700_10302"
    assert "[主动提醒]" in sent["content"]
    assert store.decisions[501].decision == "remind"


@pytest.mark.asyncio
async def test_llm_failure_falls_back_to_remind() -> None:
    llm = FakeLlm()
    llm.replies = ["not-json-at-all"]
    svc, store, biz, _, _ = make_service(llm=llm)

    await svc.handle_user_mentioned(event())

    assert store.decisions[501].decision == "remind"
    assert len(biz.sent) == 1


@pytest.mark.asyncio
async def test_draft_created_for_draft_decision() -> None:
    llm = FakeLlm()
    llm.replies = ['{"decision": "draft", "content": "我下午有空,稍后回你"}']
    svc, store, _, _, _ = make_service(llm=llm)

    await svc.handle_user_mentioned(event(conversationId="group_9"))

    assert len(store.drafts) == 1
    draft = next(iter(store.drafts.values()))
    assert draft.status == "draft"
    assert draft.conversation_id == "group_9"
    assert store.decisions[501].decision == "draft"


@pytest.mark.asyncio
async def test_auto_reply_requires_group_enabled() -> None:
    llm = FakeLlm()
    llm.replies = ['{"decision": "auto_reply", "content": "他稍后回复"}']
    store = FakeStore()
    store.settings[7] = UserAgentSettings(user_id=7, auto_reply_groups=[{"groupId": 9}])
    store.bots = [AgentBot(bot_user_id=99, group_id=9, owner_user_id=700, enabled=True)]
    svc, _, biz, _, _ = make_service(llm=llm, store=store)

    await svc.handle_user_mentioned(event())

    assert store.decisions[501].decision == "auto_reply"
    assert len(biz.sent) == 1
    assert biz.sent[0]["bot_user_id"] == 99
    assert "代答" in biz.sent[0]["content"]


@pytest.mark.asyncio
async def test_auto_reply_blocked_when_group_not_enabled() -> None:
    llm = FakeLlm()
    llm.replies = ['{"decision": "auto_reply", "content": "他稍后回复"}']
    store = FakeStore()
    store.settings[7] = UserAgentSettings(user_id=7, auto_reply_groups=[])  # 未开启任何群
    svc, _, biz, _, _ = make_service(llm=llm, store=store)

    await svc.handle_user_mentioned(event())

    assert biz.sent == []  # 代答被拦(逐群开关)


@pytest.mark.asyncio
async def test_event_replay_skipped_by_decision_dedup() -> None:
    llm = FakeLlm()
    llm.replies = [
        '{"decision": "remind", "content": "x"}',
        '{"decision": "remind", "content": "y"}',
    ]
    svc, store, biz, _, _ = make_service(llm=llm)

    await svc.handle_user_mentioned(event())
    await svc.handle_user_mentioned(event())  # 同 serverMsgId 重放

    assert len(biz.sent) == 1
    assert len(store.decisions) == 1


@pytest.mark.asyncio
async def test_record_writes_memory() -> None:
    llm = FakeLlm()
    llm.replies = ['{"decision": "record", "content": "用户周六去爬山"}']
    svc, store, _, mem, _ = make_service(llm=llm)

    await svc.handle_user_mentioned(event())

    assert len(mem.added) == 1
    assert mem.added[0]["kind"] == "episodic"
    assert store.decisions[501].decision == "record"


@pytest.mark.asyncio
async def test_remind_carries_jump_extra() -> None:
    """提醒消息带结构化跳转信息(前端「查看原文」按钮数据来源,V-K1)。"""
    llm = FakeLlm()
    llm.replies = ['{"decision": "remind", "content": "有人在群里找你"}']
    svc, _, biz, _, _ = make_service(llm=llm)

    await svc.handle_user_mentioned(event(conversationId="group_9", seq=3))

    assert len(biz.sent) == 1
    assert biz.sent[0]["extra"] == {"agentRemind": {"conversationId": "group_9", "seq": 3}}


@pytest.mark.asyncio
async def test_auto_reply_uses_nickname_label() -> None:
    """代答标注用昵称(而非裸数字 id);失败降级数字 id。"""
    llm = FakeLlm()
    llm.replies = ['{"decision": "auto_reply", "content": "他稍后回复"}']
    store = FakeStore()
    store.settings[7] = UserAgentSettings(user_id=7, auto_reply_groups=[{"groupId": 9}])
    store.bots = [AgentBot(bot_user_id=99, group_id=9, owner_user_id=700, enabled=True)]
    biz = FakeBiz(
        group_members=[
            {"userId": 42, "username": "u42", "nickname": "老王"},
            {"userId": 700, "username": "u700", "nickname": "老李"},
        ]
    )
    svc, _, _, _, _ = make_service(llm=llm, store=store, biz=biz)

    await svc.handle_user_mentioned(event())

    assert "代答" in biz.sent[0]["content"]
    assert "(由 @老王 的助手代答)" in biz.sent[0]["content"]  # sender=42 → 昵称老王
    assert "700" not in biz.sent[0]["content"]  # 不出现裸数字 id


@pytest.mark.asyncio
async def test_auto_reply_nickname_fallback_to_id() -> None:
    """群资料拉取失败:标注降级为数字 id,代答本身不被阻塞。"""
    llm = FakeLlm()
    llm.replies = ['{"decision": "auto_reply", "content": "他稍后回复"}']
    store = FakeStore()
    store.settings[7] = UserAgentSettings(user_id=7, auto_reply_groups=[{"groupId": 9}])
    store.bots = [AgentBot(bot_user_id=99, group_id=9, owner_user_id=700, enabled=True)]
    biz = FakeBiz(group_members=None)  # 拉取失败
    svc, _, _, _, _ = make_service(llm=llm, store=store, biz=biz)

    await svc.handle_user_mentioned(event())

    assert len(biz.sent) == 1
    assert "(由 @700 的助手代答)" in biz.sent[0]["content"]


@pytest.mark.asyncio
async def test_remind_limit_exceeded_downgrades_ignore() -> None:
    """V-S2 日限额:今日提醒已达上限 → 不再发提醒,决策降级 ignore 但仍留痕。"""
    llm = FakeLlm()
    llm.replies = ['{"decision": "remind", "content": "有人在群里找你"}']
    store = FakeStore()
    store.today_remind_count = 10  # 已到上限(daily_remind_limit 默认 10)
    svc, _, biz, _, _ = make_service(llm=llm, store=store)

    await svc.handle_user_mentioned(event())

    assert biz.sent == []  # 超限不再发提醒
    assert store.decisions[501].decision == "ignore"  # 降级 ignore 但仍留痕


@pytest.mark.asyncio
async def test_update_settings_syncs_biz_switch() -> None:
    svc, store, biz, _, _ = make_service()

    await svc.update_settings(7, biz_subject=700, proactive_enabled=True, daily_remind_limit=5)

    assert store.settings[7].proactive_enabled is True
    assert store.settings[7].daily_remind_limit == 5
    assert {"user_id": 700, "proactive": True} in biz.synced
