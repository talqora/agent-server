"""统一入口的意图路由:LLM 判断 + 结构化输出。

设计(用户拍板):第一层意图识别就交给 LLM——我们只提供工具(工具能力在提示词中
描述),LLM 判断请求是简单还是复杂:
- **fast**:简单问题(寒暄/单点知识问答),一次检索即可答,不进入工具编排;
- **agent**:需要多步工具编排(总结/对比/整理多文档、查文档清单等元信息)。
不做零成本正则规则层(规则脆、维护成本高,且拦不住"我有哪篇文档"这类短元信息问法)。
解析失败/LLM 异常一律降级 fast(便宜路径兜底)。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from agent_core.llm import ChatCompletionMessageParam, LlmClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import RouteDecision as RouteDecisionRow

logger = logging.getLogger("rag_server.unified.routing")

# 路由提示词:告诉 LLM 可用的工具能力,由它判断该走哪条执行路径。
CLASSIFY_PROMPT = "\n".join(
    [
        "你是一个意图路由器。你可以使用以下工具帮助用户:",
        "- retrieve_knowledge:语义检索用户知识库片段(回答资料内容类问题);",
        "- list_documents:列出用户已上传的全部文档;",
        "- summarize_document:概括某一个文档;",
        "- organize:按文件名关键词筛选文档;",
        "- chat_search:在用户开启的聊天记录索引中语义检索(回忆「我聊过什么/我之前说过」这类问题);",
        "- chat_history:按会话或关键词拉取聊天消息原文窗口。",
        "请判断用户请求该走哪条执行路径:",
        "- fast:简单问题(寒暄、闲聊、单个知识点问答),一次检索即可回答,",
        "  不需要进入多步工具编排;",
        "- agent:需要多步工具编排。例如:总结/对比/整理多个文档、跨文档综合分析、",
        '  "帮我做某件事"类任务,以及"我有哪篇文档/有哪些资料/要哪套文档/我的文档都有什么"',
        "  这类要查文档清单的元信息问题(intent 归 doc_inventory)",
        "  (清单靠工具查询,语义检索答不了);",
        "- 重要:凡涉及回忆用户自身聊天历史或个人信息的问题(如「我聊过什么」「我之前说过」",
        "  「我上次和某人聊了什么」「我最近去过哪些城市」「我和谁约定了什么」这类关于用户",
        "  自身经历/行程/约定的回忆),必须走 agent 路径——回答依赖 chat_search/chat_history",
        "  工具检索聊天记录,fast 路径没有这些工具、回答不了这类问题。",
        "只输出一行 JSON(不要 markdown 代码块、不要其他任何文字),字段如下:",
        '{"intent": "greeting|knowledge|doc_inventory|multi_doc|organize|other", '
        '"complexity": "simple|complex", "path": "fast|agent", '
        '"reason": "一句话理由", "confidence": 0.0到1.0之间的小数}',
    ]
)

FAST_PATH = "fast"
AGENT_PATH = "agent"

LAYER_LLM = "llm"
LAYER_LLM_FALLBACK = "llm_fallback"


@dataclass(frozen=True)
class RouteDecision:
    """一次路由决策:path 决定执行分级,layer/reason/confidence 供准确率评测。"""

    path: str  # fast | agent
    intent: str
    confidence: float
    reason: str
    layer: str  # llm | llm_fallback


class IntentRouter:
    """意图路由:一次 LLM 分类调用;失败兜底 fast。"""

    def __init__(self, *, llm: LlmClient) -> None:
        self._llm = llm

    # 【RAG-09】用一次 LLM 调用判断请求走 fast 还是 agent,任何失败都降级 fast。
    #
    # 【执行流程】route 只把 query 去掉首尾空格转给 _classify;_classify 用 CLASSIFY_PROMPT
    # (提示词里列了四个工具能力,让模型知道 agent 路径能干什么)加用户问题调 chat,
    # 再把返回文本剥掉可能包的 markdown 代码围栏后 json.loads;取 path 字段,不在 fast/agent
    # 白名单就抛错进 except —— 解析失败、超时、模型乱答都返回 path=fast、layer=llm_fallback,
    # 保证路由环节出问题也不会让这次请求失败,只是退化成最便宜的直答。
    async def route(self, query: str) -> RouteDecision:
        return await self._classify(query.strip())

    async def _classify(self, query: str) -> RouteDecision:
        """LLM 分类 + 结构化输出;任何异常/非法输出都兜底 fast(便宜路径)。"""
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": CLASSIFY_PROMPT},
            {"role": "user", "content": query},
        ]
        try:
            raw = await self._llm.chat(messages)
            parsed = self._parse_json(raw)
            path = str(parsed.get("path", "")).strip().lower()
            if path not in (FAST_PATH, AGENT_PATH):
                raise ValueError(f"非法 path: {path!r}")
            confidence = float(parsed.get("confidence", 0.0))
            if not 0.0 <= confidence <= 1.0:
                confidence = 0.5
            intent = str(parsed.get("intent", "unknown")).strip() or "unknown"
            reason = str(parsed.get("reason", "")).strip() or "LLM 分类无理由"
            return RouteDecision(
                path=path,
                intent=intent[:32],
                confidence=confidence,
                reason=f"LLM:{reason[:200]}",
                layer=LAYER_LLM,
            )
        except Exception as exc:
            logger.warning("LLM 意图分类失败,降级 fast: %s", exc)
            return RouteDecision(
                path=FAST_PATH,
                intent="unknown",
                confidence=0.0,
                reason="LLM 分类失败,降级 fast(便宜路径兜底)",
                layer=LAYER_LLM_FALLBACK,
            )

    @staticmethod
    def _parse_json(raw: str) -> dict[str, Any]:
        """模型输出常包 markdown 代码围栏,剥壳后 json.loads;失败抛异常由调用方兜底。"""
        text = raw.strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.startswith("json"):
                text = text[4:]
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("分类输出不是 JSON 对象")
        return parsed

    # ── 升级/降级钩子(Phase 2 实现并接线;当前恒 False,router 尚未调用)──

    async def maybe_upgrade_after_retrieve(
        self, *, decision: RouteDecision, retrieved_count: int, top_score: float | None
    ) -> bool:
        """Phase 2:fast path 检索为空或低置信度 → 升级 agent path。当前恒 False。"""
        return False

    async def maybe_downgrade_no_tools(
        self, *, decision: RouteDecision, first_round_tool_calls: int
    ) -> bool:
        """Phase 2:agent path 首轮无工具调用 → 降级直答。当前恒 False。"""
        return False


class RouteDecisionStore:
    """路由决策落库(评测留痕):每次 /api/chat 都记 intent/path/confidence/reason/耗时。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    # 【RAG-10】把一次路由决策写进 route_decisions 表,供准确率评测与事后复盘。
    #
    # 【执行流程】开一个 session 组装 RouteDecisionRow:query 截 512、intent 截 32、
    # path 截 16、reason 截 255、layer 截 16 —— 这些列是定长 varchar,超长会让 insert 失败;
    # 然后 add + commit,再 refresh 拿回自增 id 与数据库生成的 created_at。
    # 调用方 _save_decision 用 try/except 包住,落库失败只记日志,不影响这次回答。
    async def save(
        self,
        *,
        user_id: int,
        session_id: int,
        query: str,
        decision: RouteDecision,
        latency_ms: int,
        run_id: str | None = None,
    ) -> RouteDecisionRow:
        async with self._sf() as session:
            row = RouteDecisionRow(
                user_id=user_id,
                session_id=session_id,
                query=query[:512],
                intent=decision.intent[:32],
                path=decision.path[:16],
                confidence=decision.confidence,
                reason=decision.reason[:255],
                layer=decision.layer[:16],
                latency_ms=latency_ms,
                run_id=run_id,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def list_recent(self, user_id: int, limit: int = 50) -> list[RouteDecisionRow]:
        """按时间倒序取某用户近 N 条决策(供评测/复盘查询)。"""
        async with self._sf() as session:
            rows = await session.scalars(
                select(RouteDecisionRow)
                .where(RouteDecisionRow.user_id == user_id)
                .order_by(RouteDecisionRow.created_at.desc())
                .limit(limit)
            )
            return list(rows)
