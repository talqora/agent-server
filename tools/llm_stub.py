"""本地 LLM stub:OpenAI 兼容协议(chat / 流式 / 工具调用 / embeddings)的确定性模拟。

用途:本机没有 Ollama 或真实 API key 时,支撑 rag-server / game-server 的**完整本地端到端测试**:
- ``POST /v1/chat/completions``:
  - **game 规格生成**(system 含"需求解析器"特征词):按用户需求关键词返回**确定性**的
    quiz 规格 JSON(中秋/抽奖/默认三套内置题目),供 game-server 生成链路端到端冒烟;
  - rag 的 agent 链路:带 tools 且还没有工具结果 → 先返回一次 tool_call
    (触发 agent 工具循环);否则给最终回答。stream=true 时按 SSE 逐 token 返回。
- ``POST /v1/embeddings``:确定性伪向量(sha256 播种 + 归一化),维度默认 768
  (与 MILVUS_VECTOR_SIZE 一致),供摄取链路真实走通 Milvus 双写。

用法(仓库根):``uv run python tools/llm_stub.py``  # 监听 :11434,与 Ollama 默认端口一致
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

EMBED_DIM = 768
STREAM_TEXT = "这是一段本地端到端测试用的流式回答,用于验证 SSE 逐 token 推送链路。"
FINAL_TEXT = "这是本地端到端测试用的回答。(llm-stub)"

# ── game-server 规格生成的确定性 stub ──
# 判定特征词:与 game_server/mechanisms/specgen.py 的 _ROUTING_SYSTEM 对齐
GAME_SPEC_MARKER = "需求解析器"

# 三套内置 quiz 规格:同一需求关键词恒得同一规格(端到端冒烟的确定性前提)。
# 结构 = LLM 输出线格式(嵌套):{"mechanism", "config"}(与 specgen 提示词契约一致)。
GAME_SPEC_QUIZ_DEFAULT: dict[str, Any] = {
    "mechanism": "quiz",
    "config": {
        "title": "趣味答题闯关",
        "subtitle": "本地端到端测试题目",
        "theme": {"primary": "#4f46e5", "accent": "#f59e0b", "background": "#f8fafc"},
        "questions": [
            {
                "prompt": "互动 H5 小游戏最核心的特点是?",
                "options": ["手机可玩", "需要安装", "不能分享", "只能电脑"],
                "answer_index": 0,
            },
            {
                "prompt": "以下哪个是答题闯关机制族的组成部分?",
                "options": ["题干", "选项", "计分", "以上都是"],
                "answer_index": 3,
            },
        ],
    },
}
GAME_SPEC_QUIZ_MIDAUTUMN: dict[str, Any] = {
    "mechanism": "quiz",
    "config": {
        "title": "中秋答题闯关",
        "subtitle": "月圆人团圆,答题赢好礼",
        "theme": {"primary": "#d97706", "accent": "#f59e0b", "background": "#fffbeb"},
        "questions": [
            {
                "prompt": "中秋节的传统美食是?",
                "options": ["月饼", "粽子", "饺子", "汤圆"],
                "answer_index": 0,
            },
            {
                "prompt": "中秋节的月亮通常是什么形状?",
                "options": ["圆形", "方形", "三角形", "月牙"],
                "answer_index": 0,
            },
            {
                "prompt": "以下哪个与中秋节传说有关?",
                "options": ["嫦娥奔月", "牛郎织女", "精卫填海", "愚公移山"],
                "answer_index": 0,
            },
        ],
    },
}
GAME_SPEC_QUIZ_RAFFLE: dict[str, Any] = {
    "mechanism": "quiz",
    "config": {
        "title": "答题抽奖活动",
        "subtitle": "答对全部题目即可参与抽奖",
        "theme": {"primary": "#dc2626", "accent": "#f59e0b", "background": "#fef2f2"},
        "questions": [
            {
                "prompt": "本次活动答对几题可以抽奖?",
                "options": ["全部答对", "答对一半", "任意一题", "不用答题"],
                "answer_index": 0,
            },
            {
                "prompt": "活动抽奖的中奖概率由什么决定?",
                "options": ["运气", "答题速度", "注册顺序", "以上都不是"],
                "answer_index": 0,
            },
        ],
    },
}


def _is_game_spec_request(messages: list[dict[str, Any]]) -> bool:
    return any(
        m.get("role") == "system" and GAME_SPEC_MARKER in str(m.get("content", ""))
        for m in messages
    )


def _game_spec_content(messages: list[dict[str, Any]]) -> str:
    """按用户需求关键词返回确定性规格 JSON(同一需求恒得同一输出)。"""
    requirement = " ".join(
        str(m.get("content", ""))
        for m in messages
        if m.get("role") == "user" and "不合法" not in str(m.get("content", ""))
    )
    if "中秋" in requirement:
        spec = GAME_SPEC_QUIZ_MIDAUTUMN
    elif "抽奖" in requirement:
        spec = GAME_SPEC_QUIZ_RAFFLE
    else:
        spec = GAME_SPEC_QUIZ_DEFAULT
    return json.dumps(spec, ensure_ascii=False)


app = FastAPI(title="llm-stub")


def _tokens(text: str) -> list[str]:
    """把文本切成小片段模拟逐 token 输出。"""
    step = 3
    return [text[i : i + step] for i in range(0, len(text), step)] or [text]


def _tool_default_args(name: str) -> dict[str, Any]:
    if name == "retrieve_knowledge":
        return {"query": "本地端到端测试"}
    if name == "summarize_document":
        return {"documentId": 1}
    if name == "organize":
        return {"keyword": "测试"}
    return {}


def _vector(text: str) -> list[float]:
    """确定性伪向量:同一文本恒得同一向量(供检索链路自洽)。"""
    seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
    rnd = random.Random(seed)
    vec = [rnd.uniform(-1.0, 1.0) for _ in range(EMBED_DIM)]
    norm = sum(v * v for v in vec) ** 0.5 or 1.0
    return [v / norm for v in vec]


@app.post("/v1/chat/completions", response_model=None)
async def chat_completions(request: Request) -> JSONResponse | StreamingResponse:
    body: dict[str, Any] = await request.json()
    messages: list[dict[str, Any]] = body.get("messages", [])
    tools: list[dict[str, Any]] | None = body.get("tools")
    model: str = body.get("model", "stub-model")
    created = int(time.time())
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    # game-server 规格生成:确定性 JSON(优先于 rag 的 tool_calls 逻辑)
    game_spec_text: str | None = None
    if _is_game_spec_request(messages):
        game_spec_text = _game_spec_content(messages)

    has_tool_result = any(m.get("role") == "tool" for m in messages)
    tool_calls: list[dict[str, Any]] | None = None
    if tools and not has_tool_result and game_spec_text is None:
        first_tool = tools[0]["function"]["name"]
        tool_calls = [
            {
                "id": f"call_{uuid.uuid4().hex[:8]}",
                "type": "function",
                "function": {
                    "name": first_tool,
                    "arguments": json.dumps(_tool_default_args(first_tool), ensure_ascii=False),
                },
            }
        ]

    stream_text = game_spec_text or STREAM_TEXT

    if body.get("stream"):

        async def gen() -> AsyncIterator[str]:
            for token in _tokens(stream_text):
                payload = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": {"content": token}, "finish_reason": None}],
                }
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            stop = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(stop, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    message: dict[str, Any] = {
        "role": "assistant",
        "content": game_spec_text
        if game_spec_text is not None
        else (None if tool_calls else FINAL_TEXT),
    }
    if tool_calls:
        message["tool_calls"] = tool_calls
    return JSONResponse(
        {
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": "tool_calls" if tool_calls else "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
    )


@app.post("/v1/embeddings")
async def embeddings(request: Request) -> JSONResponse:
    body: dict[str, Any] = await request.json()
    inputs = body.get("input")
    if isinstance(inputs, str):
        inputs = [inputs]
    data = [
        {"object": "embedding", "index": i, "embedding": _vector(str(text))}
        for i, text in enumerate(inputs or [])
    ]
    return JSONResponse(
        {
            "object": "list",
            "data": data,
            "model": body.get("model", "stub-embed"),
            "usage": {"prompt_tokens": 1, "total_tokens": 1},
        }
    )


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=11434)
    args = parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
