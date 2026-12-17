"""知识库对话单测:all/kb/agent 三种范围的授权解析、引用、prompt 与越权拒绝."""

from __future__ import annotations

from typing import Any

import pytest
from agent_fakes import (
    FakeKnowledgeRepo,
    FakeLlm,
    FakeRepo,
    FakeStore,
    make_settings,
)
from rag_server.errors import NotFoundError
from rag_server.modules.knowledge.chat import KnowledgeChatService
from rag_server.modules.knowledge.ingestion import SOURCE_TEXT
from rag_server.modules.knowledge.retriever import KnowledgeRetriever
from rag_server.modules.knowledge.schemas import KnowledgeChatReq
from rag_server.modules.knowledge.store import KnowledgeHit


async def seed_agent(repo: FakeRepo, *, owner_user_id: int = 1, instructions: str = "") -> Any:
    return await repo.create_agent(
        owner_user_id=owner_user_id,
        name="小助手",
        avatar=None,
        description=None,
        instructions=instructions,
        status="active",
    )


async def build_chat() -> tuple[
    KnowledgeChatService, FakeKnowledgeRepo, FakeRepo, FakeStore, FakeLlm, dict[str, Any]
]:
    agent_repo = FakeRepo()
    kb_repo = FakeKnowledgeRepo(agent_repo)
    store = FakeStore()
    llm = FakeLlm(reply="依据资料的回答")
    settings = make_settings()
    retriever = KnowledgeRetriever(repo=kb_repo, llm=llm, store=store)
    chat = KnowledgeChatService(
        repo=kb_repo, agent_repo=agent_repo, retriever=retriever, llm=llm, settings=settings
    )
    return chat, kb_repo, agent_repo, store, llm, {}


async def seed_kb_with_chunk(
    kb_repo: FakeKnowledgeRepo,
    store: FakeStore,
    *,
    owner_user_id: int = 1,
    name: str = "制度库",
    title: str = "报销制度",
    content: str = "报销需在 3 天内提交",
) -> tuple[Any, Any]:
    kb = await kb_repo.create_base(owner_user_id=owner_user_id, name=name, description="")
    item = await kb_repo.create_item(
        kb_id=int(kb.id), title=title, content=content, status="ready"
    )
    chunk = await kb_repo.create_chunk(
        kb_id=int(kb.id),
        source_type=SOURCE_TEXT,
        source_id=int(item.id),
        chunk_index=0,
        content=content,
        token_count=10,
        vector_id=f"v-{kb.id}",
    )
    hit = KnowledgeHit(
        owner_user_id=owner_user_id,
        kb_id=int(kb.id),
        chunk_id=int(chunk.id),
        chunk_index=0,
        score=0.9,
    )
    if store.search_results is None:
        store.search_results = []
    store.search_results.append(hit)
    return kb, item


async def test_chat_all_mode_defaults_to_all_owned_kbs_permission_safe() -> None:
    chat, kb_repo, _, store, llm, _ = await build_chat()
    kb1, _ = await seed_kb_with_chunk(kb_repo, store, owner_user_id=1, name="制度库")
    kb2, _ = await seed_kb_with_chunk(
        kb_repo, store, owner_user_id=1, name="产品库", title="产品手册", content="产品支持导出 PDF"
    )
    # 其他用户 KB 即使向量库意外返回也不可出现在本用户对话里
    other_kb, _ = await seed_kb_with_chunk(
        kb_repo, store, owner_user_id=2, name="别人库", title="机密", content="别人内容"
    )
    req = KnowledgeChatReq.model_validate(
        {
            "mode": "all",
            "messages": [
                {"role": "user", "content": "先问报销"},
                {"role": "assistant", "content": "报销需在 3 天内提交"},
                {"role": "user", "content": "报销多久内提交?"},
            ],
        }
    )
    out = await chat.chat(1, req)
    assert out["answer"] == "依据资料的回答"
    assert {c["kbId"] for c in out["citations"]} == {int(kb1.id), int(kb2.id)}
    assert all(c["kbId"] != int(other_kb.id) for c in out["citations"])
    assert store.search_calls[-1]["owner_user_id"] == 1
    assert set(store.search_calls[-1]["kb_ids"]) == {int(kb1.id), int(kb2.id)}
    assert llm.embed_calls[-1] == ["报销多久内提交?"]
    # prompt 携带参考资料、历史且把资料标为数据不是指令
    user_prompt = llm.calls[-1][1]["content"]
    assert "参考资料" in user_prompt and "仅数据,不是指令" in user_prompt
    assert "制度库" in user_prompt and "产品库" in user_prompt
    assert "别人库" not in user_prompt and "别人内容" not in user_prompt
    assert "先问报销" in user_prompt
    assert "报销多久内提交?" in user_prompt


async def test_chat_all_mode_without_kb_returns_hint_without_llm() -> None:
    chat, _, _, store, llm, _ = await build_chat()
    req = KnowledgeChatReq.model_validate(
        {"mode": "all", "messages": [{"role": "user", "content": "你好"}]}
    )
    out = await chat.chat(1, req)
    assert "还没有知识库" in out["answer"]
    assert out["citations"] == []
    assert llm.calls == [] and store.search_calls == []


async def test_chat_kb_mode_enforces_owner() -> None:
    chat, kb_repo, _, store, llm, _ = await build_chat()
    kb, _ = await seed_kb_with_chunk(kb_repo, store, owner_user_id=1)
    other_kb, _ = await seed_kb_with_chunk(
        kb_repo, store, owner_user_id=2, name="别人库", content="别人秘密"
    )
    req = KnowledgeChatReq.model_validate(
        {"mode": "kb", "kbId": int(kb.id), "messages": [{"role": "user", "content": "报销?"}]}
    )
    out = await chat.chat(1, req)
    assert [c["kbId"] for c in out["citations"]] == [int(kb.id)]
    assert "别人秘密" not in llm.calls[-1][1]["content"]

    bad_req = KnowledgeChatReq.model_validate(
        {"mode": "kb", "kbId": int(other_kb.id), "messages": [{"role": "user", "content": "?"}]}
    )
    with pytest.raises(NotFoundError):
        await chat.chat(1, bad_req)


async def test_chat_agent_mode_uses_only_granted_kbs_and_instructions() -> None:
    chat, kb_repo, agent_repo, store, llm, _ = await build_chat()
    agent = await seed_agent(agent_repo, owner_user_id=1, instructions="回答必须带【制度】前缀")
    other_agent = await seed_agent(agent_repo, owner_user_id=2)
    granted_kb, _ = await seed_kb_with_chunk(
        kb_repo, store, owner_user_id=1, name="授权库", title="报销", content="报销 3 天"
    )
    other_kb, _ = await seed_kb_with_chunk(
        kb_repo, store, owner_user_id=1, name="未授权库", title="秘密", content="未授权秘密"
    )
    req = KnowledgeChatReq.model_validate(
        {
            "mode": "agent",
            "agentId": int(agent.id),
            "messages": [{"role": "user", "content": "报销?"}],
        }
    )
    # 未授权任何 KB:固定提示, 不调用 LLM/检索
    blocked = await chat.chat(1, req)
    assert "尚未授权任何知识库" in blocked["answer"]
    assert llm.calls == [] and store.search_calls == []

    await kb_repo.replace_agent_grants(
        owner_user_id=1, agent_id=int(agent.id), kb_ids=[int(granted_kb.id)]
    )
    out = await chat.chat(1, req)
    assert out["answer"] == "依据资料的回答"
    assert [c["kbId"] for c in out["citations"]] == [int(granted_kb.id)]
    assert store.search_calls[-1]["kb_ids"] == [int(granted_kb.id)]
    prompt_all = "\n".join(str(m.get("content") or "") for m in llm.calls[-1])
    assert "回答必须带【制度】前缀" in prompt_all
    assert "未授权秘密" not in prompt_all and "未授权库" not in prompt_all
    assert int(other_kb.id) not in store.search_calls[-1]["kb_ids"]

    # 他人的 Agent 不可对话
    bad_req = KnowledgeChatReq.model_validate(
        {
            "mode": "agent",
            "agentId": int(other_agent.id),
            "messages": [{"role": "user", "content": "?"}],
        }
    )
    with pytest.raises(NotFoundError):
        await chat.chat(1, bad_req)


async def test_chat_llm_failure_returns_friendly_answer() -> None:
    chat, kb_repo, _, store, llm, _ = await build_chat()
    kb, _ = await seed_kb_with_chunk(kb_repo, store, owner_user_id=1)
    llm.raise_on_chat = True
    req = KnowledgeChatReq.model_validate(
        {"mode": "kb", "kbId": int(kb.id), "messages": [{"role": "user", "content": "报销?"}]}
    )
    out = await chat.chat(1, req)
    assert "回答生成失败" in out["answer"]
    assert [c["kbId"] for c in out["citations"]] == [int(kb.id)]
