"""SSE 帧构造(手写帧,用于 POST 带 body 的流式接口)。"""

from __future__ import annotations

import json
from typing import Any


# 【RAG-13】拼一帧标准 SSE 文本,用于 POST 这类自带请求体的流式接口。
#
# 【执行流程】把事件名放进 event: 行,把整个 dict 序列化成 JSON 放进 data: 行
# (ensure_ascii=False 让中文原样输出、不转成 \uXXXX),末尾补一个空行作为帧结束标记;
# 前端按 event 名选择处理分支。这里手写帧而不引事件源库,是因为 /api/chat 是 POST 且
# 要在读完请求体后自己控制生成节奏,直接用普通 StreamingResponse 输出文本更简单。
def sse_frame(event: str, data: dict[str, Any]) -> str:
    """构造一帧 SSE:``event: <name>\\ndata: <json>\\n\\n``(与 Node 版帧格式一致)。"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
