"""Agent 面板 API 的 Pydantic 请求/响应模型(camelCase alias)。

请求:alias_generator=to_camel + populate_by_name=True(接受 camelCase 与 snake_case),
extra="ignore"(未知字段忽略);字段约束直接写在模型上(pydantic 守边界)。
响应:ORM 行 → 显式模型 → model_dump(mode="json", by_alias=True)。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel

AGENT_NAME_MAX = 32
AGENT_DESCRIPTION_MAX = 500
AGENT_INSTRUCTIONS_MAX = 4000
KNOWLEDGE_TITLE_MAX = 120
KNOWLEDGE_CONTENT_MAX = 8000


class CamelModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="ignore",
    )


# ── 请求 ──


class AgentCreateReq(CamelModel):
    name: str = Field(min_length=1, max_length=AGENT_NAME_MAX)
    avatar: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=AGENT_DESCRIPTION_MAX)
    instructions: str = Field(default="", max_length=AGENT_INSTRUCTIONS_MAX)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class AgentUpdateReq(CamelModel):
    name: str | None = Field(default=None, min_length=1, max_length=AGENT_NAME_MAX)
    avatar: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=AGENT_DESCRIPTION_MAX)
    instructions: str | None = Field(default=None, max_length=AGENT_INSTRUCTIONS_MAX)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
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


# ── 响应 ──


class AgentOut(CamelModel):
    id: int
    name: str
    avatar: str | None = None
    description: str | None = None
    instructions: str
    biz_user_id: int | None = Field(default=None)
    status: str
    knowledge_count: int
    created_at: datetime
    updated_at: datetime


class KnowledgeItemOut(CamelModel):
    id: int
    agent_id: int
    title: str
    content: str
    status: str
    error_msg: str | None = None
    created_at: datetime
    updated_at: datetime


class AgentDocumentOut(CamelModel):
    id: int
    agent_id: int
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
    documents: list[AgentDocumentOut]


class DocumentUploadOut(CamelModel):
    document_id: int
    status: str


class KnowledgeEventOut(CamelModel):
    id: int
    agent_id: int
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
