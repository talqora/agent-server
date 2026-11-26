"""game 模块 HTTP 层请求/响应模型。

注:契约尚未 proto 化(P1 引入 proto 域 ourchat/game/v1 后换成生成物);
当前用轻量 pydantic 请求模型 + dict 响应,形状稳定即可。
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class GenerateRequest(BaseModel):
    """一句话需求(自然语言描述想要的小游戏)。"""

    prompt: str = Field(min_length=1, max_length=500)
