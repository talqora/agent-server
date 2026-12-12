"""agent 工具编排循环(自建,不依赖 LangGraph/LangChain)。

与 Node 版对齐(apps/node-server/src/modules/agent/agent-runner.service.ts):
- 每步都经 RunEngine.emit 落库 + 广播,形成可断线重连回放的审计轨迹:
  tool_called / tool_result(每次调工具)、final_answer(收敛);
- start/complete 由 RunProcessor 在外层统一包裹,这里只产出领域事件;
- 工具异常不让整个 run 崩,而是把错误文本喂回模型,让它自行纠偏/换路;
- 推理步数上限防工具调用死循环把上下文/费用打爆。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from agent_core.llm import LlmClient
from agent_core.redis import RedisClient
from agent_core.run_engine import RunEngine, RunRecord
from agent_core.vector import MilvusVectorStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.modules.agent.tools import ToolContext, ToolRegistry
from rag_server.modules.bridge.client import BizClient
from rag_server.modules.chat_index.service import ChatIndexService
from rag_server.modules.memory.service import MemoryService
from rag_server.settings import Settings
from rag_server.shared.retrieval import RagRetriever

logger = logging.getLogger("rag_server.agent")

# agent-token 的 Redis 中转键(agent path):HTTP 层写入,worker 取出即删。
# 凭证不落库、带 TTL,过期/丢失时工具按「不可用」中性降级。
RUN_TOKEN_KEY = "run-token:{run_id}"
RUN_TOKEN_TTL_S = 15 * 60

SYSTEM_PROMPT = "\n".join(
    [
        "你是一个能调用工具操作用户个人知识库与聊天记录的助手。",
        "可用工具:list_documents(看有哪些文档)、organize(按关键词筛某类文档)、",
        "summarize_document(概括某个文档)、retrieve_knowledge(语义检索资料片段)、",
        "chat_search(在用户开启的聊天记录索引中语义检索)、",
        "chat_history(按会话/关键词拉取最近聊天消息原文)。",
        "工具选择准则:",
        "- 用户问知识库里有哪些文档/哪套文档/某类资料 → 用 list_documents/organize,",
        "  不要用聊天工具(聊天记录回答不了知识库内容);",
        "- 只有用户明确回忆自己的聊天经历(聊过什么/说过什么)才用 chat_search,",
        "  需要看某段对话原文时才用 chat_history;",
        "- 信息不足时优先换一个工具再试一次,而不是直接下结论。",
        "回答纪律:",
        "- 请先用工具收集信息,再综合作答;最终回答要基于工具返回的真实内容,",
        "  涉及具体文档时用「文档 N」标注来源,涉及聊天片段时用工具返回的 [cN] 编号标注,",
        "  不要编造不存在的文档或聊天内容;",
        "- 工具返回的括号内提示(如「内部授权未就绪」)是给你看的,不要转述给用户,",
        "  只需基于可得信息作答或如实说明该信息暂时拿不到。",
    ]
)


class AgentRunnerService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        llm: LlmClient,
        vector: MilvusVectorStore,
        run_engine: RunEngine,
        settings: Settings,
        chat_index: ChatIndexService | None = None,
        biz_client: BizClient | None = None,
        memory: MemoryService | None = None,
        redis: RedisClient | None = None,
    ) -> None:
        self._llm = llm
        self._run_engine = run_engine
        self._settings = settings
        self._memory = memory
        self._redis = redis
        self._registry = ToolRegistry(
            session_factory=session_factory,
            llm=llm,
            retriever=RagRetriever(session_factory=session_factory, llm=llm, vector=vector),
            default_top_k=settings.rag_top_k,
            chat_index=chat_index,
            biz_client=biz_client,
            chat_top_k=settings.rag_top_k,
        )

    async def run(self, run: RunRecord) -> None:
        # 取回 HTTP 层暂存的用户 agent-token(取后即删);无则 chat_history 中性降级
        agent_token: str | None = None
        if self._redis is not None:
            try:
                key = RUN_TOKEN_KEY.format(run_id=run.run_id)
                agent_token = await self._redis.client.get(key)
                if agent_token:
                    await self._redis.client.delete(key)
            except Exception:
                logger.warning("run-token 读取失败,chat_history 将降级 run=%s", run.run_id)
        ctx = ToolContext(user_id=run.user_id, run_id=run.run_id, agent_token=agent_token)
        tools = self._registry.schemas()

        # S4 记忆注入:画像结构化拼 system,语义记忆按需作为参考消息(方案 §4.4)
        system = SYSTEM_PROMPT
        if self._memory is not None:
            profile = await self._memory.profile_text(run.user_id)
            if profile:
                system = f"{system}\n\n{profile}"
        messages: list[Any] = [
            {"role": "system", "content": system},
            {"role": "user", "content": run.task},
        ]
        if self._memory is not None:
            memory_text = await self._memory.retrieve_text(run.user_id, run.task)
            if memory_text:
                messages.append({"role": "user", "content": memory_text})

        for _ in range(self._settings.agent_max_iterations):
            message = await self._llm.chat_with_tools(messages, tools)
            messages.append(message)

            tool_calls = message.tool_calls or []
            if not tool_calls:
                await self._run_engine.emit(
                    run.run_id, "final_answer", {"content": message.content or ""}
                )
                return

            for call in tool_calls:
                if call.type != "function":
                    continue
                name = call.function.name
                args = self._parse_args(call.function.arguments)
                await self._run_engine.emit(run.run_id, "tool_called", {"name": name, "args": args})
                result = await self._exec_tool(name, args, ctx)
                await self._run_engine.emit(
                    run.run_id, "tool_result", {"name": name, "result": result[:2000]}
                )
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})

        # 兜底:达到步数上限仍未收敛,给前端一个终态 final_answer 而非悬挂
        logger.warning(
            "run=%s 达到最大推理步数 %s", run.run_id, self._settings.agent_max_iterations
        )
        await self._run_engine.emit(
            run.run_id,
            "final_answer",
            {"content": "(已达最大推理步数,未能得出最终答案)", "truncated": True},
        )

    async def _exec_tool(self, name: str, args: dict[str, Any], ctx: ToolContext) -> str:
        tool = self._registry.get(name)
        if tool is None:
            return f"错误:未知工具 {name}"
        try:
            return await tool.run(args, ctx)
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            logger.error("工具 %s 执行失败: %s", name, message)
            return f"工具执行失败:{message}"

    @staticmethod
    def _parse_args(raw: str | None) -> dict[str, Any]:
        """模型给的 arguments 是 JSON 字符串,可能为空或不合法,统一兜成 {}。"""
        try:
            parsed = json.loads(raw or "{}")
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
