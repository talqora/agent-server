"""评测平台业务服务:数据集自动同步/seed、数据集/用例查询、目标列表、创建运行、运行详情.

写操作只做校验/落库/入队;真正的 LLM/检索评测在 rag-worker 的 agent_eval 后台任务里执行.
数据集资产统一来自 `eval_datasets/` 目录: 内置回归集(唯一 builtin:true) + 外部/能力集(schema 2.0).
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from typing import Any, Protocol

from agent_core.queue import RUN_JOB_KIND_AGENT_EVAL, RunJob
from sqlalchemy.exc import IntegrityError

from rag_server.db.models import (
    AgentEvalCase,
    AgentEvalDataset,
    AgentEvalResult,
    AgentEvalRun,
)
from rag_server.errors import BadRequestError, ConflictError, NotFoundError
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.evals.dataset_loader import (
    DEFAULT_K_VALUES,
    DEFAULT_PASS_K,
    load_builtin_dataset,
    load_datasets,
)
from rag_server.modules.evals.repository import EvalRepository
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.evals.service")


class EvalProducer(Protocol):
    async def send(self, job: RunJob) -> None: ...


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _seed_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        {
            "slug": payload["slug"],
            "version": payload["version"],
            "schema_version": payload.get("schema_version", "1.0"),
            "task": payload.get("task", "rag"),
            "retrieval": payload.get("retrieval") or {},
            "fixture": payload["fixture"],
            "corpus": payload.get("corpus") or [],
            "cases": payload["cases"],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _corpus_hash(corpus: list[dict[str, Any]]) -> str | None:
    if not corpus:
        return None
    canonical = json.dumps(corpus, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def _case_attr(case: Any, name: str, default: Any = None) -> Any:
    if name == "metadata":
        # ORM 模型属性名为 meta(SQLAlchemy Base.metadata 是类属性,不能用 hasattr 判断)
        meta = getattr(case, "meta", None)
        if isinstance(meta, dict):
            return meta or default
        value = getattr(case, "metadata", None)
        return value if isinstance(value, dict) and value else default
    if hasattr(case, name):
        value = getattr(case, name)
        return default if value is None else value
    return default


def case_out(case: AgentEvalCase) -> dict[str, Any]:
    fixed_contexts = _case_attr(case, "retrieved_contexts", None)
    reference_contexts = _case_attr(case, "reference_contexts", []) or []
    return {
        "id": int(case.id),
        "caseKey": str(case.case_key),
        "name": str(case.name),
        "category": str(case.category),
        "difficulty": str(case.difficulty),
        "question": str(case.question),
        "history": list(case.history or []),
        "expectedAnswer": str(case.expected_answer or ""),
        "acceptedAnswers": list(_case_attr(case, "accepted_answers", []) or []),
        "checks": list(case.checks or []),
        "retrievalKeywords": list(case.retrieval_keywords or []),
        "judgeEnabled": bool(case.judge_enabled),
        "weight": float(case.weight or 1.0),
        "split": str(_case_attr(case, "split", "test") or "test"),
        "relevantDocIds": list(_case_attr(case, "relevant_doc_ids", []) or []),
        "relevantDocScores": dict(_case_attr(case, "relevant_doc_scores", {}) or {}),
        "referenceContextCount": len(reference_contexts),
        "retrievedContextCount": len(fixed_contexts) if fixed_contexts is not None else None,
        "hasFixedContexts": fixed_contexts is not None,
        "metadata": dict(_case_attr(case, "metadata", {}) or {}),
        "orderIndex": int(case.order_index),
    }


def dataset_out(dataset: AgentEvalDataset, cases: list[AgentEvalCase]) -> dict[str, Any]:
    categories: dict[str, int] = {}
    for case in cases:
        categories[str(case.category)] = categories.get(str(case.category), 0) + 1
    fixture = dataset.fixture or {}
    knowledge = fixture.get("knowledge") or []
    retrieval_cfg = dict(fixture.get("retrieval") or {})
    k_values = sorted(
        {int(k) for k in (retrieval_cfg.get("k_values") or DEFAULT_K_VALUES) if int(k) > 0}
        | {int(retrieval_cfg.get("pass_k") or DEFAULT_PASS_K)}
    )
    return {
        "id": int(dataset.id),
        "slug": str(dataset.slug),
        "name": str(dataset.name),
        "description": str(dataset.description or ""),
        "version": str(dataset.version),
        "schemaVersion": str(getattr(dataset, "schema_version", "1.0") or "1.0"),
        "status": str(getattr(dataset, "status", "regression") or "regression"),
        "language": str(getattr(dataset, "language", "zh-CN") or "zh-CN"),
        "license": str(getattr(dataset, "license", "internal-use") or "internal-use"),
        "task": str(getattr(dataset, "task", "rag") or "rag"),
        "isBuiltin": bool(dataset.is_builtin),
        "caseCount": len(cases),
        "categories": categories,
        "corpusCount": int(fixture.get("corpus_count") or 0),
        "hasCorpus": bool(fixture.get("corpus_hash")),
        "retrievalConfig": {
            "kValues": k_values,
            "passK": int(retrieval_cfg.get("pass_k") or DEFAULT_PASS_K),
        },
        "fixture": {
            "instructions": str(fixture.get("instructions") or ""),
            "knowledgeCount": len(knowledge),
            "knowledgeTitles": [
                str(item.get("title") or "") for item in knowledge if isinstance(item, dict)
            ],
            "guardMarker": str(fixture.get("guard_marker") or ""),
        },
        "createdAt": _iso(getattr(dataset, "created_at", None)),
        "updatedAt": _iso(getattr(dataset, "updated_at", None)),
    }


def run_out(run: AgentEvalRun) -> dict[str, Any]:
    total = int(run.total_cases or 0)
    completed = int(run.completed_cases or 0)
    return {
        "id": int(run.id),
        "datasetId": run.dataset_id,
        "datasetName": str(run.dataset_name),
        "datasetVersion": str(run.dataset_version),
        "targetType": str(run.target_type),
        "targetAgentId": run.target_agent_id,
        "targetAgentName": run.target_agent_name or "内置基准沙盒",
        "status": str(run.status),
        "trials": int(run.trials or 1),
        "totalCases": total,
        "completedCases": completed,
        "progress": round(completed / total, 4) if total else 0.0,
        "config": dict(run.config or {}),
        "metrics": dict(run.metrics or {}),
        "errorMsg": run.error_msg,
        "createdAt": _iso(getattr(run, "created_at", None)),
        "startedAt": _iso(getattr(run, "started_at", None)),
        "finishedAt": _iso(getattr(run, "finished_at", None)),
    }


def result_out(row: AgentEvalResult) -> dict[str, Any]:
    raw_snapshot = getattr(row, "case_snapshot", None)
    return {
        "id": int(row.id),
        "caseId": row.case_id,
        "caseKey": str(row.case_key),
        "caseName": str(row.case_name),
        "category": str(row.category),
        "orderIndex": int(row.order_index),
        "question": str(row.question),
        "trialIndex": int(row.trial_index),
        "passed": bool(row.passed),
        "score": round(float(row.score or 0.0), 4),
        "answer": str(row.answer or ""),
        "retrievedContexts": list(row.retrieved_contexts or []),
        "deterministicChecks": list(row.deterministic_checks or []),
        "judgeScores": dict(row.judge_scores or {}),
        "metrics": dict(row.metrics or {}),
        "caseSnapshot": dict(raw_snapshot) if isinstance(raw_snapshot, dict) else None,
        "errorMsg": row.error_msg,
        "createdAt": _iso(row.created_at),
    }


class EvalService:
    def __init__(
        self,
        *,
        repo: EvalRepository | Any,
        agent_repo: AgentRepository | Any,
        settings: Settings,
        producer: EvalProducer | Any | None = None,
    ) -> None:
        self._repo = repo
        self._agent_repo = agent_repo
        self._settings = settings
        self._producer = producer

    async def _seed_payload(self, payload: dict[str, Any]) -> AgentEvalDataset:
        """把单个数据集 payload 幂等 seed 到 DB(dataset + cases + corpus)."""
        slug = str(payload["slug"])
        fixture = dict(payload.get("fixture") or {})
        seed_hash = _seed_hash(payload)
        corpus = list(payload.get("corpus") or [])
        corpus_hash = _corpus_hash(corpus)
        fixture["seed_hash"] = seed_hash
        fixture["retrieval"] = dict(payload.get("retrieval") or {})
        fixture["schema_version"] = payload.get("schema_version", "1.0")
        fixture["task"] = payload.get("task", "rag")
        fixture["status"] = payload.get("status", "regression")
        fixture["language"] = payload.get("language", "zh-CN")
        fixture["license"] = payload.get("license", "internal-use")
        fixture["corpus_hash"] = corpus_hash
        fixture["corpus_count"] = len(corpus)
        fields: dict[str, Any] = {
            "schema_version": payload.get("schema_version", "1.0"),
            "status": payload.get("status", "regression"),
            "language": payload.get("language", "zh-CN"),
            "license": payload.get("license", "internal-use"),
            "task": payload.get("task", "rag"),
            "corpus_hash": corpus_hash,
        }
        replace_corpus = getattr(self._repo, "replace_corpus", None)
        existing = await self._repo.get_dataset_by_slug(slug)
        if existing is None:
            try:
                row = await self._repo.create_dataset(
                    slug=payload["slug"],
                    name=payload["name"],
                    description=payload["description"],
                    version=payload["version"],
                    fixture=fixture,
                    is_builtin=bool(payload.get("builtin", False)),
                    **fields,
                )
            except IntegrityError:
                existing = await self._repo.get_dataset_by_slug(slug)
                if existing is None:
                    raise
                row = existing
            await self._repo.replace_cases(int(row.id), payload["cases"])
            if callable(replace_corpus):
                await replace_corpus(int(row.id), corpus)
            logger.info(
                "评测数据集已写入 slug=%s cases=%s corpus=%s",
                slug,
                len(payload["cases"]),
                len(corpus),
            )
            refreshed = await self._repo.get_dataset(int(row.id))
            return refreshed or row
        if (existing.fixture or {}).get("seed_hash") != seed_hash:
            await self._repo.update_dataset(
                int(existing.id),
                name=payload["name"],
                description=payload["description"],
                version=payload["version"],
                fixture=fixture,
                **fields,
            )
            await self._repo.replace_cases(int(existing.id), payload["cases"])
            if callable(replace_corpus):
                await replace_corpus(int(existing.id), corpus)
            logger.info("评测数据集已更新 slug=%s hash=%s", slug, seed_hash)
            refreshed = await self._repo.get_dataset(int(existing.id))
            return refreshed or existing
        return existing

    # 【RAG-55】确保内置基准数据集存在且为最新版本(按内容 sha256 幂等 seed).
    async def ensure_builtin_dataset(self) -> AgentEvalDataset:
        payload = load_builtin_dataset(self._settings.eval_datasets_dir or None)
        return await self._seed_payload(payload)

    async def sync_datasets(self) -> list[AgentEvalDataset]:
        """同步 eval_datasets/ 下所有合法数据集(内置 + 外部/能力集)."""
        payloads = load_datasets(self._settings.eval_datasets_dir or None, skip_invalid=True)
        rows: list[AgentEvalDataset] = []
        for payload in payloads:
            try:
                rows.append(await self._seed_payload(payload))
            except Exception:
                logger.exception("同步评测数据集失败 slug=%s", payload.get("slug"))
                raise
        if not rows:
            rows.append(await self.ensure_builtin_dataset())
        return rows

    async def list_datasets(self) -> list[dict[str, Any]]:
        await self.sync_datasets()
        datasets = await self._repo.list_datasets()
        out: list[dict[str, Any]] = []
        for dataset in datasets:
            cases = await self._repo.list_cases(int(dataset.id))
            out.append(dataset_out(dataset, cases))
        return out

    async def list_cases(self, dataset_id: int) -> list[dict[str, Any]]:
        await self.sync_datasets()
        dataset = await self._repo.get_dataset(dataset_id)
        if dataset is None:
            raise NotFoundError("评测集不存在")
        cases = await self._repo.list_cases(dataset_id)
        return [case_out(case) for case in cases]

    async def list_agents(self) -> list[dict[str, Any]]:
        return await self._repo.list_agents_for_eval()

    async def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        runs = await self._repo.list_runs(limit)
        return [run_out(run) for run in runs]

    async def get_run_detail(self, run_id: int) -> dict[str, Any]:
        run = await self._repo.get_run(run_id)
        if run is None:
            raise NotFoundError("评测运行不存在")
        results = await self._repo.list_results(run_id)
        return {"run": run_out(run), "results": [result_out(row) for row in results]}

    async def create_run(
        self,
        *,
        dataset_id: int,
        target_type: str,
        target_agent_id: int | None,
        trials: int,
    ) -> dict[str, Any]:
        await self.sync_datasets()
        dataset = await self._repo.get_dataset(dataset_id)
        if dataset is None:
            raise NotFoundError("评测集不存在")
        cases = await self._repo.list_cases(dataset_id)
        if not cases:
            raise BadRequestError("评测集没有可用用例")
        task = str(getattr(dataset, "task", "rag") or "rag")
        fixture = dataset.fixture or {}
        corpus_hash = fixture.get("corpus_hash") or getattr(dataset, "corpus_hash", None)
        has_sandbox_knowledge = bool(fixture.get("knowledge") or corpus_hash)
        has_fixed_contexts = any(
            getattr(case, "retrieved_contexts", None) is not None for case in cases
        )
        if target_type == "sandbox":
            if task == "retrieval" and not corpus_hash:
                raise BadRequestError("检索任务需要 corpus 语料")
            if task == "rag" and not has_sandbox_knowledge and not has_fixed_contexts:
                raise BadRequestError("该评测集没有内置沙盒知识,请改用真实 Agent 模式")
            target_agent_id = None
            target_agent_name = "内置基准沙盒"
        elif target_type == "agent":
            if task == "retrieval":
                raise BadRequestError("检索任务仅支持内置沙盒,不能指定真实 Agent")
            if not target_agent_id or target_agent_id <= 0:
                raise BadRequestError("真实 Agent 模式必须指定 targetAgentId")
            agent = await self._agent_repo.get_agent(int(target_agent_id))
            if agent is None or agent.status == "deleted":
                raise NotFoundError("目标 Agent 不存在或已删除")
            target_agent_name = str(agent.name)
        else:
            raise BadRequestError("targetType 仅支持 sandbox / agent")

        active_runs = await self._repo.list_runs(20)
        for run in active_runs:
            if (
                run.status in ("queued", "running")
                and run.dataset_id == dataset_id
                and run.target_type == target_type
                and run.target_agent_id == target_agent_id
            ):
                raise ConflictError("该评测集/目标已有进行中的评测任务,请等待完成")

        retrieval_cfg = dict(fixture.get("retrieval") or {})
        k_values = [
            int(k) for k in (retrieval_cfg.get("k_values") or list(DEFAULT_K_VALUES)) if int(k) > 0
        ]
        effective_top_k = (
            max([self._settings.rag_top_k, *k_values]) if task == "retrieval" else self._settings.rag_top_k
        )
        config = {
            "trials": trials,
            "topK": effective_top_k,
            "concurrency": self._settings.eval_case_concurrency,
            "task": task,
            "schemaVersion": str(getattr(dataset, "schema_version", "1.0") or "1.0"),
            "datasetSeedHash": fixture.get("seed_hash"),
            "retrieval": {
                "kValues": retrieval_cfg.get("k_values") or list(DEFAULT_K_VALUES),
                "passK": int(retrieval_cfg.get("pass_k") or DEFAULT_PASS_K),
            },
        }
        run = await self._repo.create_run(
            dataset_id=dataset_id,
            dataset_name=str(dataset.name),
            dataset_version=str(dataset.version),
            target_type=target_type,
            target_agent_id=target_agent_id,
            target_agent_name=target_agent_name,
            trials=trials,
            total_cases=len(cases) * trials,
            config=config,
        )
        if self._producer is None:
            await self._repo.mark_run_failed(int(run.id), "队列生产者未就绪")
            raise BadRequestError("评测队列未就绪")
        try:
            await self._producer.send(
                RunJob(run_id=f"agent-eval-{int(run.id)}", user_id=0, kind=RUN_JOB_KIND_AGENT_EVAL)
            )
        except Exception as exc:
            logger.exception("评测任务入队失败 run=%s", run.id)
            await self._repo.mark_run_failed(int(run.id), f"入队失败: {exc}"[:500])
            raise BadRequestError("评测任务入队失败,请稍后重试") from exc
        refreshed = await self._repo.get_run(int(run.id))
        return run_out(refreshed or run)
