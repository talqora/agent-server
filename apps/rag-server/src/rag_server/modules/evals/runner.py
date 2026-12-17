"""Agent 评测执行器:在 worker 中异步跑完一个评测 run.

执行流程:
- claim run(queued→running,防重复消费) → 加载数据集/用例/可选 corpus;
- 准备目标:沙盒 corpus/fixture 检索 / 真实 Agent 的 instructions + Milvus 检索;
- 每题按唯一判定选择模式:
  ① case 带 retrieved_contexts → fixed-context(跳过检索,直接用给定上下文);
  ② 否则走 retrieve_fn(corpus / fixture / 真实 Agent 检索);
- task=retrieval: 只算检索指标,不调用 LLM/规则/裁判, passed=hit@pass_k, score=nDCG@pass_k;
- task=rag: 检索→检索指标→复用生产 prompt 组装(build_messages)→LLM→
  规则 checks + 关键词诊断 + 独立/同源裁判 → 落 result + 进度 +1;
- 检索失败显式记 retrieval_error 并判失败,不再吞掉异常当空上下文;
- 全部结束后聚合指标写 metrics_json 并置 completed;异常置 failed.
不写群消息/不写 inbound_events/不占用户计费额度.
"""

from __future__ import annotations

import asyncio
import hashlib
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
from rag_server.modules.evals.dataset_loader import DEFAULT_K_VALUES, DEFAULT_PASS_K
from rag_server.modules.evals.judge import JUDGE_SYSTEM_PROMPT, LlmJudge
from rag_server.modules.evals.repository import EvalRepository
from rag_server.modules.evals.retrieval_metrics import compute_retrieval_metrics
from rag_server.modules.evals.sandbox import SandboxRetriever
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.retriever import KnowledgeRetriever, RetrievedChunk
from rag_server.modules.knowledge.store import KnowledgeChunkStore
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.evals.runner")

# 评测合成消息里的固定发送者:1=提问者,2=Agent(bot).build_messages 会匿名成「提问者」「群助手(你)」.
_EVAL_ASKER_ID = 1
_EVAL_BOT_ID = 2

_CASE_SNAPSHOT_KEYS: tuple[str, ...] = (
    "case_key",
    "name",
    "category",
    "difficulty",
    "question",
    "history",
    "expected_answer",
    "accepted_answers",
    "checks",
    "retrieval_keywords",
    "judge_enabled",
    "weight",
    "split",
    "relevant_doc_ids",
    "relevant_doc_scores",
    "reference_contexts",
    "retrieved_contexts",
)


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if name == "metadata":
        # ORM 模型属性名为 meta(SQLAlchemy Base.metadata 是类属性,需避免误取)
        meta = getattr(obj, "meta", None)
        if isinstance(meta, dict):
            return meta or default
        value = getattr(obj, "metadata", None)
        return value if isinstance(value, dict) and value else default
    if hasattr(obj, name):
        value = getattr(obj, name)
        return default if value is None else value
    return default


def _judge_prompt_hash() -> str:
    return hashlib.sha256(JUDGE_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:16]


def _chunk_to_dict(chunk: RetrievedChunk, rank: int) -> dict[str, Any]:
    return {
        "chunk_id": chunk.chunk_id,
        "chunk_index": chunk.chunk_index,
        "title": chunk.title,
        "content": chunk.content,
        "score": round(float(chunk.score), 4),
        "source_type": chunk.source_type,
        "source_id": chunk.source_id,
        "kb_id": chunk.kb_id,
        "kb_name": chunk.kb_name,
        "doc_id": chunk.doc_id,
        "context_id": chunk.context_id,
        "rank": rank,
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


def _normalize_fixed_contexts(
    raw_contexts: list[Any] | None,
    corpus_lookup: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """把 case.retrieved_contexts 规范为与检索结果同构的 dict 列表(固定上下文模式)."""
    normalized: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_contexts or []):
        if not isinstance(raw, dict):
            continue
        doc_id = str(raw.get("doc_id") or "").strip()
        context_id = str(raw.get("context_id") or "").strip()
        title = str(raw.get("title") or "")
        content = str(raw.get("content") or "")
        if doc_id in corpus_lookup:
            doc = corpus_lookup[doc_id]
            if not title:
                title = str(doc.get("title") or "")
            if not content:
                content = str(doc.get("text") or "")
        score = raw.get("score")
        normalized.append(
            {
                "chunk_id": raw.get("chunk_id") if isinstance(raw.get("chunk_id"), int) else idx + 1,
                "chunk_index": idx,
                "title": title,
                "content": content,
                "score": round(float(score), 4) if isinstance(score, (int, float)) else None,
                "source_type": "fixed",
                "source_id": 0,
                "kb_id": 0,
                "kb_name": "fixed_context",
                "doc_id": doc_id,
                "context_id": context_id,
                "rank": idx + 1,
                "metadata": dict(raw.get("metadata") or {}),
            }
        )
    return normalized


def _contexts_to_chunks(contexts: list[dict[str, Any]]) -> list[RetrievedChunk]:
    chunks: list[RetrievedChunk] = []
    for idx, ctx in enumerate(contexts):
        chunk_id = ctx.get("chunk_id")
        chunks.append(
            RetrievedChunk(
                chunk_id=chunk_id if isinstance(chunk_id, int) else idx + 1,
                chunk_index=idx,
                content=str(ctx.get("content") or ""),
                score=float(ctx.get("score") or 0.0),
                source_type=str(ctx.get("source_type") or "fixed"),
                source_id=int(ctx.get("source_id") or 0),
                title=str(ctx.get("title") or ""),
                kb_id=int(ctx.get("kb_id") or 0),
                kb_name=str(ctx.get("kb_name") or ""),
                doc_id=str(ctx.get("doc_id") or ""),
                context_id=str(ctx.get("context_id") or ""),
            )
        )
    return chunks


def _case_snapshot(case: Any) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}
    for key in _CASE_SNAPSHOT_KEYS:
        value = _field(case, key, None)
        if key in {
            "accepted_answers",
            "checks",
            "retrieval_keywords",
            "reference_contexts",
            "relevant_doc_ids",
        }:
            snapshot[key] = value or []
        elif key == "relevant_doc_scores":
            snapshot[key] = value or {}
        elif key == "history":
            snapshot[key] = value or []
        else:
            snapshot[key] = value
    metadata = _field(case, "metadata", None)
    snapshot["metadata"] = metadata or {}
    return snapshot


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
        self, run: AgentEvalRun, dataset: AgentEvalDataset, cases: list[Any] | None = None
    ) -> tuple[str, Any, dict[str, dict[str, Any]]]:
        """返回 (instructions, retrieve_fn, corpus_lookup)."""
        fixture = dataset.fixture or {}
        corpus_lookup: dict[str, dict[str, Any]] = {}
        loader = getattr(self._repo, "list_corpus", None)
        has_corpus = bool(
            fixture.get("corpus_hash") or getattr(dataset, "corpus_hash", None)
        )
        if has_corpus and callable(loader):
            docs = await loader(int(dataset.id))
            corpus_lookup = {str(doc["id"]): doc for doc in docs if isinstance(doc, dict)}

        if run.target_type == "sandbox":
            task = str(getattr(dataset, "task", "rag") or "rag")
            all_fixed = bool(cases) and all(
                getattr(case, "retrieved_contexts", None) is not None for case in (cases or [])
            )
            if all_fixed:
                async def _retrieve_none(question: str) -> list[RetrievedChunk]:
                    return []

                return str(fixture.get("instructions") or ""), _retrieve_none, corpus_lookup
            retrieval_cfg = dict(fixture.get("retrieval") or {})
            if task == "retrieval":
                ks = [
                    int(k)
                    for k in (retrieval_cfg.get("k_values") or list(DEFAULT_K_VALUES))
                    if int(k) > 0
                ]
                retrieve_k = max([self._settings.rag_top_k, *ks])
            else:
                retrieve_k = self._settings.rag_top_k
            sandbox = SandboxRetriever(
                llm=self._llm,
                settings=self._settings,
                fixture=fixture,
                corpus=list(corpus_lookup.values()) or None,
            )
            count = await sandbox.build_index()
            if count == 0 and task == "retrieval":
                raise RuntimeError("检索评测集缺少 corpus 知识")

            async def _retrieve_sandbox(question: str) -> list[RetrievedChunk]:
                return await sandbox.retrieve(question, retrieve_k)

            return sandbox.instructions, _retrieve_sandbox, corpus_lookup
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

        _ = corpus_lookup
        return str(agent.instructions or ""), _retrieve_agent, corpus_lookup

    async def _run_one(
        self,
        *,
        run: AgentEvalRun,
        case: AgentEvalCase,
        trial_index: int,
        instructions: str,
        retrieve_fn: Any,
        task: str = "rag",
        k_values: list[int] | None = None,
        pass_k: int = DEFAULT_PASS_K,
        corpus_lookup: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        snapshot = _case_snapshot(case)
        case_metadata = dict(snapshot.get("metadata") or {})
        fixed_raw = snapshot.get("retrieved_contexts")
        fixed_mode = fixed_raw is not None
        reference_contexts = list(snapshot.get("reference_contexts") or [])
        relevant_doc_ids = list(snapshot.get("relevant_doc_ids") or [])
        relevant_doc_scores = dict(snapshot.get("relevant_doc_scores") or {})
        judge_enabled = bool(snapshot.get("judge_enabled", True)) and task == "rag"
        ks = sorted({int(k) for k in (k_values or []) if int(k) > 0} | {int(pass_k)})
        expected_answer = str(snapshot.get("expected_answer") or "")
        accepted_answers = [str(v) for v in (snapshot.get("accepted_answers") or []) if str(v).strip()]
        retrieval_keywords = list(snapshot.get("retrieval_keywords") or [])
        history = list(snapshot.get("history") or [])
        question = str(snapshot.get("question") or "")

        answer = ""
        contexts: list[dict[str, Any]] = []
        checks_results: list[dict[str, Any]] = []
        judge_scores: dict[str, Any] = {"enabled": judge_enabled}
        metrics: dict[str, Any] = {
            "judge_enabled": judge_enabled,
            "task": task,
            "fixed_context": fixed_mode,
            "pass_k": int(pass_k),
            "k_values": ks,
        }
        error_msg: str | None = None
        passed = False
        score = 0.0

        try:
            retrieval_start = time.perf_counter()
            retrieval_error: str | None = None
            retrieval_failed = False
            if fixed_mode:
                contexts = _normalize_fixed_contexts(
                    cast(list[Any], fixed_raw), corpus_lookup or {}
                )
            else:
                try:
                    chunks: list[RetrievedChunk] = await retrieve_fn(question)
                    contexts = [_chunk_to_dict(chunk, idx + 1) for idx, chunk in enumerate(chunks)]
                except Exception as exc:
                    retrieval_error = f"{exc.__class__.__name__}: {exc}"[:300]
                    retrieval_failed = True
                    contexts = []
            retrieval_latency = max(0, int((time.perf_counter() - retrieval_start) * 1000))

            contexts_text = "\n".join(
                f"{item.get('title') or ''}\n{item.get('content') or ''}" for item in contexts
            )
            retrieval_hit = match_retrieval(retrieval_keywords, contexts_text)
            retrieval_metrics = compute_retrieval_metrics(
                retrieved_contexts=contexts,
                relevant_doc_ids=relevant_doc_ids,
                relevant_doc_scores=relevant_doc_scores,
                reference_contexts=reference_contexts,
                k_values=ks,
            )
            metrics["retrieval_latency_ms"] = retrieval_latency
            metrics["retrieval_hit"] = retrieval_hit
            metrics["retrieval_metrics"] = retrieval_metrics
            metrics["retrieval_mode"] = (
                "fixed" if fixed_mode else ("agent" if run.target_type == "agent" else "sandbox")
            )

            if retrieval_failed:
                error_msg = f"检索失败: {retrieval_error}"
                metrics.update(
                    {
                        "judge_enabled": False,
                        "deterministic_passed": False,
                        "rule_pass_rate": 0.0,
                        "retrieval_hit": None,
                        "retrieval_error": retrieval_error,
                        "error_type": "retrieval",
                        "generation_latency_ms": 0,
                        "latency_ms": retrieval_latency,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "judge_latency_ms": 0,
                        "total_latency_ms": retrieval_latency,
                        "judge_prompt_tokens": 0,
                        "judge_completion_tokens": 0,
                        "judge_tokens": 0,
                        "eval_total_tokens": 0,
                        "judge_error": False,
                        "answer_chars": 0,
                    }
                )
                judge_scores = {"enabled": False, "reason": "retrieval_error"}
                passed = False
                score = 0.0
            elif task == "retrieval":
                pass_hit = bool((retrieval_metrics.get("hit") or {}).get(str(pass_k)))
                pass_ndcg = float((retrieval_metrics.get("ndcg") or {}).get(str(pass_k)) or 0.0)
                passed = pass_hit
                score = round(pass_ndcg, 4)
                checks_results = []
                judge_scores = {"enabled": False}
                metrics.update(
                    {
                        "deterministic_passed": passed,
                        "rule_pass_rate": 1.0 if passed else 0.0,
                        "retrieval_error": None,
                        "generation_latency_ms": 0,
                        "latency_ms": retrieval_latency,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "judge_latency_ms": 0,
                        "total_latency_ms": retrieval_latency,
                        "judge_prompt_tokens": 0,
                        "judge_completion_tokens": 0,
                        "judge_tokens": 0,
                        "eval_total_tokens": 0,
                        "judge_error": False,
                        "answer_chars": 0,
                    }
                )
            else:
                prompt_chunks = _contexts_to_chunks(contexts)
                messages = await _build_messages_for_case(
                    case_question=question,
                    history=history,
                    instructions=instructions,
                    chunks=prompt_chunks,
                    settings=self._settings,
                )
                chat = await self._llm.chat_with_usage(
                    cast(list[ChatCompletionMessageParam], messages),
                    temperature=getattr(self._settings, "eval_answer_temperature", 0.0),
                )
                answer = str(chat.content or "").strip()
                latency_ms = max(0, int((time.perf_counter() - started) * 1000))

                checks_results, rule_rate = evaluate_checks(
                    list(snapshot.get("checks") or []), answer
                )
                deterministic_passed = all(item["passed"] for item in checks_results)

                judge_error = False
                judge_avg: float | None = None
                judge_latency_ms = 0
                judge_prompt_tokens = 0
                judge_completion_tokens = 0
                if judge_enabled:
                    expected_for_judge = expected_answer
                    if accepted_answers:
                        expected_for_judge = (
                            f"{expected_for_judge}\n其他可接受答案: " + " | ".join(accepted_answers)
                        )
                    try:
                        judged = await self._judge.judge(
                            question=question,
                            history=history,
                            instructions=instructions,
                            expected_answer=expected_for_judge,
                            contexts=contexts,
                            answer=answer,
                        )
                        judge_scores = {**judged, "enabled": True}
                        judge_avg = sum(float(judged[d]) for d in JUDGE_DIMENSIONS) / len(
                            JUDGE_DIMENSIONS
                        )
                        judge_latency_ms = int(judged.get("judge_latency_ms") or 0)
                        judge_prompt_tokens = int(judged.get("prompt_tokens") or 0)
                        judge_completion_tokens = int(judged.get("completion_tokens") or 0)
                    except Exception as exc:
                        judge_error = True
                        judge_scores = {
                            "enabled": True,
                            "error": True,
                            "reason": str(exc)[:300],
                        }

                judge_ok = True
                if judge_enabled:
                    judge_ok = (
                        not judge_error
                        and all(judge_scores.get(dim) == 1 for dim in JUDGE_DIMENSIONS)
                    )
                passed = deterministic_passed and judge_ok
                score = compute_case_score(rule_rate, judge_avg, judge_enabled)
                answer_tokens = int(getattr(chat, "prompt_tokens", 0) or 0) + int(
                    getattr(chat, "completion_tokens", 0) or 0
                )
                judge_tokens = judge_prompt_tokens + judge_completion_tokens
                metrics.update(
                    {
                        "deterministic_passed": deterministic_passed,
                        "rule_pass_rate": round(rule_rate, 4),
                        "retrieval_error": None,
                        "generation_latency_ms": int(getattr(chat, "latency_ms", 0) or 0),
                        "latency_ms": latency_ms,
                        "prompt_tokens": int(getattr(chat, "prompt_tokens", 0) or 0),
                        "completion_tokens": int(getattr(chat, "completion_tokens", 0) or 0),
                        "total_tokens": answer_tokens,
                        "judge_latency_ms": judge_latency_ms,
                        "total_latency_ms": latency_ms + judge_latency_ms,
                        "judge_prompt_tokens": judge_prompt_tokens,
                        "judge_completion_tokens": judge_completion_tokens,
                        "judge_tokens": judge_tokens,
                        "eval_total_tokens": answer_tokens + judge_tokens,
                        "answer_chars": len(answer),
                        "judge_error": judge_error,
                    }
                )
                if accepted_answers:
                    metrics["case_meta"] = {
                        **case_metadata,
                        "accepted_answers_count": len(accepted_answers),
                    }
        except Exception as exc:
            error_msg = f"{exc.__class__.__name__}: {exc}"[:500]
            logger.warning("评测用例执行异常 case=%s err=%s", getattr(case, "case_key", "?"), error_msg)
            metrics.update(
                {
                    "deterministic_passed": False,
                    "rule_pass_rate": 0.0,
                    "retrieval_hit": None,
                    "latency_ms": max(0, int((time.perf_counter() - started) * 1000)),
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "judge_prompt_tokens": 0,
                    "judge_completion_tokens": 0,
                    "judge_tokens": 0,
                    "eval_total_tokens": 0,
                    "judge_error": False,
                }
            )
            judge_scores = {"enabled": False}
            passed = False
            score = 0.0

        values: dict[str, Any] = {
            "run_id": int(run.id),
            "case_id": int(getattr(case, "id", 0) or 0) or None,
            "case_key": str(snapshot.get("case_key") or ""),
            "case_name": str(snapshot.get("name") or ""),
            "category": str(snapshot.get("category") or ""),
            "order_index": int(getattr(case, "order_index", 0) or 0),
            "question": question,
            "trial_index": int(trial_index),
            "passed": bool(passed),
            "score": float(score),
            "answer": answer,
            "retrieved_contexts": contexts,
            "deterministic_checks": checks_results,
            "judge_scores": judge_scores,
            "metrics": metrics,
            "case_snapshot": snapshot,
            "error_msg": error_msg,
        }
        await self._repo.insert_result(**values)
        await self._repo.increment_progress(int(run.id))
        return values

    # 【RAG-56】执行一次评测 run:claim 幂等闸 → 准备目标 → 并发跑全部 case/trial → 聚合指标落库.
    #
    # 【执行流程】先 claim_run 把 queued 原子改为 running(重复消费拿不到直接返回);加载数据集与用例;
    # 准备检索器(sandbox corpus/fixture / agent 真实 Milvus+PG);按 case*trial 生成任务,用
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
            task = str(getattr(dataset, "task", "rag") or "rag")
            fixture = dataset.fixture or {}
            retrieval_cfg = dict(fixture.get("retrieval") or {})
            k_values = [
                int(k)
                for k in (retrieval_cfg.get("k_values") or list(DEFAULT_K_VALUES))
                if int(k) > 0
            ]
            pass_k = int(retrieval_cfg.get("pass_k") or DEFAULT_PASS_K)
            instructions, retrieve_fn, corpus_lookup = await self._prepare_target(run, dataset, cases)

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
                        task=task,
                        k_values=k_values,
                        pass_k=pass_k,
                        corpus_lookup=corpus_lookup,
                    )

            for trial_index in range(1, int(run.trials or 1) + 1):
                for case in cases:
                    tasks.append(asyncio.create_task(_guarded(case, trial_index)))
            raw_results = await asyncio.gather(*tasks)
            metrics = aggregate_results(raw_results)
            answer_model = str(getattr(self._llm, "chat_model", "unknown"))
            judge_model = self._judge.model
            judge_independent = bool(
                self._judge_llm is not self._llm and judge_model != answer_model
            )
            effective_top_k = (
                max([self._settings.rag_top_k, *k_values]) if task == "retrieval" else self._settings.rag_top_k
            )
            metrics.update(
                {
                    "answer_model": answer_model,
                    "judge_model": judge_model,
                    "judge_independent": judge_independent,
                    "judge_prompt_hash": _judge_prompt_hash(),
                    "dataset_version": run.dataset_version,
                    "dataset_seed_hash": fixture.get("seed_hash"),
                    "dataset_schema_version": str(getattr(dataset, "schema_version", "1.0")),
                    "dataset_task": task,
                    "target_type": run.target_type,
                    "target_agent_id": run.target_agent_id,
                    "target_agent_name": run.target_agent_name,
                    "trials": int(run.trials or 1),
                    "concurrency": int(self._settings.eval_case_concurrency),
                    "retrieval_config": {"k_values": k_values, "pass_k": pass_k, "top_k": effective_top_k},
                    "answer_temperature": float(getattr(self._settings, "eval_answer_temperature", 0.0)),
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
