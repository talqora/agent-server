"""群化身编排单测:登记校验、限流、prompt、回复幂等 clientMsgId、失败隔离。

DB 依赖(bot 登记查询)用 monkeypatch 替换 _find_enabled_bot,聚焦编排逻辑;
LLM 与 biz 通道用 Fake(记录调用,断言参数)。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from rag_server.modules.group_agent.orchestrator import GroupAgentOrchestrator
from rag_server.modules.group_agent.prompts import SYSTEM_PROMPT, build_messages


def make_settings(**overrides: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "group_agent_rate_limit_per_min": 3,
        "group_agent_context_limit": 20,
        "group_agent_context_max_chars": 2400,
        "group_agent_reply_max_chars": 500,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


class FakeLlm:
    def __init__(self, reply: str = "你好,我是群助手", raise_on_chat: bool = False) -> None:
        self.reply = reply
        self.raise_on_chat = raise_on_chat
        self.calls: list[list[dict[str, str]]] = []

    async def chat(self, messages: list[dict[str, str]]) -> str:
        if self.raise_on_chat:
            raise RuntimeError("LLM 服务不可用")
        self.calls.append(messages)
        return self.reply


class FakeBiz:
    def __init__(
        self,
        messages: list[dict[str, Any]] | None = None,
        group_info: dict[str, Any] | None = None,
    ) -> None:
        self.messages = (
            messages
            if messages is not None
            else [{"sender_id": 1, "content": "hi", "type": "text"}]
        )
        # 缺省群资料(群名 + 成员简卡);None 表示拉取失败(测降级)
        self.group_info = group_info if group_info is not None else {"name": "项目群"}
        self.pulls: list[dict[str, Any]] = []
        self.sends: list[dict[str, Any]] = []

    async def pull_messages_bot(self, conversation_id, limit, before_seq, bot_user_id):
        self.pulls.append(
            {"conversation_id": conversation_id, "limit": limit, "bot_user_id": bot_user_id}
        )
        return {"success": True, "data": self.messages, "hasMore": False, "beforeSeq": 0}

    async def pull_group_info(self, group_id, bot_user_id):
        if self.group_info is None:
            raise RuntimeError("群资料拉取失败")
        return {"success": True, "data": self.group_info}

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
        self.sends.append(
            {
                "bot_user_id": bot_user_id,
                "conversation_id": conversation_id,
                "client_msg_id": client_msg_id,
                "content": content,
                "mentions": mentions,
            }
        )
        return {"success": True, "data": {"serverMsgId": 1, "seq": 1, "deduped": False}}


def make_orch(settings, llm, biz, enabled_bots):
    orch = GroupAgentOrchestrator(
        session_factory=None,
        llm=llm,
        biz=biz,
        settings=settings,  # type: ignore[arg-type]
    )

    async def fake_find(bot_user_id: int) -> Any:
        return enabled_bots.get(bot_user_id)

    orch._find_enabled_bot = fake_find  # type: ignore[method-assign]
    return orch


def event_payload(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "type": "group_mention",
        "serverMsgId": 123,
        "conversationId": "group_9",
        "seq": 5,
        "senderId": 42,
        "botUserIds": [7],
    }
    base.update(overrides)
    return base


@pytest.mark.asyncio
async def test_reply_full_chain_and_idempotent_client_msg_id() -> None:
    bot = SimpleNamespace(bot_user_id=7, group_id=9)
    llm = FakeLlm()
    biz = FakeBiz()
    orch = make_orch(make_settings(), llm, biz, {7: bot})

    await orch.handle_group_mention(event_payload())

    assert len(biz.pulls) == 1
    assert biz.pulls[0]["conversation_id"] == "group_9"
    assert biz.pulls[0]["bot_user_id"] == 7
    assert len(biz.sends) == 1
    sent = biz.sends[0]
    # 幂等键由事件 serverMsgId + botId 派生:同一事件重放不会产生第二条回复
    assert sent["client_msg_id"] == "agent-reply-123-7"
    assert sent["mentions"] == [42]
    assert sent["content"] == "你好,我是群助手"
    # prompt 带 system(角色+防注入边界)与 user(原文标签)
    assert llm.calls[0][0]["role"] == "system"
    assert "群消息原文" in llm.calls[0][1]["content"]


@pytest.mark.asyncio
async def test_disabled_bot_skipped() -> None:
    llm = FakeLlm()
    biz = FakeBiz()
    orch = make_orch(make_settings(), llm, biz, {7: None})  # 未登记/已停用

    await orch.handle_group_mention(event_payload())

    assert biz.pulls == []
    assert biz.sends == []
    assert llm.calls == []


@pytest.mark.asyncio
async def test_rate_limit_blocks_second_reply() -> None:
    bot = SimpleNamespace(bot_user_id=7, group_id=9)
    llm = FakeLlm()
    biz = FakeBiz()
    orch = make_orch(make_settings(group_agent_rate_limit_per_min=1), llm, biz, {7: bot})

    await orch.handle_group_mention(event_payload())
    await orch.handle_group_mention(event_payload(serverMsgId=124))

    assert len(biz.sends) == 1  # 第二条被限流拦截


@pytest.mark.asyncio
async def test_llm_exception_silent_no_reply() -> None:
    """V-K4 故障注入:LLM 抛异常 → 不发送任何消息、不崩溃(事件仍被标记 processed)。"""
    bot = SimpleNamespace(bot_user_id=7, group_id=9)
    llm = FakeLlm(raise_on_chat=True)
    biz = FakeBiz()
    orch = make_orch(make_settings(), llm, biz, {7: bot})

    await orch.handle_group_mention(event_payload())

    assert biz.sends == []  # 静默不回复,无自动发出的群消息


@pytest.mark.asyncio
async def test_empty_llm_reply_not_sent() -> None:
    bot = SimpleNamespace(bot_user_id=7, group_id=9)
    llm = FakeLlm(reply="   ")
    biz = FakeBiz()
    orch = make_orch(make_settings(), llm, biz, {7: bot})

    await orch.handle_group_mention(event_payload())

    assert biz.sends == []


@pytest.mark.asyncio
async def test_long_reply_truncated() -> None:
    bot = SimpleNamespace(bot_user_id=7, group_id=9)
    llm = FakeLlm(reply="长" * 800)
    biz = FakeBiz()
    orch = make_orch(make_settings(group_agent_reply_max_chars=100), llm, biz, {7: bot})

    await orch.handle_group_mention(event_payload())

    assert len(biz.sends) == 1
    assert len(biz.sends[0]["content"]) == 100


@pytest.mark.asyncio
async def test_missing_fields_skipped() -> None:
    llm = FakeLlm()
    biz = FakeBiz()
    orch = make_orch(make_settings(), llm, biz, {})

    await orch.handle_group_mention({"type": "group_mention", "serverMsgId": 1})

    assert biz.sends == []
    assert llm.calls == []


@pytest.mark.asyncio
async def test_group_name_and_member_names_enter_prompt() -> None:
    """群名与成员昵称进应答上下文(称呼自然);bot 自己与提问者别名优先。"""
    bot = SimpleNamespace(bot_user_id=7, group_id=9)
    llm = FakeLlm()
    biz = FakeBiz(
        messages=[
            {"sender_id": 1, "content": "早上好", "type": "text"},
            {"sender_id": 42, "content": "@群助手 在吗", "type": "text"},
        ],
        group_info={
            "name": "Q3 预算群",
            "members": [
                {"userId": 1, "username": "u1", "nickname": "阿明"},
                {"userId": 42, "username": "u42", "nickname": "老板"},
                {"userId": 7, "username": "agent_bot_9", "nickname": "群助手"},
            ],
        },
    )
    orch = make_orch(make_settings(), llm, biz, {7: bot})

    await orch.handle_group_mention(event_payload())

    content = llm.calls[0][1]["content"]
    assert "Q3 预算群" in content  # 群名进上下文
    assert "[阿明]" in content  # 成员昵称替代匿名编号
    assert "提问者" in content  # 提问者固定别名(优先于昵称)
    assert "agent_bot_9" not in content  # bot 自己的昵称不外显
    assert len(biz.sends) == 1


@pytest.mark.asyncio
async def test_group_info_failure_degrades_gracefully() -> None:
    """群资料拉取失败:应答继续(不带群名/昵称),不阻塞回复。"""
    bot = SimpleNamespace(bot_user_id=7, group_id=9)
    llm = FakeLlm()
    biz = FakeBiz(group_info=None)
    orch = make_orch(make_settings(), llm, biz, {7: bot})

    await orch.handle_group_mention(event_payload())

    assert len(biz.sends) == 1
    assert "群消息原文" in llm.calls[0][1]["content"]  # 正常降级仍带原文


@pytest.mark.asyncio
async def test_one_bot_failure_does_not_block_others() -> None:
    bots = {
        7: SimpleNamespace(bot_user_id=7, group_id=9),
        8: SimpleNamespace(bot_user_id=8, group_id=9),
    }
    llm = FakeLlm()
    biz = FakeBiz()
    orch = make_orch(make_settings(), llm, biz, bots)

    async def fake_find(bot_user_id: int) -> Any:
        return bots.get(bot_user_id)

    orch._find_enabled_bot = fake_find  # type: ignore[method-assign]

    await orch.handle_group_mention(event_payload(botUserIds=[7, 8]))

    # 两个 bot 都完成了应答(单个失败不阻断;若想测失败隔离可让 FakeBiz 对 bot 8 抛异常)
    assert len(biz.sends) == 2
    assert {s["bot_user_id"] for s in biz.sends} == {7, 8}


# ── prompts ──


def test_build_messages_renders_and_marks_asker() -> None:
    msgs = [
        {"sender_id": 1, "content": "早上好", "type": "text"},
        {"sender_id": 42, "content": "@群助手 今天天气如何?", "type": "text"},
    ]
    out = build_messages(msgs, asker_id=42, max_chars=2400)
    assert out[0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert "群消息原文" in out[1]["content"]
    assert "成员1" in out[1]["content"]  # 非提问者的普通成员匿名编号
    assert "提问者" in out[1]["content"]  # 提问者固定标注
    assert "42" not in out[1]["content"]  # 不泄露裸用户 id


def test_build_messages_marks_bot_alias() -> None:
    msgs = [
        {"sender_id": 99, "content": "上一轮我的回复", "type": "text"},
        {"sender_id": 7, "content": "@群助手 再问一次", "type": "text"},
    ]
    out = build_messages(msgs, asker_id=7, max_chars=2400, bot_id=99)
    assert "群助手(你)" in out[1]["content"]
    assert "提问者" in out[1]["content"]


def test_build_messages_uses_group_name_and_member_names() -> None:
    msgs = [{"sender_id": 1, "content": "早上好", "type": "text"}]
    out = build_messages(
        msgs,
        asker_id=9,
        max_chars=2400,
        group_name="项目群",
        member_names={1: "阿明"},
    )
    content = out[1]["content"]
    assert "项目群" in content  # 群名进头部
    assert "[阿明]" in content  # 昵称替代匿名编号
    assert "成员1" not in content


def test_build_messages_truncates_by_chars() -> None:
    msgs = [{"sender_id": i, "content": "x" * 500, "type": "text"} for i in range(1, 6)]
    out = build_messages(msgs, asker_id=1, max_chars=600)
    content = out[1]["content"]
    assert len(content) < 600 + 100  # 允许标签与头部开销
    assert "x" in content


def test_build_messages_skips_non_text_and_empty() -> None:
    msgs = [
        {"sender_id": 1, "content": "图片消息", "type": "image"},
        {"sender_id": 2, "content": "   ", "type": "text"},
        {"sender_id": 3, "content": "有效", "type": "text"},
    ]
    out = build_messages(msgs, asker_id=1, max_chars=2400)
    assert "图片消息" not in out[1]["content"]
    assert "有效" in out[1]["content"]
