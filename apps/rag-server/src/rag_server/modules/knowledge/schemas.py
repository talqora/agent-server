"""知识库、Agent 授权与知识库对话的请求/响应模型(camelCase alias)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from rag_server.modules.agents.schemas import CamelModel

KB_NAME_MAX = 64
KB_DESCRIPTION_MAX = 500
KNOWLEDGE_TITLE_MAX = 120
KNOWLEDGE_CONTENT_MAX = 8000
CHAT_MAX_MESSAGES = 20
CHAT_MESSAGE_MAX_CHARS = 2000


# ── 知识库请求 ──


class KnowledgeBaseCreateReq(CamelModel):
    name: str = Field(min_length=1, max_length=KB_NAME_MAX)
    description: str = Field(default="", max_length=KB_DESCRIPTION_MAX)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("description", mode="before")
    @classmethod
    def _strip_description(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class KnowledgeBaseUpdateReq(CamelModel):
    name: str | None = Field(default=None, min_length=1, max_length=KB_NAME_MAX)
    description: str | None = Field(default=None, max_length=KB_DESCRIPTION_MAX)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("description", mode="before")
    @classmethod
    def _strip_description(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class KnowledgeItemCreateReq(CamelModel):
    title: str = Field(default="", max_length=KNOWLEDGE_TITLE_MAX)
    content: str = Field(min_length=1, max_length=KNOWLEDGE_CONTENT_MAX)

    @field_validator("title", mode="before")
    @classmethod
    def _strip_title(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("content")
    @classmethod
    def _check_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("知识内容不能为空")
        return value


class KnowledgeItemUpdateReq(CamelModel):
    title: str | None = Field(default=None, max_length=KNOWLEDGE_TITLE_MAX)
    content: str | None = Field(default=None, min_length=1, max_length=KNOWLEDGE_CONTENT_MAX)

    @field_validator("title", mode="before")
    @classmethod
    def _strip_title(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("content")
    @classmethod
    def _check_content(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("知识内容不能为空")
        return value


class AgentKbGrantItemReq(CamelModel):
    kb_id: int = Field(gt=0)
    permission: Literal["query"] = "query"


class AgentKbGrantsPutReq(CamelModel):
    items: list[AgentKbGrantItemReq] = Field(default_factory=list)

    @model_validator(mode="after")
    def _dedupe(self) -> AgentKbGrantsPutReq:
        seen: set[int] = set()
        unique: list[AgentKbGrantItemReq] = []
        for item in self.items:
            if item.kb_id not in seen:
                seen.add(item.kb_id)
                unique.append(item)
        self.items = unique
        return self


class KnowledgeChatMessageReq(CamelModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=CHAT_MESSAGE_MAX_CHARS)

    @field_validator("content")
    @classmethod
    def _check_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("消息内容不能为空")
        return value


class KnowledgeChatReq(CamelModel):
    mode: Literal["all", "kb", "agent"] = "all"
    kb_id: int | None = Field(default=None, gt=0)
    agent_id: int | None = Field(default=None, gt=0)
    messages: list[KnowledgeChatMessageReq] = Field(min_length=1, max_length=CHAT_MAX_MESSAGES)

    @model_validator(mode="after")
    def _validate(self) -> KnowledgeChatReq:
        if self.messages[-1].role != "user":
            raise ValueError("最后一条消息必须来自用户")
        if self.mode == "kb" and not self.kb_id:
            raise ValueError("知识库模式必须指定 kbId")
        if self.mode == "agent" and not self.agent_id:
            raise ValueError("Agent 模式必须指定 agentId")
        return self


# ── 响应 ──


class KnowledgeBaseOut(CamelModel):
    id: int
    name: str
    description: str
    item_count: int
    doc_count: int
    chunk_count: int
    created_at: datetime
    updated_at: datetime


class KnowledgeItemOut(CamelModel):
    id: int
    kb_id: int
    title: str
    content: str
    status: str
    error_msg: str | None = None
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentOut(CamelModel):
    id: int
    kb_id: int
    filename: str
    mime_type: str
    size_bytes: int
    status: str
    error_msg: str | None = None
    chunk_count: int
    created_at: datetime
    updated_at: datetime


class KnowledgeOverviewOut(CamelModel):
    items: list[KnowledgeItemOut]
    documents: list[KnowledgeDocumentOut]


class DocumentUploadOut(CamelModel):
    document_id: int
    status: str


class KnowledgeEventOut(CamelModel):
    id: int
    kb_id: int
    action: str
    target_type: str
    target_id: int | None = None
    title: str
    detail: str | None = None
    data: dict[str, object] = Field(default_factory=dict)
    created_at: datetime


class KnowledgeHistoryOut(CamelModel):
    items: list[KnowledgeEventOut]
    has_more: bool = False
    next_before_id: int | None = None


class AgentKnowledgeBaseOut(CamelModel):
    kb_id: int
    name: str
    description: str
    permission: str
    updated_at: datetime


class KnowledgeChatCitationOut(CamelModel):
    kb_id: int
    kb_name: str
    title: str
    chunk_id: int
    score: float
    excerpt: str


class KnowledgeChatOut(CamelModel):
    answer: str
    citations: list[KnowledgeChatCitationOut]
