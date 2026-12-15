"""评测平台的 Pydantic 请求模型(响应由 service 组装 camelCase dict)."""

from __future__ import annotations

from pydantic import Field, field_validator

from rag_server.modules.agents.schemas import CamelModel


class EvalRunCreateReq(CamelModel):
    dataset_id: int = Field(gt=0)
    target_type: str = Field(default="sandbox", pattern="^(sandbox|agent)$")
    target_agent_id: int | None = Field(default=None, gt=0)
    trials: int = Field(default=1, ge=1, le=5)

    @field_validator("target_type")
    @classmethod
    def _check_target(cls, value: str) -> str:
        if value not in ("sandbox", "agent"):
            raise ValueError("targetType 仅支持 sandbox / agent")
        return value
