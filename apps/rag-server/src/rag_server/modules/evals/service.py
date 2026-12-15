"""评测平台业务服务:内置基准 seed、数据集/用例查询、目标列表、创建运行、运行详情.

写操作只做校验/落库/入队;真正的 LLM 评测在 rag-worker 的 agent_eval 后台任务里执行.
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
from rag_server.modules.evals.dataset_loader import load_builtin_dataset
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
            "fixture": payload["fixture"],
            "cases": payload["cases"],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def case_out(case: AgentEvalCase) -> dict[str, Any]:
    return {
        "id": int(case.id),
        "caseKey": str(case.case_key),
        "name": str(case.name),
        "category": str(case.category),
        "difficulty": str(case.difficulty),
        "question": str(case.question),
        "history": list(case.history or []),
        "expectedAnswer": str(case.expected_answer or ""),
        "checks": list(case.checks or []),
        "retrievalKeywords": list(case.retrieval_keywords or []),
        "judgeEnabled": bool(case.judge_enabled),
        "orderIndex": int(case.order_index),
    }


def dataset_out(dataset: AgentEvalDataset, cases: list[AgentEvalCase]) -> dict[str, Any]:
    categories: dict[str, int] = {}
    for case in cases:
        categories[str(case.category)] = categories.get(str(case.category), 0) + 1
    fixture = dataset.fixture or {}
    knowledge = fixture.get("knowledge") or []
    return {
        "id": int(dataset.id),
        "slug": str(dataset.slug),
        "name": str(dataset.name),
        "description": str(dataset.description or ""),
        "version": str(dataset.version),
        "isBuiltin": bool(dataset.is_builtin),
        "caseCount": len(cases),
        "categories": categories,
        "fixture": {
            "instructions": str(fixture.get("instructions") or ""),
            "knowledgeCount": len(knowledge),
            "knowledgeTitles": [
                str(item.get("title") or "") for item in knowledge if isinstance(item, dict)
            ],
            "guardMarker": str(fixture.get("guard_marker") or ""),
        },
        "createdAt": _iso(dataset.created_at),
        "updatedAt": _iso(dataset.updated_at),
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
        "createdAt": _iso(run.created_at),
        "startedAt": _iso(run.started_at),
        "finishedAt": _iso(run.finished_at),
    }


def result_out(row: AgentEvalResult) -> dict[str, Any]:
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

    # 【RAG-55】确保内置基准数据集存在且为最新版本(按内容 sha256 幂等 seed).
    #
    # 【执行流程】构造内置 payload 并把内容哈希塞进 fixture.seed_hash;按 slug 查已有数据集:
    # 不存在就创建并写入 30 条用例(并发唯一冲突时重查);已存在但 seed_hash 不同就更新
    # 数据集元信息并整批替换用例(历史结果靠快照字段保留);哈希一致直接返回.
    async def ensure_builtin_dataset(self) -> AgentEvalDataset:
        payload = load_builtin_dataset(self._settings.eval_datasets_dir or None)
        slug = payload["slug"]
        fixture = dict(payload["fixture"])
        seed_hash = _seed_hash(payload)
        fixture["seed_hash"] = seed_hash
        existing = await self._repo.get_dataset_by_slug(slug)
        if existing is None:
            try:
                row = await self._repo.create_dataset(
                    slug=payload["slug"],
                    name=payload["name"],
                    description=payload["description"],
                    version=payload["version"],
                    fixture=fixture,
                    is_builtin=True,
                )
            except IntegrityError:
                existing = await self._repo.get_dataset_by_slug(slug)
                if existing is None:
                    raise
                row = existing
            await self._repo.replace_cases(int(row.id), payload["cases"])
            logger.info("内置评测数据集已写入 slug=%s cases=%s", slug, len(payload["cases"]))
            refreshed = await self._repo.get_dataset(int(row.id))
            return refreshed or row
        if (existing.fixture or {}).get("seed_hash") != seed_hash:
            await self._repo.update_dataset(
                int(existing.id),
                name=payload["name"],
                description=payload["description"],
                version=payload["version"],
                fixture=fixture,
            )
            await self._repo.replace_cases(int(existing.id), payload["cases"])
            logger.info("内置评测数据集已更新 slug=%s hash=%s", slug, seed_hash)
            refreshed = await self._repo.get_dataset(int(existing.id))
            return refreshed or existing
        return existing

    async def list_datasets(self) -> list[dict[str, Any]]:
        await self.ensure_builtin_dataset()
        datasets = await self._repo.list_datasets()
        out: list[dict[str, Any]] = []
        for dataset in datasets:
            cases = await self._repo.list_cases(int(dataset.id))
            out.append(dataset_out(dataset, cases))
        return out

    async def list_cases(self, dataset_id: int) -> list[dict[str, Any]]:
        await self.ensure_builtin_dataset()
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
        await self.ensure_builtin_dataset()
        dataset = await self._repo.get_dataset(dataset_id)
        if dataset is None:
            raise NotFoundError("评测集不存在")
        cases = await self._repo.list_cases(dataset_id)
        if not cases:
            raise BadRequestError("评测集没有可用用例")
        if target_type == "sandbox":
            if not (dataset.fixture or {}).get("knowledge"):
                raise BadRequestError("该评测集没有内置沙盒知识,请改用真实 Agent 模式")
            target_agent_id = None
            target_agent_name = "内置基准沙盒"
        elif target_type == "agent":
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

        config = {
            "trials": trials,
            "topK": self._settings.rag_top_k,
            "concurrency": self._settings.eval_case_concurrency,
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
