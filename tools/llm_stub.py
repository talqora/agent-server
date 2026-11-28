"""本地 LLM stub:OpenAI 兼容协议(chat / 流式 / 工具调用 / embeddings)的确定性模拟。

用途:本机没有 Ollama 或真实 API key 时,支撑 rag-server / game-server 的**完整本地端到端测试**:
- ``POST /v1/chat/completions``:
  - **game 代码生成**(system 含"H5 小游戏开发专家"):
    返回**确定性**的两段围栏(```html 点击游戏 + ```json 试玩清单),
    供 game-server 生成链路端到端冒烟;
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

# ── game-server 代码生成的确定性 stub ──
# 判定特征词:与 game_server/mechanisms/codegen.py 的系统提示词对齐(debug/05 三方契约教训)。
GAME_SPEC_MARKER = "H5 小游戏开发专家"  # 生成/修复/编辑共用(CodeGenerator/Repairer/Editor)

# 确定性返回两段围栏(```html + ```json),供 game-server 生成链路端到端冒烟。
# 代码 = 极简点击游戏(与 baseline 玩法同构);清单 = 对应试玩清单。
GAME_CODE_CONTENT = (
    '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><title>点击挑战</title>\n'
    "<style>body{font-family:system-ui;display:flex;align-items:center;justify-content:center;"
    "height:100vh;margin:0;background:#f8fafc}#card{background:#fff;border-radius:16px;"
    "padding:40px;text-align:center;box-shadow:0 8px 24px rgba(0,0,0,.1)}"
    "#score{font-size:56px;font-weight:800;color:#4f46e5}#hint{color:#64748b;margin-top:8px}"
    "</style>\n"
    '</head><body><div id="card"><div id="score">0</div>'
    '<div id="hint">点击任意位置得分,5 分通关</div></div>\n'
    "<script>\n"
    "var score = 0;\n"
    "document.addEventListener('click', function () {\n"
    "  score += 1;\n"
    "  window.H5.setScore(score);\n"
    "  document.getElementById('score').textContent = score;\n"
    "  if (score >= 5) { window.H5.finish(score); document.getElementById('hint').textContent = '通关!'; }\n"
    "});\n"
    "</script></body></html>"
)


def _game_playlist_steps_json() -> str:
    """构造 5 次点击的步骤 JSON(与 GAME_CODE_CONTENT 的 score>=5 finish 自洽)。"""
    steps = [
        {"name": "就绪", "op": "wait", "ms": 500, "expect": "window.__H5_STATE__.ready === true"},
        *[
            {
                "name": f"点击第{i}次",
                "op": "click",
                "selector": "body",
                "expect": f"window.__H5_STATE__.score === {i}",
            }
            for i in range(1, 6)
        ],
    ]
    return json.dumps(steps, ensure_ascii=False)


GAME_PLAYLIST_JSON = (
    '{"title":"点击挑战","win":"点击 5 次通关","steps":'
    + _game_playlist_steps_json()
    + ',"final":"window.__H5_STATE__.finished === true"}'
)


def _is_game_spec_request(messages: list[dict[str, Any]]) -> bool:
    return any(
        m.get("role") == "system" and GAME_SPEC_MARKER in str(m.get("content", ""))
        for m in messages
    )


def _game_code_content(messages: list[dict[str, Any]]) -> str:
    """确定性返回两段围栏内容(```html + ```json)。生成/编辑均原样返回。"""
    return f"```html\n{GAME_CODE_CONTENT}\n```\n```json\n{GAME_PLAYLIST_JSON}\n```"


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

    # game-server 代码生成/修复/编辑:确定性两段围栏(优先于 rag 的 tool_calls 逻辑)
    game_spec_text: str | None = None
    if _is_game_spec_request(messages):
        game_spec_text = _game_code_content(messages)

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
                # stream_options.include_usage 语义:末 chunk 带 usage(计费上报用)
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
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
