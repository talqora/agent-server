# ruff: noqa: RUF002, RUF003
"""评测平台 Pydantic 请求模型（v3）。"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from rag_server.modules.agents.schemas import CamelModel


class EvalRunCreateReq(CamelModel):
    dataset_id: int = Field(gt=0)
    # v3 目标适配器：fixed_prompt | sandbox_baseline | production_knowledge | production_memory | end_to_end
    adapter: str = ""
    # 仅为兼容旧管理页输入字段；核心执行只认 adapter/eval_spec
    target_type: str | None = None
    target_agent_id: int | None = Field(default=None, gt=0)
    trials: int = Field(default=1, ge=1, le=10)
    options: dict[str, Any] = Field(default_factory=dict)
