"""game 模块 HTTP 层请求/响应模型。

注:契约尚未 proto 化(P1 引入 proto 域 ourchat/game/v1 后换成生成物);
当前用轻量 pydantic 请求模型 + dict 响应,形状稳定即可。

命名注意:前端发 camelCase(sessionId),pydantic 默认按 snake_case 解析——
跨端字段必须用 alias 显式声明(populate_by_name 允许两侧命名混用),否则静默丢字段
(踩过:sessionId 被忽略 → 生成永远新建会话,前端选中的会话永远无产物)。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class GenerateRequest(BaseModel):
    """一句话需求(自然语言描述想要的小游戏)。

    sessionId 可选:提供则绑定已有会话(默认会话流),不提供则新建会话(向后兼容)。
    """

    model_config = ConfigDict(populate_by_name=True)

    prompt: str = Field(min_length=1, max_length=500)
    session_id: int | None = Field(default=None, alias="sessionId")


class EditMessageRequest(BaseModel):
    """一轮修改指令(多轮交互;同样受长度约束)。"""

    content: str = Field(min_length=1, max_length=500)
