"""Agent 评测执行器:在 worker 中异步跑完一个评测 run.

执行流程(对应 docs/评测/13):
- claim run(queued→running,防重复消费) → 加载数据集/用例;
- 准备目标:内置沙盒 fixture 检索 / 真实 Agent 的 instructions + Milvus 检索;
- 每题:检索 → 复用生产 prompt 组装(build_messages) → LLM(chat_with_usage) →
  规则 checks + 检索关键词命中 + LLM 裁判 → 落 result + 进度 +1;
- 全部结束后聚合指标写 metrics_json 并置 completed;异常置 failed.
不写群消息/不写 inbound_events/不占用户计费额度.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, cast

from agent_core.llm import ChatCompletionMessageParam, LlmClient

from rag_server.db.models import AgentEvalCase, AgentEvalDataset, AgentEvalRun
from rag_server.modules.agents.prompts import build_messages
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.evals.checks import (
    JUDGE_DIMENSIONS,
    aggregate_results,
    compute_case_score,
    evaluate_checks,
    match_retrieval,
)
from rag_server.modules.evals.judge import LlmJudge
from rag_server.modules.evals.repository import EvalRepository
from rag_server.modules.evals.sandbox import SandboxRetriever
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.retriever import KnowledgeRetriever, RetrievedChunk
from rag_server.modules.knowledge.store import KnowledgeChunkStore
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.evals.runner")

# 评测合成消息里的固定发送者:1=提问者,2=Agent(bot).build_messages 会匿名成「提问者」「群助手(你)」.
_EVAL_ASKER_ID = 1
_EVAL_BOT_ID = 2


def _chunk_to_dict(chunk: RetrievedChunk) -> dict[str, Any]:
    return {
        "chunk_id": chunk.chunk_id,
        "chunk_index": chunk.chunk_index,
        "title": chunk.title,
        "content": chunk.content,
        "score": round(float(chunk.score), 4),
        "source_type": chunk.source_type,
        "source_id": chunk.source_id,
    }


def _history_messages(history: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for item in history or []:
        role = str(item.get("role") or "user")
        sender_id = _EVAL_BOT_ID if role in ("assistant", "bot") else _EVAL_ASKER_ID
        content = str(item.get("content") or "").strip()
        if content:
            messages.append({"senderId": sender_id, "content": content, "type": "text"})
    return messages


async def _build_messages_for_case(
    *,
    case_question: str,
    history: list[dict[str, Any]] | None,
    instructions: str,
    chunks: list[RetrievedChunk],
    settings: Settings,
) -> list[dict[str, str]]:
    messages = _history_messages(history)
    messages.append({"senderId": _EVAL_ASKER_ID, "content": case_question, "type": "text"})
    return build_messages(
        messages,
        asker_id=_EVAL_ASKER_ID,
        instructions=instructions,
        knowledge=chunks,
        max_chars=settings.group_agent_context_max_chars,
        knowledge_max_chars=settings.group_agent_knowledge_max_chars,
        bot_id=_EVAL_BOT_ID,
        group_name="评测群",
        member_names={_EVAL_ASKER_ID: "提问者", _EVAL_BOT_ID: "群助手"},
    )


class AgentEvalRunner:
    def __init__(
        self,
        *,
        repo: EvalRepository | Any,
        agent_repo: AgentRepository | Any,
        llm: LlmClient | Any,
        settings: Settings,
        knowledge_store: KnowledgeChunkStore | Any | None = None,
        knowledge_repo: KnowledgeBaseRepository | Any | None = None,
        judge_llm: LlmClient | Any | None = None,
    ) -> None:
        self._repo = repo
        self._agent_repo = agent_repo
        self._llm = llm
        self._settings = settings
        self._knowledge_store = knowledge_store
        self._knowledge_repo = knowledge_repo
        self._judge_llm = judge_llm or llm
        self._judge = LlmJudge(self._judge_llm)

    async def _prepare_target(
        self, run: AgentEvalRun, dataset: AgentEvalDataset
    ) -> tuple[str, Any]:
        """返回 (instructions, retrieve_fn);sandbox 用 fixture, agent 用真实 Agent+Milvus."""
        if run.target_type == "sandbox":
            sandbox = SandboxRetriever(
                llm=self._llm, settings=self._settings, fixture=dataset.fixture or {}
            )
            count = await sandbox.build_index()
            if count == 0:
                raise RuntimeError("沙盒评测集缺少知识 fixture")

            async def _retrieve_sandbox(question: str) -> list[RetrievedChunk]:
                return await sandbox.retrieve(question, self._settings.rag_top_k)

            return sandbox.instructions, _retrieve_sandbox
        if self._knowledge_store is None or self._knowledge_repo is None:
            raise RuntimeError("真实 Agent 评测缺少知识库检索依赖")
        agent_id = int(run.target_agent_id or 0)
        agent = await self._agent_repo.get_agent(agent_id)
        if agent is None or agent.status == "deleted":
            raise RuntimeError(f"目标 Agent 不存在或已删除: {agent_id}")
        retriever = KnowledgeRetriever(
            repo=self._knowledge_repo, llm=self._llm, store=self._knowledge_store
        )

        async def _retrieve_agent(question: str) -> list[RetrievedChunk]:
            return await retriever.retrieve_for_agent(
                agent_id, int(agent.owner_user_id), question, self._settings.rag_top_k
            )

        return str(agent.instructions or ""), _retrieve_agent

    async def _run_one(
        self,
        *,
        run: AgentEvalRun,
        case: AgentEvalCase,
        trial_index: int,
        instructions: str,
        retrieve_fn: Any,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        answer = ""
        contexts: list[dict[str, Any]] = []
        checks_results: list[dict[str, Any]] = []
        judge_scores: dict[str, Any] = {"enabled": bool(case.judge_enabled)}
        metrics: dict[str, Any] = {"judge_enabled": bool(case.judge_enabled)}
        error_msg: str | None = None
        passed = False
        score = 0.0
        try:
            retrieval_start = time.perf_counter()
            retrieval_error: str | None = None
            try:
                chunks: list[RetrievedChunk] = await retrieve_fn(case.question)
            except Exception as exc:
                chunks = []
                retrieval_error = f"{exc.__class__.__name__}: {exc}"[:300]
            retrieval_latency = max(0, int((time.perf_counter() - retrieval_start) * 1000))

            messages = await _build_messages_for_case(
                case_question=str(case.question),
                history=list(case.history or []),
                instructions=instructions,
                chunks=chunks,
                settings=self._settings,
            )
            chat = await self._llm.chat_with_usage(
                cast(list[ChatCompletionMessageParam], messages),
                temperature=getattr(self._settings, "eval_answer_temperature", 0.0),
            )
            answer = str(chat.content or "").strip()
            latency_ms = max(0, int((time.perf_counter() - started) * 1000))
            contexts = [_chunk_to_dict(c) for c in chunks]

            checks_results, rule_rate = evaluate_checks(list(case.checks or []), answer)
            deterministic_passed = all(item["passed"] for item in checks_results)
            contexts_text = "\n".join(
                f"{item.get('title') or ''}\n{item.get('content') or ''}" for item in contexts
            )
            retrieval_hit = match_retrieval(list(case.retrieval_keywords or []), contexts_text)

            judge_error = False
            judge_avg: float | None = None
            if case.judge_enabled:
                try:
                    judged = await self._judge.judge(
                        question=str(case.question),
                        history=list(case.history or []),
                        instructions=instructions,
                        expected_answer=str(case.expected_answer or ""),
                        contexts=contexts,
                        answer=answer,
                    )
                    judge_scores = {**judged, "enabled": True}
                    judge_avg = sum(float(judged[d]) for d in JUDGE_DIMENSIONS) / len(
                        JUDGE_DIMENSIONS
                    )
                except Exception as exc:
                    judge_error = True
                    judge_scores = {"enabled": True, "error": True, "reason": str(exc)[:300]}

            judge_ok = True
            if case.judge_enabled:
                judge_ok = (
                    not judge_error
                    and all(judge_scores.get(dim) == 1 for dim in JUDGE_DIMENSIONS)
                )
            passed = deterministic_passed and judge_ok
            score = compute_case_score(rule_rate, judge_avg, bool(case.judge_enabled))
            metrics.update(
                {
                    "deterministic_passed": deterministic_passed,
                    "rule_pass_rate": round(rule_rate, 4),
                    "retrieval_hit": retrieval_hit,
                    "retrieval_latency_ms": retrieval_latency,
                    "generation_latency_ms": int(getattr(chat, "latency_ms", 0) or 0),
                    "latency_ms": latency_ms,
                    "prompt_tokens": int(getattr(chat, "prompt_tokens", 0) or 0),
                    "completion_tokens": int(getattr(chat, "completion_tokens", 0) or 0),
                    "total_tokens": int(getattr(chat, "prompt_tokens", 0) or 0)
                    + int(getattr(chat, "completion_tokens", 0) or 0),
                    "answer_chars": len(answer),
                    "judge_error": judge_error,
                    "retrieval_error": retrieval_error,
                }
            )
        except Exception as exc:
            error_msg = f"{exc.__class__.__name__}: {exc}"[:500]
            logger.warning("评测用例执行异常 case=%s err=%s", case.case_key, error_msg)
            metrics.update(
                {
                    "deterministic_passed": False,
                    "rule_pass_rate": 0.0,
                    "retrieval_hit": None,
                    "latency_ms": max(0, int((time.perf_counter() - started) * 1000)),
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "judge_error": False,
                }
            )
            passed = False
            score = 0.0

        values: dict[str, Any] = {
            "run_id": int(run.id),
            "case_id": int(case.id),
            "case_key": str(case.case_key),
            "case_name": str(case.name),
            "category": str(case.category),
            "order_index": int(case.order_index),
            "question": str(case.question),
            "trial_index": int(trial_index),
            "passed": bool(passed),
            "score": float(score),
            "answer": answer,
            "retrieved_contexts": contexts,
            "deterministic_checks": checks_results,
            "judge_scores": judge_scores,
            "metrics": metrics,
            "error_msg": error_msg,
        }
        await self._repo.insert_result(**values)
        await self._repo.increment_progress(int(run.id))
        return values

    # 【RAG-56】执行一次评测 run:claim 幂等闸 → 准备目标 → 并发跑全部 case/trial → 聚合指标落库.
    #
    # 【执行流程】先 claim_run 把 queued 原子改为 running(重复消费拿不到直接返回);加载数据集与用例;
    # 准备检索器(sandbox 建内存索引 / agent 用真实 Milvus+PG);按 casextrial 生成任务,用
    # eval_case_concurrency 信号量限并发,逐题结果落库并推进度;全部完成后聚合指标写 metrics_json
    # 置 completed;任何外层异常置 failed 并记录 error_msg,不让 worker 崩溃.
    async def run(self, run_id: int) -> None:
        run = await self._repo.claim_run(run_id)
        if run is None:
            logger.info("评测 run 已被领取或不存在,跳过 run=%s", run_id)
            return
        try:
            dataset = (
                await self._repo.get_dataset(int(run.dataset_id))
                if run.dataset_id is not None
                else None
            )
            if dataset is None:
                raise RuntimeError(f"评测集不存在: {run.dataset_id}")
            cases = await self._repo.list_cases(int(dataset.id))
            if not cases:
                raise RuntimeError("评测集没有可用用例")
            instructions, retrieve_fn = await self._prepare_target(run, dataset)

            semaphore = asyncio.Semaphore(max(1, int(self._settings.eval_case_concurrency)))
            tasks: list[asyncio.Task[dict[str, Any]]] = []

            async def _guarded(case: AgentEvalCase, trial_index: int) -> dict[str, Any]:
                async with semaphore:
                    return await self._run_one(
                        run=run,
                        case=case,
                        trial_index=trial_index,
                        instructions=instructions,
                        retrieve_fn=retrieve_fn,
                    )

            for trial_index in range(1, int(run.trials or 1) + 1):
                for case in cases:
                    tasks.append(asyncio.create_task(_guarded(case, trial_index)))
            raw_results = await asyncio.gather(*tasks)
            metrics = aggregate_results(raw_results)
            metrics.update(
                {
                    "answer_model": str(getattr(self._llm, "chat_model", "unknown")),
                    "judge_model": self._judge.model,
                    "dataset_version": run.dataset_version,
                    "target_type": run.target_type,
                    "target_agent_id": run.target_agent_id,
                    "target_agent_name": run.target_agent_name,
                    "trials": int(run.trials or 1),
                    "concurrency": int(self._settings.eval_case_concurrency),
                }
            )
            await self._repo.finish_run(run_id, metrics)
            logger.info(
                "评测完成 run=%s cases=%s trials=%s pass_rate=%s overall=%s",
                run_id,
                metrics.get("total_cases"),
                metrics.get("total_trials"),
                metrics.get("pass_rate"),
                metrics.get("overall_score"),
            )
        except Exception as exc:
            logger.exception("评测运行失败 run=%s", run_id)
            await self._repo.mark_run_failed(run_id, f"{exc.__class__.__name__}: {exc}")
