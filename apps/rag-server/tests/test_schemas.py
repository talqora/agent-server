"""Agent 面板 Pydantic 模型单测:字段约束与 camelCase 序列化。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from rag_server.modules.agents.schemas import (
    AgentCreateReq,
    AgentOut,
    AgentUpdateReq,
)
from rag_server.modules.knowledge.schemas import (
    AgentKbGrantsPutReq,
    KnowledgeChatReq,
    KnowledgeItemCreateReq,
    KnowledgeItemOut,
    KnowledgeItemUpdateReq,
)


def test_agent_create_validation_limits() -> None:
    assert AgentCreateReq(name="小助手", instructions="x" * 4000).name == "小助手"
    with pytest.raises(ValidationError):
        AgentCreateReq(name="x" * 33)
    with pytest.raises(ValidationError):
        AgentCreateReq(name="   ")
    with pytest.raises(ValidationError):
        AgentCreateReq(name="a", instructions="x" * 4001)
    with pytest.raises(ValidationError):
        AgentCreateReq(name="a", description="x" * 501)
    # 未知字段忽略
    req = AgentCreateReq.model_validate({"name": "a", "isAdmin": True})
    assert not hasattr(req, "isAdmin")


def test_agent_update_exclude_unset() -> None:
    req = AgentUpdateReq.model_validate({"instructions": "新要求"})
    assert req.model_dump(exclude_unset=True) == {"instructions": "新要求"}
    with pytest.raises(ValidationError):
        AgentUpdateReq.model_validate({"name": " "})


def test_knowledge_item_validation() -> None:
    assert KnowledgeItemCreateReq(content="x" * 8000).content == "x" * 8000
    with pytest.raises(ValidationError):
        KnowledgeItemCreateReq(content="x" * 8001)
    with pytest.raises(ValidationError):
        KnowledgeItemCreateReq(content="  \n ")
    with pytest.raises(ValidationError):
        KnowledgeItemCreateReq(title="x" * 121, content="a")
    # title strip 后再校验长度:尾部空白不占长度
    stripped = KnowledgeItemCreateReq(title="x" * 120 + "   ", content="a")
    assert stripped.title == "x" * 120
    update = KnowledgeItemUpdateReq.model_validate({"title": " 新标题 "})
    assert update.model_dump(exclude_unset=True) == {"title": "新标题"}
    with pytest.raises(ValidationError):
        KnowledgeItemUpdateReq.model_validate({"title": "x" * 121})


def test_response_models_camel_case() -> None:
    ts = datetime(2026, 12, 15, tzinfo=UTC)
    agent = AgentOut(
        id=1,
        name="A",
        instructions="",
        biz_user_id=5001,
        status="active",
        knowledge_base_count=3,
        created_at=ts,
        updated_at=ts,
    ).model_dump(mode="json", by_alias=True)
    assert agent["bizUserId"] == 5001
    assert agent["knowledgeBaseCount"] == 3
    assert "createdAt" in agent and "created_at" not in agent

    item = KnowledgeItemOut(
        id=2,
        kb_id=9,
        title="t",
        content="c",
        status="failed",
        error_msg="boom",
        created_at=ts,
        updated_at=ts,
    ).model_dump(mode="json", by_alias=True)
    assert item["kbId"] == 9
    assert item["errorMsg"] == "boom"
    assert "error_msg" not in item


def test_knowledge_chat_and_grant_schema_validation() -> None:
    req = KnowledgeChatReq.model_validate(
        {
            "mode": "kb",
            "kbId": 1,
            "messages": [{"role": "user", "content": "问个问题"}],
        }
    )
    assert req.kb_id == 1
    with pytest.raises(ValidationError):
        KnowledgeChatReq.model_validate(
            {"mode": "kb", "messages": [{"role": "user", "content": "x"}]}
        )
    with pytest.raises(ValidationError):
        KnowledgeChatReq.model_validate(
            {"mode": "agent", "messages": [{"role": "user", "content": "x"}]}
        )
    with pytest.raises(ValidationError):
        KnowledgeChatReq.model_validate(
            {"mode": "all", "messages": [{"role": "assistant", "content": "x"}]}
        )
    grants = AgentKbGrantsPutReq.model_validate(
        {"items": [{"kbId": 2}, {"kbId": 2}, {"kbId": 3, "permission": "query"}]}
    )
    assert [item.kb_id for item in grants.items] == [2, 3]
    with pytest.raises(ValidationError):
        AgentKbGrantsPutReq.model_validate({"items": [{"kbId": 2, "permission": "write"}]})
