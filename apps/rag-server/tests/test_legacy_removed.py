"""旧模块/旧路由/旧模型/旧表已彻底删除的回归测试。"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from rag_server import main as main_module
from rag_server.db import models
from rag_server.settings import Settings


@pytest.mark.parametrize(
    "module_name",
    [
        "rag_server.modules.proactive.service",
        "rag_server.modules.memory.service",
        "rag_server.modules.chat_index.service",
        "rag_server.modules.unified.router",
        "rag_server.modules.conversations.router",
        "rag_server.modules.task_sessions.router",
        "rag_server.modules.agent.router",
        "rag_server.modules.group_agent.orchestrator",
        "rag_server.modules.runs.processor",
        "rag_server.modules.documents.router",
        "rag_server.shared.retrieval",
        "rag_server.shared.run_bridge",
    ],
)
def test_legacy_modules_not_importable(module_name: str) -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(module_name)


def test_legacy_models_removed_and_new_models_present() -> None:
    for old_name in (
        "Document",
        "DocumentChunk",
        "Conversation",
        "Message",
        "TaskSession",
        "Run",
        "RunEvent",
        "RouteDecision",
        "AgentBot",
        "UserProfile",
        "Memory",
        "ProactiveDecision",
        "DraftedReply",
        "UserAgentSettings",
    ):
        assert not hasattr(models, old_name), old_name
    for new_name in (
        "User",
        "InboundEvent",
        "Agent",
        "KnowledgeBase",
        "KnowledgeBaseItem",
        "KnowledgeBaseDocument",
        "KnowledgeBaseChunk",
        "KnowledgeBaseEvent",
        "AgentKnowledgeGrant",
    ):
        assert hasattr(models, new_name), new_name
    for old_name in (
        "AgentKnowledgeItem",
        "AgentDocument",
        "AgentKnowledgeChunk",
        "AgentKnowledgeEvent",
    ):
        assert not hasattr(models, old_name), old_name


def test_routes_only_new_surface() -> None:
    app = main_module.create_app()
    paths = set(app.openapi()["paths"].keys())
    assert "/api/health" in paths
    assert "/api/auth/me" in paths
    assert "/api/internal/agent/events" in paths
    assert "/api/agents" in paths
    assert "/api/agents/{agent_id}" in paths
    assert "/api/agents/{agent_id}/provision" in paths
    assert "/api/agents/{agent_id}/knowledge-bases" in paths
    assert "/api/knowledge-bases" in paths
    assert "/api/knowledge-bases/{kb_id}" in paths
    assert "/api/knowledge-bases/{kb_id}/knowledge" in paths
    assert "/api/knowledge-bases/{kb_id}/knowledge/items" in paths
    assert "/api/knowledge-bases/{kb_id}/knowledge/documents" in paths
    assert "/api/knowledge-bases/chat" in paths
    assert "/api/agents/{agent_id}/knowledge" not in paths
    assert "/api/agents/{agent_id}/knowledge/items" not in paths
    assert "/api/agents/{agent_id}/knowledge/documents" not in paths
    forbidden_prefixes = (
        "/api/agents/{agent_id}/knowledge/",
        "/api/documents",
        "/api/conversations",
        "/api/task-sessions",
        "/api/agent/",
        "/api/unified",
        "/api/runs",
        "/api/chat-index",
        "/api/memory",
        "/api/proactive",
        "/api/internal/agent/bots",
        "/api/internal/agent/settings",
        "/api/internal/agent/conversations",
    )
    for path in paths:
        for prefix in forbidden_prefixes:
            assert not path.startswith(prefix), path


def test_settings_cleaned() -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="postgresql+asyncpg://u:p@localhost/db",
    )
    assert settings.max_agents_per_user == 10
    assert settings.max_knowledge_bases_per_user == 20
    assert settings.agent_reconcile_interval_seconds == 60
    assert settings.milvus_collection == "knowledge_base_chunks"
    for old_attr in ("group_agent_enabled", "history_limit", "agent_max_iterations"):
        assert not hasattr(settings, old_attr)
    assert settings.group_agent_rate_limit_per_min == 3
    assert settings.group_agent_reply_max_chars == 500
    assert settings.rag_top_k == 6


def test_migration_drops_legacy_tables_and_creates_new() -> None:
    versions_dir = Path(__file__).resolve().parents[1] / "alembic" / "versions"
    migration = versions_dir / "a1b2c3d4e5f6_agent_definitions_and_knowledge.py"
    text = migration.read_text(encoding="utf-8")
    assert 'revision: str = "a1b2c3d4e5f6"' in text
    assert 'down_revision: str | None = "g7b1c5e0f9a8"' in text
    for table in (
        "conversations",
        "messages",
        "task_sessions",
        "runs",
        "run_events",
        "documents",
        "document_chunks",
        "route_decisions",
        "agent_bots",
        "user_profiles",
        "memories",
        "proactive_decisions",
        "drafted_replies",
        "user_agent_settings",
    ):
        assert f'"{table}"' in text
    for table in (
        "agents",
        "agent_knowledge_items",
        "agent_documents",
        "agent_knowledge_chunks",
    ):
        assert f'"{table}"' in text
    assert 'op.create_table(\n        "agents"' in text
    assert '"inbound_events"' not in text

    cleaned_migration = versions_dir / "b2c3d4e5f6a7_add_agent_cleaned_at.py"
    cleaned_text = cleaned_migration.read_text(encoding="utf-8")
    assert 'revision: str = "b2c3d4e5f6a7"' in cleaned_text
    assert 'down_revision: str | None = "a1b2c3d4e5f6"' in cleaned_text
    assert '"cleaned_at"' in cleaned_text
    assert "op.add_column" in cleaned_text and "op.drop_column" in cleaned_text
