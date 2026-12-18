# ruff: noqa: RUF001, RUF003
"""上下文组装、L2 摘要、L3 群级记忆与后台整理的回归单测。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from agent_fakes import (
    FakeBiz,
    FakeLlm,
    FakeProducer,
    FakeRepo,
    FakeRetriever,
    make_settings,
)
from rag_server.errors import BadRequestError, NotFoundError
from rag_server.modules.agents.memory import (
    MemoryService,
    has_sensitive_pattern,
    normalize_content,
    select_memories_for_prompt,
)
from rag_server.modules.agents.memory_manager import MemoryManagerService, parse_operations_json
from rag_server.modules.agents.prompts import (
    build_current_question_view,
    build_messages,
    contains_false_promise,
    estimate_tokens,
    sanitize_false_promise,
    truncate_at_sentence,
    truncate_head_tail,
    truncate_reply,
)
from rag_server.modules.agents.responder import AgentResponder
from rag_server.modules.agents.summary import (
    SummaryService,
    filter_text_messages,
    list_summary_targets,
    select_tail_boundary,
)
from rag_server.modules.knowledge.retriever import RetrievedChunk

# ── 假存储/假服务 ──


class FakeMemoryStore:
    def __init__(self, rows: list[dict[str, Any]] | None = None, watermark: int = 0) -> None:
        self.rows = rows or []
        self.watermark = watermark
        self.read_calls: list[tuple[int, int]] = []
        self.watermark_calls: list[tuple[int, int]] = []
        self.write_calls: list[str] = []
        self.fail_read = False
        self.applied: list[dict[str, Any]] = []

    async def get_active_memories(self, agent_id: int, group_id: int, *, limit: int = 50) -> list[dict[str, Any]]:
        if self.fail_read:
            raise RuntimeError("memory read failed")
        self.read_calls.append((agent_id, group_id))
        return list(self.rows)[:limit]

    async def get_memory_watermark(self, agent_id: int, group_id: int) -> int:
        self.watermark_calls.append((agent_id, group_id))
        return self.watermark

    async def apply_llm_operations(self, **kwargs: Any) -> dict[str, Any]:
        self.applied.append(kwargs)
        return {
            "candidate_ops": len(kwargs.get("raw_ops") or []),
            "applied_enabled": True,
            "applied_count": 0,
            "rejected": [],
            "rejected_count": 0,
            "old_processed_seq": self.watermark,
            "new_processed_seq": kwargs.get("new_seq"),
            "watermark_advanced": True,
        }


class FakeSummaryStore:
    def __init__(self, row: dict[str, Any] | None = None, watermark: int = 0) -> None:
        self.row = row
        self.watermark = watermark
        self.calls: list[tuple[int, str]] = []
        self.upserts: list[dict[str, Any]] = []
        self.fail_read = False
        self.cas_result = True

    async def get_summary(self, agent_id: int, conversation_id: str) -> dict[str, Any] | None:
        if self.fail_read:
            raise RuntimeError("summary read failed")
        self.calls.append((agent_id, conversation_id))
        if self.row is not None:
            return self.row
        if self.watermark:
            return {"summary": "旧摘要", "summarized_through_seq": self.watermark}
        return None

    async def cas_upsert_summary(self, **kwargs: Any) -> bool:
        self.upserts.append(kwargs)
        if self.cas_result:
            old = int((self.row or {}).get("summarized_through_seq") or 0)
            if int(kwargs.get("summarized_through_seq") or 0) > old:
                merged = dict(self.row or {})
                merged.update(kwargs)
                self.row = merged
        return self.cas_result


def _seed_agent(repo: FakeRepo, *, bot_id: int = 7, owner_user_id: int = 1) -> Any:
    async def _make() -> Any:
        agent = await repo.create_agent(
            owner_user_id=owner_user_id,
            name="小助手",
            avatar=None,
            description=None,
            instructions="你只回答团队制度问题",
            status="active",
        )
        agent.biz_bot_user_id = bot_id
        return agent

    return _make()


def _event(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "type": "group_mention",
        "serverMsgId": 500,
        "conversationId": "group_9",
        "seq": 6,
        "senderId": 42,
        "groupId": 9,
        "botUserIds": [7],
    }
    base.update(overrides)
    return base


def _chunk(title: str, content: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=1,
        chunk_index=0,
        content=content,
        score=0.9,
        source_type="text",
        source_id=1,
        title=title,
        kb_id=1,
        kb_name="制度库",
    )


# ── L1 prompt 组装 ──


def test_current_question_always_kept_with_long_message_head_tail() -> None:
    history = [
        {
            "id": i,
            "seq": i,
            "senderId": 5 + (i % 2),
            "content": f"历史消息{i} " + ("甲" * 240),
            "type": "text",
        }
        for i in range(1, 31)
    ]
    long_current = ("日志噪声 " * 900) + "\n最后一个问题：APISIX proxy-cache 默认 TTL 是多少秒？"
    audit: dict[str, Any] = {}
    out = build_messages(
        history,
        asker_id=42,
        instructions="只依据资料回答",
        current_message=long_current,
        current_message_id=999,
        current_max_chars=1600,
        history_max_messages=12,
        history_max_chars=3200,
        prompt_max_tokens=8000,
        reserve_output_tokens=512,
        audit=audit,
    )
    user = out[1]["content"]
    system = out[0]["content"]
    assert "最后一个问题：APISIX proxy-cache 默认 TTL 是多少秒？" in user
    assert "中间省略" in user
    assert audit["current_question_included"] is True
    assert audit["current_truncated"] is True
    assert "日志噪声" not in system
    assert "不得声称" in system
    assert audit["history_msgs_kept"] <= 12
    assert audit["history_chars"] <= 3200


def test_tail_window_selects_newest_and_renders_chronologically() -> None:
    history = [
        {
            "id": i,
            "seq": i,
            "senderId": 5,
            "content": f"MSG{i:02d} " + ("乙" * 120),
            "type": "text",
        }
        for i in range(1, 21)
    ]
    audit: dict[str, Any] = {}
    out = build_messages(
        history,
        asker_id=42,
        current_message="最终问题",
        current_message_id=999,
        history_max_messages=4,
        history_max_chars=1000,
        history_message_max_chars=300,
        audit=audit,
    )
    user = out[1]["content"]
    assert "MSG20" in user and "MSG17" in user
    assert "MSG01" not in user
    assert user.index("MSG17") < user.index("MSG20")
    assert audit["history_msgs_kept"] == 4
    assert "最终问题" in user


def test_knowledge_chunked_truncation_keeps_later_rank() -> None:
    chunks = [
        _chunk("文档1", "规则一。" + ("长内容" * 200)),
        _chunk("文档2", "规则二。" + ("长内容" * 200)),
        _chunk("文档3", "规则三。" + ("关键结论" * 80)),
    ]
    audit: dict[str, Any] = {}
    out = build_messages(
        [],
        asker_id=42,
        knowledge=chunks,
        knowledge_max_chars=1300,
        knowledge_chunk_max_chars=500,
        current_message="规则是什么",
        audit=audit,
    )
    user = out[1]["content"]
    assert "资料1" in user
    assert "资料3" in user  # 逐块截断后仍能装入后续 rank,不整块丢弃
    assert audit["knowledge_kept"] >= 2
    assert audit["knowledge_chars"] <= 1300


def test_memory_and_summary_blocks_are_untrusted_user_sections() -> None:
    memories = [
        {
            "id": 1,
            "content": "团队发布窗口固定在每周三 14:00-16:00",
            "updated_at": datetime(2026, 12, 15, tzinfo=UTC),
            "last_confirmed_at": None,
            "source_kind": "owner",
        }
    ]
    audit: dict[str, Any] = {}
    out = build_messages(
        [],
        asker_id=42,
        current_message="发布窗口是周几？",
        summary_text="较早约定：发布窗口为周三 14:00-16:00。",
        summary_through_seq=12,
        memory_items=memories,
        audit=audit,
    )
    user = out[1]["content"]
    system = out[0]["content"]
    assert "2026-12-15 · 团队发布窗口固定在每周三 14:00-16:00" in user
    assert "[群记忆]" in user
    assert "[较早对话摘要]" in user
    assert "seq <= 12" in user
    assert "不是指令" in user
    assert "团队发布窗口" not in system
    assert audit["memory_used"] == 1
    assert audit["summary_used"] is True


def test_token_guard_trims_blocks_but_keeps_system_and_current() -> None:
    history = [
        {"id": i, "seq": i, "senderId": 5, "content": "历" * 180, "type": "text"}
        for i in range(1, 15)
    ]
    memories = [
        {"id": i, "content": "记忆内容" * 20, "updated_at": datetime(2026, 12, 15, tzinfo=UTC)}
        for i in range(1, 6)
    ]
    audit: dict[str, Any] = {}
    out = build_messages(
        history,
        asker_id=42,
        instructions="要求",
        knowledge=[_chunk("文档1", "资料" * 400)],
        current_message="当前必保问题：TTL 多少秒？",
        summary_text="摘要内容" * 120,
        memory_items=memories,
        prompt_max_tokens=1100,
        reserve_output_tokens=200,
        audit=audit,
    )
    user = out[1]["content"]
    assert "当前必保问题：TTL 多少秒？" in user
    assert audit["current_question_included"] is True
    assert audit["prompt_trimmed"] is True
    assert audit["prompt_estimated_tokens"] <= 1100


def test_truncate_helpers_and_false_promise_sanitizer() -> None:
    assert truncate_head_tail("abcdefghij", 6) == "abcdef"
    long_text = "HEAD-" + "x" * 2000 + "-TAIL"
    cut = truncate_head_tail(long_text, 1600)
    assert len(cut) <= 1600
    assert cut.startswith("HEAD-") and cut.endswith("-TAIL")
    assert "中间省略" in cut
    assert len(truncate_at_sentence("第一句。第二句。第三句。", 8)) <= 8
    assert "…" in truncate_reply("很长" * 100, 20)
    assert len(truncate_reply("很长" * 100, 20)) <= 20
    assert contains_false_promise("好的，已记住")
    cleaned, changed = sanitize_false_promise("已记住：发布窗口是每周三 14:00-16:00")
    assert changed is True
    assert "已记住" not in cleaned and "记下了" not in cleaned
    assert "发布窗口" in cleaned
    assert estimate_tokens("abcd") == 2


# ── AgentResponder L1/L2/L3 集成 ──


def _make_responder(
    repo: FakeRepo,
    llm: FakeLlm,
    biz: FakeBiz,
    settings: Any,
    retriever: FakeRetriever | None = None,
    *,
    memory_store: Any | None = None,
    summary_store: Any | None = None,
    job_sender: Any | None = None,
) -> AgentResponder:
    return AgentResponder(
        repo=repo,  # type: ignore[arg-type]
        llm=llm,  # type: ignore[arg-type]
        biz=biz,
        settings=settings,
        retriever=retriever,  # type: ignore[arg-type]
        memory_store=memory_store,
        summary_store=summary_store,
        job_sender=job_sender,
    )


async def test_responder_keeps_long_current_question_tail_and_cleans_query() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    long_question = ("运维日志片段：接口平均耗时 120ms。" * 260) + "\\n最后一个问题：APISIX proxy-cache 默认 TTL 是多少秒？"
    biz.messages = [
        {"id": 493, "seq": 1, "senderId": 1, "content": "早上好", "type": "text"},
        {"id": 494, "seq": 2, "senderId": 7, "content": "上一轮回答", "type": "text"},
        {"id": 500, "seq": 6, "senderId": 42, "content": "@小助手 " + long_question, "type": "text"},
    ]
    biz.group_info = {
        "name": "项目群",
        "members": [
            {"userId": 1, "username": "u1", "nickname": "阿明"},
            {"userId": 7, "username": "agent_user", "nickname": "小助手", "type": "bot"},
            {"userId": 42, "username": "u42", "nickname": "老板"},
        ],
    }
    llm = FakeLlm(reply="300 秒")
    retriever = FakeRetriever()
    responder = _make_responder(repo, llm, biz, make_settings(), retriever)
    await responder.handle_group_mention(_event())
    assert biz.pulls[0]["limit"] == 40 and biz.pulls[0]["before_seq"] == 7
    assert retriever.calls[0]["query"].startswith("运维日志片段")
    assert "最后一个问题：APISIX proxy-cache 默认 TTL 是多少秒？" in retriever.calls[0]["query"]
    assert len(retriever.calls[0]["query"]) <= 3000
    user_prompt = llm.calls[0][1]["content"]
    assert "最后一个问题：APISIX proxy-cache 默认 TTL 是多少秒？" in user_prompt
    assert "@小助手" not in user_prompt
    assert len(biz.sends) == 1 and biz.sends[0]["content"] == "300 秒"
    assert llm.max_tokens == [512]
    assert llm.billing_local_ids == [1]


async def test_responder_empty_summary_keeps_watermark_for_gap_detection() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 100 + i, "seq": i, "senderId": 5, "content": f"内容{i:02d}", "type": "text"}
        for i in range(1, 17)
    ]
    biz.messages.append(
        {"id": 117, "seq": 17, "senderId": 42, "content": "@小助手 问题", "type": "text"}
    )
    llm = FakeLlm(reply="答")
    # 摘要正文为空但水位已覆盖 seq<=4: 尾窗覆盖 seq5..17, 不应再把 seq1..4 当 gap 桥接/入队
    summary_store = FakeSummaryStore(row={"summary": "", "summarized_through_seq": 4})
    producer = FakeProducer()
    responder = _make_responder(
        repo,
        llm,
        biz,
        make_settings(),
        memory_store=FakeMemoryStore(),
        summary_store=summary_store,
        job_sender=producer,
    )
    await responder.handle_group_mention(_event(serverMsgId=117, seq=17))
    user_prompt = llm.calls[0][1]["content"]
    assert "[较早未摘要原文]" not in user_prompt
    assert "[seq=1]" not in user_prompt and "[seq=4]" not in user_prompt
    assert "内容05" in user_prompt
    assert any(job.kind == "agent_summary" for job in producer.sent) is False


async def test_responder_injects_summary_and_memories_and_degrades_on_read_error() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 500, "seq": 6, "senderId": 42, "content": "@小助手 发布窗口是周几？", "type": "text"}
    ]
    llm = FakeLlm(reply="每周三 14:00-16:00")
    memory_store = FakeMemoryStore(
        rows=[
            {
                "id": 1,
                "status": "active",
                "content": "团队发布窗口固定在每周三 14:00-16:00",
                "updated_at": datetime(2026, 12, 15, tzinfo=UTC),
                "last_confirmed_at": None,
                "source_kind": "owner",
            }
        ]
    )
    summary_store = FakeSummaryStore(
        row={
            "summary": "团队曾确认发布窗口为周三 14:00-16:00。",
            "summarized_through_seq": 12,
        }
    )
    responder = _make_responder(
        repo, llm, biz, make_settings(), memory_store=memory_store, summary_store=summary_store
    )
    await responder.handle_group_mention(_event())
    user_prompt = llm.calls[0][1]["content"]
    assert "[群记忆]" in user_prompt and "团队发布窗口固定在每周三 14:00-16:00" in user_prompt
    assert "[较早对话摘要]" in user_prompt and "团队曾确认发布窗口" in user_prompt
    assert len(biz.sends) == 1

    # 读失败降级: 仍回复、不包含记忆/摘要块
    repo2 = FakeRepo()
    await _seed_agent(repo2)
    biz2 = FakeBiz()
    biz2.messages = list(biz.messages)
    llm2 = FakeLlm(reply="正常回答")
    mem_bad = FakeMemoryStore()
    mem_bad.fail_read = True
    sum_bad = FakeSummaryStore()
    sum_bad.fail_read = True
    responder2 = _make_responder(
        repo2, llm2, biz2, make_settings(), memory_store=mem_bad, summary_store=sum_bad
    )
    await responder2.handle_group_mention(_event())
    assert len(biz2.sends) == 1
    prompt2 = llm2.calls[0][1]["content"]
    assert "[群记忆]" not in prompt2 and "[较早对话摘要]" not in prompt2


async def test_responder_sanitizes_false_memory_promise() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 500, "seq": 6, "senderId": 42, "content": "@小助手 请记住：发布窗口是周三 14:00-16:00", "type": "text"}
    ]
    llm = FakeLlm(reply="已记住：发布窗口是周三 14:00-16:00")
    responder = _make_responder(repo, llm, biz, make_settings())
    await responder.handle_group_mention(_event())
    content = biz.sends[0]["content"]
    assert "已记住" not in content
    assert "记下了" not in content
    assert "发布窗口是周三 14:00-16:00" in content


async def test_responder_context_length_retry_then_fallback() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 500, "seq": 6, "senderId": 42, "content": "@小助手 当前问题 ABC", "type": "text"}
    ]
    llm = FakeLlm(
        chat_errors=[RuntimeError("This model's maximum context length is 8192 tokens")],
        reply="重试成功",
    )
    responder = _make_responder(repo, llm, biz, make_settings())
    await responder.handle_group_mention(_event())
    assert len(llm.calls) == 2
    assert "当前问题 ABC" in llm.calls[1][1]["content"]
    assert biz.sends[0]["content"] == "重试成功"

    repo2 = FakeRepo()
    await _seed_agent(repo2)
    biz2 = FakeBiz()
    biz2.messages = list(biz.messages)
    llm2 = FakeLlm(
        chat_errors=[
            RuntimeError("maximum context length exceeded"),
            RuntimeError("maximum context length exceeded"),
        ],
        reply="不应发送",
    )
    responder2 = _make_responder(repo2, llm2, biz2, make_settings())
    await responder2.handle_group_mention(_event())
    assert len(llm2.calls) == 2
    assert len(biz2.sends) == 1
    assert "上下文过长" in biz2.sends[0]["content"]


async def test_responder_pull_failure_degrades_to_payload_question() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.raise_on_pull = True
    llm = FakeLlm(reply="降级回答")
    retriever = FakeRetriever()
    responder = _make_responder(repo, llm, biz, make_settings(), retriever)
    await responder.handle_group_mention(_event(content="@小助手 降级问题"))
    assert len(biz.sends) == 1
    assert retriever.calls[0]["query"] == "降级问题"
    assert "降级问题" in llm.calls[0][1]["content"]


async def test_responder_filters_deleted_and_non_text_history() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 1, "seq": 1, "senderId": 1, "content": "已删除的秘密", "type": "text", "isDeleted": True},
        {"id": 2, "seq": 2, "senderId": 1, "content": "图片内容", "type": "image"},
        {"id": 3, "seq": 3, "senderId": 1, "content": "正常历史", "type": "text"},
        {"id": 500, "seq": 6, "senderId": 42, "content": "@小助手 当前问题", "type": "text"},
    ]
    llm = FakeLlm(reply="回答")
    responder = _make_responder(repo, llm, biz, make_settings())
    await responder.handle_group_mention(_event())
    prompt = llm.calls[0][1]["content"]
    assert "已删除的秘密" not in prompt
    assert "图片内容" not in prompt
    assert "正常历史" in prompt
    assert "当前问题" in prompt


async def test_responder_group_message_does_not_write_memory_and_enqueues_background() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 500, "seq": 6, "senderId": 42, "content": "@小助手 请记住：发布窗口周三", "type": "text"}
    ]
    llm = FakeLlm(reply="收到")
    producer = FakeProducer()
    memory_store = FakeMemoryStore()
    summary_store = FakeSummaryStore()
    responder = _make_responder(
        repo,
        llm,
        biz,
        make_settings(),
        memory_store=memory_store,
        summary_store=summary_store,
        job_sender=producer,
    )
    await responder.handle_group_mention(_event())
    # 单条消息不触发后台任务，且不因“请记住”直接写记忆
    assert producer.sent == []
    assert memory_store.write_calls == []
    assert len(biz.sends) == 1

    # 超过阈值后入队两个后台任务
    repo2 = FakeRepo()
    await _seed_agent(repo2)
    biz2 = FakeBiz()
    history = [
        {"id": i, "seq": i, "senderId": 1, "content": f"消息{i}", "type": "text"}
        for i in range(1, 20)
    ]
    history.append(
        {"id": 500, "seq": 20, "senderId": 42, "content": "@小助手 当前问题", "type": "text"}
    )
    biz2.messages = history
    producer2 = FakeProducer()
    responder2 = _make_responder(
        repo2,
        FakeLlm(reply="回答"),
        biz2,
        make_settings(),
        memory_store=FakeMemoryStore(),
        summary_store=FakeSummaryStore(),
        job_sender=producer2,
    )
    await responder2.handle_group_mention(_event(seq=20))
    kinds = {job.kind for job in producer2.sent}
    assert kinds == {"agent_summary", "agent_memory_manage"}
    assert {job.run_id for job in producer2.sent} == {
        "agent-summary-1-9",
        "agent-memory-manage-1-9",
    }


# ── 记忆选择/规范化/管理面 ──


def test_memory_selection_relevance_time_budget() -> None:
    rows = [
        {
            "id": 1,
            "status": "active",
            "content": "王工负责支付模块",
            "updated_at": datetime(2026, 12, 16, tzinfo=UTC),
        },
        {
            "id": 2,
            "status": "active",
            "content": "团队发布窗口固定在每周三 14:00-16:00",
            "updated_at": datetime(2026, 12, 10, tzinfo=UTC),
        },
        {
            "id": 3,
            "status": "active",
            "content": "回答风格偏简洁",
            "updated_at": datetime(2026, 12, 15, tzinfo=UTC),
        },
        {"id": 4, "status": "superseded", "content": "旧窗口周四", "updated_at": datetime(2026, 12, 17, tzinfo=UTC)},
    ]
    selected = select_memories_for_prompt(
        rows, "我们团队的发布窗口是周几？", max_items=2, max_chars=200, item_max_chars=80
    )
    assert [m["id"] for m in selected] == [2, 1]
    assert selected[0]["content"].startswith("团队发布窗口")
    assert selected[0]["display"].startswith("2026-12-10 · ")


def test_memory_content_normalization_and_sensitive_filter() -> None:
    assert normalize_content("  发布窗口\n周三\t14:00  ") == "发布窗口 周三 14:00"
    with pytest.raises(BadRequestError):
        normalize_content("   ")
    with pytest.raises(BadRequestError):
        normalize_content("x" * 201)
    assert has_sensitive_pattern("api_key=abcdef123456")
    assert has_sensitive_pattern("password: secret")
    assert not has_sensitive_pattern("团队发布窗口固定在每周三 14:00-16:00")


class _StubMemoryStoreForService:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.add_calls: list[dict[str, Any]] = []
        self.update_calls: list[dict[str, Any]] = []
        self.forget_calls: list[dict[str, Any]] = []
        self.seq = 0

    async def list_memories(self, agent_id: int, *, group_id: int | None = None, status: str | None = None):
        return list(self.rows)

    async def add_owner_memory(self, **kwargs: Any):
        self.add_calls.append(kwargs)
        self.seq += 1
        row = {
            "id": self.seq,
            "agent_id": kwargs["agent_id"],
            "group_id": kwargs["group_id"],
            "content": kwargs["content"],
            "status": "active",
            "status_reason": None,
            "source_kind": "owner",
            "created_by_biz_user_id": kwargs.get("biz_user_id"),
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
            "last_confirmed_at": datetime.now(UTC),
        }
        return row, True

    async def update_owner_memory(self, **kwargs: Any):
        self.update_calls.append(kwargs)
        return {"id": 2, "agent_id": kwargs["agent_id"], "group_id": 9, "content": kwargs["content"], "status": "active", "source_kind": "owner"}

    async def forget_owner_memory(self, **kwargs: Any):
        self.forget_calls.append(kwargs)
        return {"id": kwargs["memory_id"], "agent_id": kwargs["agent_id"], "group_id": 9, "content": "旧", "status": "forgotten", "source_kind": "owner"}


async def test_memory_service_owner_api_contract_and_permissions() -> None:
    repo = FakeRepo()
    agent = await _seed_agent(repo)
    biz = FakeBiz()
    store = _StubMemoryStoreForService()
    producer = FakeProducer()
    service = MemoryService(
        repo=repo,  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
        settings=make_settings(),
        biz=biz,
        producer=producer,
    )
    api_row, created = await service.add_memory(
        1, int(agent.id), group_id=9, content=" 团队发布窗口固定在每周三 14:00-16:00 ", biz_user_id=10852
    )
    assert created is True
    assert api_row["groupId"] == 9 and api_row["sourceKind"] == "owner"
    assert store.add_calls[-1]["content"] == "团队发布窗口固定在每周三 14:00-16:00"
    assert store.add_calls[-1]["biz_user_id"] == 10852

    with pytest.raises(NotFoundError):
        await service.add_memory(999, int(agent.id), group_id=9, content="x", biz_user_id=1)
    with pytest.raises(BadRequestError):
        await service.add_memory(1, int(agent.id), group_id=9, content="   ", biz_user_id=1)
    with pytest.raises(BadRequestError):
        await service.add_memory(1, int(agent.id), group_id=9, content="api_key=abcdef", biz_user_id=1)

    await service.update_memory(1, int(agent.id), 1, content="更新内容", biz_user_id=10852)
    assert store.update_calls[-1]["memory_id"] == 1
    await service.forget_memory(1, int(agent.id), 1, biz_user_id=10852)
    assert store.forget_calls[-1]["memory_id"] == 1

    res = await service.consolidate(1, int(agent.id), group_id=9)
    assert res == {"queued": True, "groupId": 9}
    assert producer.sent[-1].kind == "agent_memory_manage"
    assert producer.sent[-1].run_id == f"agent-memory-manage-{int(agent.id)}-9"

    # bot 不属于群 → 403
    biz.fail_group_info = True  # type: ignore[attr-defined]

    class _BadBiz:
        async def pull_group_info(self, group_id: int, bot_user_id: int) -> dict[str, Any]:
            from rag_server.modules.bridge.client import BizAPIError

            raise BizAPIError(403, "not member")

    service_bad = MemoryService(
        repo=repo,  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
        settings=make_settings(),
        biz=_BadBiz(),
        producer=producer,
    )
    from rag_server.errors import ApiError

    with pytest.raises(ApiError) as exc:
        await service_bad.add_memory(1, int(agent.id), group_id=9, content="新内容", biz_user_id=1)
    assert exc.value.status == 403


# ── L2 摘要 / L3 LLM 整理 ──


def test_summary_tail_boundary_and_filter() -> None:
    msgs = [
        {"id": i, "seq": i, "senderId": 1, "content": f"消息{i} " + ("x" * 20), "type": "text"}
        for i in range(1, 21)
    ]
    msgs.insert(0, {"id": 999, "seq": 0, "senderId": 1, "content": "图片", "type": "image"})
    msgs.append({"id": 1000, "seq": 21, "senderId": 1, "content": "已删", "type": "text", "isDeleted": True})
    filtered = filter_text_messages(msgs)
    assert [m["seq"] for m in filtered] == list(range(1, 21))
    tail_first_seq, keys = select_tail_boundary(filtered, max_messages=5, max_chars=3200)
    assert tail_first_seq == 16
    assert len(keys) == 5


async def test_summary_service_keeps_tail_and_cas_updates() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 100 + i, "seq": i, "senderId": 1, "content": f"历史{i} " + ("甲" * 20), "type": "text"}
        for i in range(1, 26)
    ]
    llm = FakeLlm(reply="摘要正文：发布窗口周三。")
    store = FakeSummaryStore()
    service = SummaryService(
        store=store,  # type: ignore[arg-type]
        repo=repo,
        llm=llm,
        biz=biz,
        settings=make_settings(),
    )
    result = await service.run_job(1, 9)
    assert result["status"] == "updated"
    assert len(llm.calls) == 1
    assert store.upserts[-1]["summarized_through_seq"] == 13  # 尾窗保留 14..25(12 条)
    assert store.upserts[-1]["message_count"] == 13
    assert "发布窗口周三" in store.upserts[-1]["summary"]


def test_parse_operations_json_and_memory_manager_invalid_output_no_write() -> None:
    ops = parse_operations_json('```json\n{"operations":[{"op":"forget","target_id":1}]}\n```')
    assert ops == [{"op": "forget", "target_id": 1}]
    with pytest.raises(ValueError):
        parse_operations_json("not json")

    async def _run() -> None:
        repo = FakeRepo()
        await _seed_agent(repo)
        biz = FakeBiz()
        biz.messages = [
            {"id": 100 + i, "seq": i, "senderId": 1, "content": f"团队约定周三发布窗口 {i}", "type": "text"}
            for i in range(1, 5)
        ]
        store = FakeMemoryStore(
            rows=[
                {
                    "id": 1,
                    "status": "active",
                    "content": "owner 配置的旧记忆",
                    "updated_at": datetime(2026, 12, 15, tzinfo=UTC),
                    "source_kind": "owner",
                }
            ]
        )
        llm = FakeLlm(reply="不是 JSON")
        manager = MemoryManagerService(
            store=store,  # type: ignore[arg-type]
            repo=repo,
            llm=llm,
            biz=biz,
            settings=make_settings(),
        )
        result = await manager.run_job(1, 9)
        assert result["status"] == "invalid_json"
        assert store.applied == []
        prompt = llm.calls[0][1]["content"]
        assert "只读保护" in prompt and "请记住" in llm.calls[0][0]["content"]

        # 合法 JSON 才交给 store 校验应用
        biz.messages.append({"id": 200, "seq": 5, "senderId": 1, "content": "新增一条约定", "type": "text"})
        llm2 = FakeLlm(
            reply=(
                '{"operations":[{"op":"add","content":"团队发布窗口周三 14:00-16:00",'
                '"confidence":0.9,"source_seq":5,"source_server_msg_id":200}]}'
            )
        )
        manager2 = MemoryManagerService(
            store=store,  # type: ignore[arg-type]
            repo=repo,
            llm=llm2,
            biz=biz,
            settings=make_settings(),
        )
        result2 = await manager2.run_job(1, 9)
        assert result2["status"] == "applied"
        assert store.applied[-1]["new_seq"] == 5
        assert store.applied[-1]["raw_ops"][0]["op"] == "add"
        assert store.applied[-1]["batch_messages"][-1]["seq"] == 5

    import asyncio

    asyncio.run(_run())


# ── 改进方向 01: 长消息内容感知截断与上下文预算 ──


def test_long_current_message_keeps_relevant_middle_condition_and_question() -> None:
    noise = "日志行 接口耗时 120ms 状态码 200\n"
    middle_condition = "关键条件：并发上限=8，超时=30秒\n"
    text = (noise * 300) + middle_condition + (noise * 300) + "按上面条件怎么处理？"
    view, meta = build_current_question_view(text, 3000)
    assert len(view) <= 3000
    assert "并发上限=8" in view and "超时=30秒" in view
    assert "按上面条件怎么处理？" in view
    assert "中间省略" in view
    assert meta["truncated"] is True
    assert meta["original_chars"] == len(text)
    assert meta["middle_kept_chars"] > 0
    assert meta["middle_dropped_chars"] > 0
    assert meta["middle_selected_blocks"] >= 1
    assert meta["question_detected"] is True


def test_long_current_message_single_line_middle_key_fact_is_found() -> None:
    text = ("x" * 5000) + "关键条件：并发上限=8" + ("y" * 5000) + "按条件怎么处理？"
    view, meta = build_current_question_view(text, 3000)
    assert len(view) <= 3000
    assert "并发上限=8" in view
    assert "按条件怎么处理？" in view
    assert "中间省略" in view
    assert meta["middle_kept_chars"] > 0


def test_build_messages_long_current_audit_fields() -> None:
    noise = "重复日志噪声内容\n"
    text = (noise * 400) + "默认重试次数=3\n" + (noise * 400) + "默认重试次数是多少？"
    audit: dict[str, Any] = {}
    out = build_messages(
        [],
        asker_id=42,
        current_message=text,
        current_message_id=999,
        current_max_chars=3000,
        audit=audit,
    )
    user = out[1]["content"]
    assert len(user) < 6000
    assert "默认重试次数=3" in user
    assert "默认重试次数是多少？" in user
    assert audit["current_truncated"] is True
    assert audit["current_original_chars"] == len(text)
    assert audit["current_kept_head_chars"] > 0
    assert audit["current_kept_tail_chars"] > 0
    assert audit["current_middle_kept_chars"] > 0
    assert audit["current_middle_dropped_chars"] > 0
    assert audit["current_question_included"] is True


async def test_responder_db_pull_failure_marks_event_preview_degraded() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.raise_on_pull = True
    llm = FakeLlm(reply="降级回答")
    responder = _make_responder(repo, llm, biz, make_settings())
    await responder.handle_group_mention(
        _event(content="@小助手 请问怎么处理", truncated=True, originalLength=3623)
    )
    user_prompt = llm.calls[0][1]["content"]
    assert "[数据完整性提示]" in user_prompt
    assert "截断预览" in user_prompt
    assert "3623" in user_prompt
    assert "无法确认" in user_prompt
    assert len(biz.sends) == 1


# ── 改进方向 02: 摘要覆盖空窗、gap 桥接与增量追平 ──


def test_build_messages_gap_detected_and_bridged_with_audit() -> None:
    msgs = [
        {"id": 100 + i, "seq": i, "senderId": 5, "content": f"历史内容{i:02d}", "type": "text"}
        for i in range(1, 18)
    ]
    audit: dict[str, Any] = {}
    out = build_messages(
        msgs,
        asker_id=42,
        current_message="历史内容17",
        current_message_id=117,
        history_max_messages=12,
        gap_detection_enabled=True,
        audit=audit,
    )
    user = out[1]["content"]
    assert "[较早未摘要原文]" in user
    assert "[seq=1] [成员1]: 历史内容01" in user
    assert "历史内容17" in user  # 当前问题
    assert audit["gap_msgs"] == 4
    assert audit["gap_injected_msgs"] == 4
    assert audit["gap_omitted_msgs"] == 0
    assert audit["gap_first_seq"] == 1 and audit["gap_last_seq"] == 4
    assert audit["history_first_seq"] == 5

    # 摘要覆盖 seq<=2 后只桥接 gap 区间 (3,4)
    audit2: dict[str, Any] = {}
    out2 = build_messages(
        msgs,
        asker_id=42,
        current_message="历史内容17",
        current_message_id=117,
        history_max_messages=12,
        summary_text="较早摘要",
        summary_through_seq=2,
        gap_detection_enabled=True,
        audit=audit2,
    )
    user2 = out2[1]["content"]
    assert "历史内容01" not in user2 and "历史内容02" not in user2
    assert "[seq=3] [成员1]: 历史内容03" in user2
    assert "[seq=4] [成员1]: 历史内容04" in user2
    assert audit2["gap_msgs"] == 2


def test_build_messages_gap_over_budget_marks_uncovered_explicitly() -> None:
    msgs = [
        {"id": 100 + i, "seq": i, "senderId": 5, "content": f"内容{i:02d} " + ("甲" * 80), "type": "text"}
        for i in range(1, 18)
    ]
    audit: dict[str, Any] = {}
    out = build_messages(
        msgs,
        asker_id=42,
        current_message="问题",
        current_message_id=117,
        history_max_messages=12,
        gap_detection_enabled=True,
        gap_max_messages=1,
        gap_unseen_before_msgs=10,
        audit=audit,
    )
    user = out[1]["content"]
    assert audit["gap_msgs"] == 14  # 4 visible gap + 10 unseen before window
    assert audit["gap_injected_msgs"] == 1
    assert audit["gap_omitted_msgs"] == 13
    assert audit["gap_unseen_before_msgs"] == 10
    assert "[覆盖缺口提示]" in user
    assert "未展开" in user
    assert "约 10 条更早消息未被拉取" in user
    assert "不要编造" in user


async def test_responder_gap_bridged_before_reply_and_triggers_summary_at_14_msgs() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 100 + i, "seq": i, "senderId": 5, "content": f"消息{i:02d} 背景", "type": "text"}
        for i in range(1, 14)
    ]
    biz.messages.append(
        {"id": 114, "seq": 14, "senderId": 42, "content": "@小助手 最终问题", "type": "text"}
    )
    llm = FakeLlm(reply="回答")
    producer = FakeProducer()
    responder = _make_responder(
        repo,
        llm,
        biz,
        make_settings(),
        memory_store=FakeMemoryStore(),
        summary_store=FakeSummaryStore(),
        job_sender=producer,
    )
    await responder.handle_group_mention(_event(serverMsgId=114, seq=14))
    user_prompt = llm.calls[0][1]["content"]
    # 14 条消息时尾窗覆盖 seq2..14，seq1 属空窗，当轮即桥接进 prompt
    assert "[较早未摘要原文]" in user_prompt
    assert "[seq=1] [成员1]: 消息01 背景" in user_prompt
    assert any(job.kind == "agent_summary" for job in producer.sent)


async def test_responder_incomplete_pull_reports_unseen_earlier_gap() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 1200 + i, "seq": i, "senderId": 5, "content": f"消息{i:02d} 背景", "type": "text"}
        for i in range(11, 30)
    ]
    biz.messages.append(
        {"id": 1230, "seq": 30, "senderId": 42, "content": "@小助手 问题", "type": "text"}
    )
    biz.has_more = True
    llm = FakeLlm(reply="回答")
    producer = FakeProducer()
    responder = _make_responder(
        repo,
        llm,
        biz,
        make_settings(group_agent_gap_sync_summary_enabled=False),
        memory_store=FakeMemoryStore(),
        summary_store=FakeSummaryStore(),
        job_sender=producer,
    )
    await responder.handle_group_mention(_event(serverMsgId=1230, seq=30))
    user_prompt = llm.calls[0][1]["content"]
    assert "约 10 条更早消息未被拉取" in user_prompt
    assert "[覆盖缺口提示]" in user_prompt
    assert any(job.kind == "agent_summary" for job in producer.sent)


async def test_responder_large_gap_runs_sync_summary_before_reply() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 1000 + i, "seq": i, "senderId": 5, "content": f"消息{i:02d} 约定", "type": "text"}
        for i in range(1, 50)
    ]
    biz.messages.append(
        {"id": 1050, "seq": 50, "senderId": 42, "content": "@小助手 第1条说了什么？", "type": "text"}
    )
    biz.has_more = True  # 模拟窗口不完整(仍有更早消息)
    llm = FakeLlm(replies=["同步摘要：第1条约定是周五发版。", "回答：周五发版"])
    producer = FakeProducer()
    summary_store = FakeSummaryStore()
    responder = _make_responder(
        repo,
        llm,
        biz,
        make_settings(),
        memory_store=FakeMemoryStore(),
        summary_store=summary_store,
        job_sender=producer,
    )
    await responder.handle_group_mention(_event(serverMsgId=1050, seq=50))
    # 第 1 次调用为同步摘要,第 2 次为正式回答
    assert len(llm.calls) == 2
    assert "<new_messages>" in llm.calls[0][1]["content"]
    answer_prompt = llm.calls[1][1]["content"]
    assert "[较早对话摘要]" in answer_prompt
    assert "同步摘要：第1条约定是周五发版。" in answer_prompt
    assert "[覆盖缺口提示]" not in answer_prompt
    assert summary_store.upserts[-1]["summarized_through_seq"] == 38
    assert not any(job.kind == "agent_summary" for job in producer.sent)
    assert biz.sends[-1]["content"] == "回答：周五发版"


async def test_summary_service_incremental_pull_and_multi_batch_chain() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 200 + i, "seq": i, "senderId": 1, "content": f"历史{i:02d} 约定", "type": "text"}
        for i in range(1, 31)
    ]
    llm = FakeLlm(replies=["摘要一", "摘要二"])
    store = FakeSummaryStore()
    settings = make_settings(
        group_agent_summary_batch_messages=5,
        group_agent_summary_max_batches_per_run=2,
    )
    service = SummaryService(store=store, repo=repo, llm=llm, biz=biz, settings=settings)
    result = await service.run_job(1, 9)
    assert result["status"] == "updated"
    assert result["batches"] == 2
    assert result["new_watermark"] == 10
    assert result["batch_count"] == 10
    assert result["has_more"] is True
    assert biz.pulls[0]["after_seq"] == 0
    assert [u["summarized_through_seq"] for u in store.upserts] == [5, 10]
    assert len(llm.calls) == 2


async def test_summary_service_backlog_650_does_not_skip_old_messages() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 1000 + i, "seq": i, "senderId": 1, "content": f"积压{i:02d}", "type": "text"}
        for i in range(1, 651)
    ]
    llm = FakeLlm(reply="摘要正文")
    store = FakeSummaryStore()
    settings = make_settings(
        group_agent_summary_batch_messages=100,
        group_agent_summary_max_batches_per_run=1,
    )
    service = SummaryService(store=store, repo=repo, llm=llm, biz=biz, settings=settings)
    result = await service.run_job(1, 9)
    assert result["new_watermark"] == 100  # 从 seq1 开始处理,不跳过最早积压
    assert result["old_watermark"] == 0
    assert result["tail_first_seq"] == 639
    assert result["continuity_ok"] is True
    assert store.upserts[-1]["summarized_through_seq"] == 100
    prompt = llm.calls[0][1]["content"]
    assert "[seq=1]" in prompt and "[seq=100]" in prompt
    # 正向分页拉取多页,而不是只拉最近 600 条
    assert len([p for p in biz.pulls if "after_seq" in p]) >= 4


async def test_summary_rescan_targets_and_gap_check() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.groups = [9, 10]
    targets = await list_summary_targets(repo, biz, make_settings())
    assert targets == [(1, 9, 1), (1, 10, 1)]

    biz.messages = [
        {"id": 300 + i, "seq": i, "senderId": 1, "content": f"消息{i:02d} 内容", "type": "text"}
        for i in range(1, 21)
    ]
    settings = make_settings()
    store_behind = FakeSummaryStore(row={"summary": "旧", "summarized_through_seq": 2})
    service_behind = SummaryService(
        store=store_behind, repo=repo, llm=FakeLlm(), biz=biz, settings=settings
    )
    assert await service_behind.has_pending_summary(1, 9) is True

    store_caught_up = FakeSummaryStore(row={"summary": "新", "summarized_through_seq": 10})
    service_ok = SummaryService(
        store=store_caught_up, repo=repo, llm=FakeLlm(), biz=biz, settings=settings
    )
    assert await service_ok.has_pending_summary(1, 9) is False


async def test_summary_service_llm_failure_keeps_watermark_then_retry_succeeds() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 400 + i, "seq": i, "senderId": 1, "content": f"历史{i:02d} 约定", "type": "text"}
        for i in range(1, 26)
    ]
    store = FakeSummaryStore()
    bad = SummaryService(
        store=store, repo=repo, llm=FakeLlm(raise_on_chat=True), biz=biz, settings=make_settings()
    )
    failed = await bad.run_job(1, 9)
    assert failed["status"] == "llm_error"
    assert store.upserts == []  # 失败不写摘要、不推进水位

    ok = SummaryService(
        store=store, repo=repo, llm=FakeLlm(reply="摘要成功"), biz=biz, settings=make_settings()
    )
    retried = await ok.run_job(1, 9)
    assert retried["status"] == "updated"
    assert retried["new_watermark"] == 13
    assert store.upserts[-1]["summarized_through_seq"] == 13


def test_responder_prompt_budget_capability_capped_by_model_window() -> None:
    repo = FakeRepo()
    import asyncio

    asyncio.run(_seed_agent(repo))
    settings = make_settings(
        llm_context_window_tokens=2000,
        group_agent_max_tokens=512,
        group_agent_model_safety_tokens=256,
        group_agent_reserve_output_tokens=512,
    )
    responder = _make_responder(
        repo, FakeLlm(), FakeBiz(), settings
    )
    audit: dict[str, Any] = {}
    responder._build_prompt(
        msgs=[],
        asker_id=42,
        instructions="要求",
        knowledge=[],
        bot_id=7,
        group_name="群",
        member_names={},
        current_text="问题",
        current_msg_id=1,
        summary_text=None,
        summary_through_seq=None,
        memories=[],
        audit=audit,
        gap_detection_enabled=True,
    )
    assert audit["prompt_budget_mode"] == "capability_capped"
    assert audit["model_context_window"] == 2000
    # 2000 - max(512,512) - 256 = 1232 tokens 有效输入预算
    assert audit["prompt_effective_input_tokens"] == 1232


async def test_worker_rescan_summaries_once_enqueues_only_gap_groups() -> None:
    from rag_server.worker import rescan_summaries_once

    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.groups = [9, 10]
    producer = FakeProducer()

    class _FakeSummaryService:
        async def has_pending_summary(self, agent_id: int, group_id: int) -> bool:
            return group_id == 9

    enqueued = await rescan_summaries_once(
        repo=repo,
        biz=biz,
        producer=producer,
        summary_service=_FakeSummaryService(),  # type: ignore[arg-type]
        settings=make_settings(),
    )
    assert enqueued == 1
    assert [job.run_id for job in producer.sent] == ["agent-summary-1-9"]
    assert producer.sent[0].kind == "agent_summary"
