"""Agent 面板 API 的 Pydantic 请求/响应模型(camelCase alias).

Agent 不再直接拥有知识;知识库与授权契约见 rag_server.modules.knowledge.schemas.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel

AGENT_NAME_MAX = 32
AGENT_DESCRIPTION_MAX = 500
AGENT_INSTRUCTIONS_MAX = 4000


class CamelModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="ignore",
    )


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


class AgentOut(CamelModel):
    id: int
    name: str
    avatar: str | None = None
    description: str | None = None
    instructions: str
    biz_user_id: int | None = Field(default=None)
    status: str
    knowledge_base_count: int
    created_at: datetime
    updated_at: datetime


class MemoryCreateReq(CamelModel):
    group_id: int
    content: str


class MemoryUpdateReq(CamelModel):
    content: str


class MemoryConsolidateReq(CamelModel):
    group_id: int
