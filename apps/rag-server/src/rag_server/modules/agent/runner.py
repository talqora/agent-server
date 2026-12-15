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
        subject_resolver: Any | None = None,
    ) -> None:
        self._llm = llm
        self._run_engine = run_engine
        self._settings = settings
        self._memory = memory
        # 本地 user id → biz subject 的解析器(user_store.find_subject_by_id,
        # 与 billing 同款):服务委托(OBO)模式下 actAs 声明的来源。
        self._subject_resolver = subject_resolver
        self._registry = ToolRegistry(
            session_factory=session_factory,
            llm=llm,
            retriever=RagRetriever(session_factory=session_factory, llm=llm, vector=vector),
            default_top_k=settings.rag_top_k,
            chat_index=chat_index,
            biz_client=biz_client,
            chat_top_k=settings.rag_top_k,
        )

    # 【RAG-22】组装提示词与工具清单,进入"问模型 → 看要不要调工具 → 再问"的多轮循环。
    #
    # 【执行流程】先造 ToolContext(带 user_id 做多租户过滤、run_id 便于日志定位),取全部
    # 工具 schema;messages 以 system(SYSTEM_PROMPT)开头、接上 run.task;然后最多循环
    # agent_max_iterations 轮,每轮 chat_with_tools 把 tools 一并交给模型、由它自己决定是否
    # 调用工具;拿到的 message 立刻 append 进 messages,这样下一轮模型能看到自己上一轮说了
    # 什么、调过什么,形成多步推理。
    async def run(self, run: RunRecord) -> None:
        # 服务委托(OBO):run 由 HTTP 层验签用户 token 后创建,即「用户已授权」
        # 的持久化证据;这里把本地 id 反查成 biz subject,作为对 biz 的 actAs
        # 声明(不持有、不转发用户凭证)。取不到时 chat_history 中性降级。
        act_as: int | None = None
        if self._subject_resolver is not None:
            try:
                raw = await self._subject_resolver(run.user_id)
                if raw:
                    act_as = int(raw)
            except (TypeError, ValueError):
                logger.warning("actAs 解析失败,chat_history 将降级 run=%s", run.run_id)
        ctx = ToolContext(user_id=run.user_id, run_id=run.run_id, act_as=act_as)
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

            # 【RAG-23】逐个执行模型要求的工具调用,把结果拼回对话再进下一轮。
            #
            # 【执行流程】只处理 type=function 的调用:先 _parse_args 把 arguments 这个
            # JSON 字符串解析成 dict(空或不合法就当 {}),emit tool_called 让前端显示
            # "正在调什么",再 _exec_tool 真正执行,emit tool_result(结果截 2000 字,
            # 防单条事件过大);最后 append 一条 role=tool 且带 tool_call_id 的消息 ——
            # 模型靠这个 id 把结果对回自己刚才的调用。工具失败不中断,错误文本喂回模型纠偏。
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

        # 【RAG-24】模型给出不带工具调用的回答、或到达步数上限时,产出一条终态 final_answer。
        #
        # 【执行流程】循环里 message.tool_calls 为空就说明模型已经作答:emit final_answer
        # (content 可能是空串)后 return,run 由外层 processor 负责收尾;若跑满
        # agent_max_iterations 还在反复调工具(死循环风险,会把上下文和费用打爆),打 warning
        # 并 emit 一条 truncated=True 的 final_answer —— 宁可给出"未得出结论",也不让 SSE
        # 一直挂着没有终态事件,否则前端永远在等待动画。
        # 兜底:达到步数上限仍未收敛,给前端一个终态 final_answer 而非悬挂
        logger.warning(
            "run=%s 达到最大推理步数 %s", run.run_id, self._settings.agent_max_iterations
        )
        await self._run_engine.emit(
            run.run_id,
            "final_answer",
            {"content": "(已达最大推理步数,未能得出最终答案)", "truncated": True},
        )

    # 【RAG-25】按名取工具执行,任何异常都转成文本交给模型自己纠偏。
    #
    # 【执行流程】registry.get(name) 取不到就返回"未知工具"(模型可能编了不存在的工具名);
    # 否则 await tool.run(args, ctx),工具内部抛异常时在这里捕获、打 error 日志,并返回
    # "工具执行失败:原因" —— 单个工具出错不会让整个 run 崩,模型看到错误文本后可以换参数
    # 或换工具重试,把失败变成下一轮推理的输入。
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
