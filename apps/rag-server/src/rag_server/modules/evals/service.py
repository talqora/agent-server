# ruff: noqa: RUF001, RUF002
"""评测平台业务服务 v3：数据集同步 / 不可变 eval_spec / 创建运行 / 报告与对比。"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Protocol

from agent_core.queue import RUN_JOB_KIND_AGENT_EVAL, RunJob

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
from rag_server.modules.evals.report import compare_run_results
from rag_server.modules.evals.repository import EvalRepository
from rag_server.modules.evals.spec import build_eval_spec
from rag_server.modules.evals.targets import resolve_adapter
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
            "primary_metric": payload.get("primary_metric"),
            "retrieval": payload.get("retrieval") or {},
            "fixture": payload.get("fixture") or {},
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
    meta = dict(_case_attr(case, "metadata", {}) or {})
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
        "slices": list(meta.get("slices") or []),
        "expectedBehavior": str(meta.get("expected_behavior") or "answer"),
        "authScope": dict(meta.get("auth_scope") or {}),
        "goldDocs": list(meta.get("gold_docs") or []),
        "goldEvidenceCount": len(meta.get("gold_evidence") or []),
        "metadata": meta,
        "orderIndex": int(case.order_index),
    }


def dataset_out(dataset: AgentEvalDataset, cases: list[AgentEvalCase]) -> dict[str, Any]:
    categories: dict[str, int] = {}
    for case in cases:
        categories[str(case.category)] = categories.get(str(case.category), 0) + 1
    fixture = dataset.fixture or {}
    knowledge = fixture.get("knowledge") or []
    retrieval_cfg = dict(fixture.get("retrieval") or {})
    cutoff = int(retrieval_cfg.get("retrieval_cutoff") or retrieval_cfg.get("pass_k") or DEFAULT_PASS_K)
    k_values = sorted(
        {int(k) for k in (retrieval_cfg.get("k_values") or DEFAULT_K_VALUES) if int(k) > 0} | {cutoff}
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
        "primaryMetric": fixture.get("primary_metric"),
        "isBuiltin": bool(dataset.is_builtin),
        "caseCount": len(cases),
        "categories": categories,
        "corpusCount": int(fixture.get("corpus_count") or 0),
        "hasCorpus": bool(fixture.get("corpus_hash")),
        "retrievalConfig": {"kValues": k_values, "retrievalCutoff": cutoff},
        "slices": list(fixture.get("slices") or []),
        "targetKinds": list(fixture.get("target_kinds") or []),
        "qualityReport": dict(fixture.get("quality_report") or {}),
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
    eval_spec = dict(getattr(run, "eval_spec", None) or {})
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
        "evalSpec": eval_spec,
        "specHash": str(eval_spec.get("spec_hash") or ""),
        "config": dict(run.config or {}),
        "metrics": dict(run.metrics or {}),
        "report": dict(run.metrics or {}),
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
        "contextsBySource": dict(getattr(row, "contexts_by_source", None) or {}),
        "slices": list(getattr(row, "slices", None) or []),
        "trace": dict(getattr(row, "trace", None) or {}),
        "deterministicChecks": list(row.deterministic_checks or []),
        "judgeScores": dict(row.judge_scores or {}),
        "metrics": dict(row.metrics or {}),
        "attribution": dict((row.metrics or {}).get("attribution") or {}),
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
        llm: Any | None = None,
    ) -> None:
        self._repo = repo
        self._agent_repo = agent_repo
        self._settings = settings
        self._producer = producer
        self._llm = llm or SimpleNamespace(
            chat_model=str(getattr(settings, "llm_chat_model", "unknown")),
            embed_model=str(getattr(settings, "llm_embed_model", "unknown")),
        )

    async def _seed_payload(self, payload: dict[str, Any]) -> AgentEvalDataset:
        slug = str(payload["slug"])
        fixture = dict(payload.get("fixture") or {})
        seed_hash = _seed_hash(payload)
        corpus = list(payload.get("corpus") or [])
        corpus_hash = _corpus_hash(corpus)
        fixture["seed_hash"] = seed_hash
        fixture["retrieval"] = dict(payload.get("retrieval") or {})
        fixture["schema_version"] = payload.get("schema_version", "3.0")
        fixture["task"] = payload.get("task", "rag")
        fixture["status"] = payload.get("status", "regression")
        fixture["language"] = payload.get("language", "zh-CN")
        fixture["license"] = payload.get("license", "internal-use")
        fixture["primary_metric"] = payload.get("primary_metric")
        fixture["corpus_hash"] = corpus_hash
        fixture["corpus_count"] = len(corpus)
        fixture["quality_report"] = dict(payload.get("quality_report") or {})
        fields: dict[str, Any] = {
            "schema_version": payload.get("schema_version", "3.0"),
            "status": payload.get("status", "regression"),
            "language": payload.get("language", "zh-CN"),
            "license": payload.get("license", "internal-use"),
            "task": payload.get("task", "rag"),
            "corpus_hash": corpus_hash,
        }
        replace_corpus = getattr(self._repo, "replace_corpus", None)
        existing = await self._repo.get_dataset_by_slug(slug)
        if existing is None:
            row = await self._repo.create_dataset(
                slug=slug,
                name=payload["name"],
                description=payload["description"],
                version=payload["version"],
                fixture=fixture,
                is_builtin=bool(payload.get("builtin", False)),
                **fields,
            )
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

    async def ensure_builtin_dataset(self) -> AgentEvalDataset:
        payload = load_builtin_dataset(self._settings.eval_datasets_dir or None)
        return await self._seed_payload(payload)

    async def sync_datasets(self) -> list[AgentEvalDataset]:
        payloads = load_datasets(self._settings.eval_datasets_dir or None, skip_invalid=False)
        rows: list[AgentEvalDataset] = []
        for payload in payloads:
            rows.append(await self._seed_payload(payload))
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

    async def compare_runs(self, run_id: int, baseline_id: int) -> dict[str, Any]:
        run = await self._repo.get_run(run_id)
        baseline = await self._repo.get_run(baseline_id)
        if run is None or baseline is None:
            raise NotFoundError("评测运行不存在")
        spec_a = dict(getattr(run, "eval_spec", None) or {})
        spec_b = dict(getattr(baseline, "eval_spec", None) or {})
        same_dataset = (
            (spec_a.get("dataset") or {}).get("seed_hash")
            and (spec_a.get("dataset") or {}).get("seed_hash")
            == (spec_b.get("dataset") or {}).get("seed_hash")
        )
        same_task = (spec_a.get("task") or "") == (spec_b.get("task") or "")
        comparable = bool(same_dataset and same_task)
        results_a = await self._repo.list_results(run_id)
        results_b = await self._repo.list_results(baseline_id)
        rows_a = [
            {
                "case_key": row.case_key,
                "passed": row.passed,
                "metrics": row.metrics or {},
            }
            for row in results_a
        ]
        rows_b = [
            {
                "case_key": row.case_key,
                "passed": row.passed,
                "metrics": row.metrics or {},
            }
            for row in results_b
        ]
        report_a = dict(run.metrics or {})
        task = str(spec_a.get("task") or report_a.get("task") or "retrieval")
        primary_metric = str(
            (spec_a.get("dataset") or {}).get("primary_metric")
            or report_a.get("primary_metric")
            or "hit@10"
        )
        cutoff = int(
            (spec_a.get("retrieval") or {}).get("retrieval_cutoff")
            or report_a.get("retrieval", {}).get("retrieval_cutoff")
            or 10
        )
        comparison = compare_run_results(
            rows_a, rows_b, task=task, primary_metric=primary_metric, retrieval_cutoff=cutoff
        )
        comparison["comparable"] = comparable
        if not comparable:
            comparison["warning"] = "数据集 seed_hash 或 task 不一致，不可直接比较"
        return {
            "candidateRunId": run_id,
            "baselineRunId": baseline_id,
            "candidateSpecHash": spec_a.get("spec_hash"),
            "baselineSpecHash": spec_b.get("spec_hash"),
            "comparison": comparison,
        }

    async def create_run(
        self,
        *,
        dataset_id: int,
        adapter: str,
        target_type: str | None = None,
        target_agent_id: int | None = None,
        trials: int,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        await self.sync_datasets()
        dataset = await self._repo.get_dataset(dataset_id)
        if dataset is None:
            raise NotFoundError("评测集不存在")
        case_rows = await self._repo.list_cases(dataset_id)
        if not case_rows:
            raise BadRequestError("评测集没有可用用例")
        cases = [
            {
                "case_key": row.case_key,
                "retrieved_contexts": row.retrieved_contexts,
                "meta": dict(row.meta or {}),
            }
            for row in case_rows
        ]
        task = str(getattr(dataset, "task", "rag") or "rag")
        fixture = dict(dataset.fixture or {})
        corpus_hash = fixture.get("corpus_hash") or getattr(dataset, "corpus_hash", None)
        has_corpus = bool(corpus_hash or fixture.get("corpus_count"))
        has_knowledge = bool(fixture.get("knowledge"))
        all_fixed = bool(cases) and all(case["retrieved_contexts"] is not None for case in cases)
        opts = dict(options or {})
        requested = str(adapter or "").strip()
        if not requested and target_type:
            if target_type == "sandbox":
                requested = ""
            elif target_type == "agent":
                requested = "end_to_end"
                opts.setdefault(
                    "retrieval_adapter",
                    "production_knowledge"
                    if has_corpus
                    else ("sandbox_baseline" if has_knowledge else "fixed_prompt"),
                )
            else:
                raise BadRequestError("targetType 仅支持 sandbox / agent")
        if target_agent_id is not None:
            opts.setdefault("target_agent_id", int(target_agent_id))

        if requested == "end_to_end":
            if task != "rag":
                raise BadRequestError("adapter=end_to_end 仅适用于 task=rag")
            inner = str(
                opts.get("retrieval_adapter")
                or (
                    "production_knowledge"
                    if has_corpus
                    else ("sandbox_baseline" if has_knowledge else "fixed_prompt")
                )
            )
            if inner == "fixed_prompt" and not (all_fixed or task == "prompt_behavior" or has_knowledge):
                inner = "sandbox_baseline" if (has_corpus or has_knowledge) else "fixed_prompt"
            opts["retrieval_adapter"] = inner
            if inner not in ("sandbox_baseline", "production_knowledge", "production_memory", "fixed_prompt"):
                raise BadRequestError(f"end_to_end retrieval_adapter 非法: {inner}")
            effective = inner
            adapter_requested = "end_to_end"
        else:
            try:
                effective = resolve_adapter(
                    requested,
                    task,
                    {"corpus": corpus_hash, "fixture": fixture},
                    [
                        {"retrieved_contexts": case["retrieved_contexts"], "metadata": case["meta"]}
                        for case in cases
                    ],
                )
            except ValueError as exc:
                raise BadRequestError(str(exc)) from exc
            adapter_requested = effective or requested
            if not adapter_requested:
                adapter_requested = effective

        # 能力校验
        if task == "retrieval" and effective not in (
            "sandbox_baseline",
            "production_knowledge",
            "production_memory",
        ):
            raise BadRequestError(
                "task=retrieval 需要 retrieval_applicable 目标（sandbox_baseline / production_knowledge / production_memory）"
            )
        if effective == "sandbox_baseline" and not (has_corpus or has_knowledge):
            raise BadRequestError("sandbox_baseline 需要数据集 corpus 或 fixture.knowledge")
        if effective == "production_knowledge" and not has_corpus:
            raise BadRequestError("production_knowledge 需要数据集提供 corpus")
        if effective == "fixed_prompt" and task == "retrieval":
            raise BadRequestError("task=retrieval 不能使用 fixed_prompt")
        if effective == "production_memory":
            scope = opts.get("memory_scope") or {}
            if not (scope.get("agent_id") and scope.get("group_id") and scope.get("conversation_id")):
                raise BadRequestError(
                    "production_memory 需要 options.memory_scope{agent_id,group_id,conversation_id}"
                )
        if adapter_requested == "end_to_end" and effective == "fixed_prompt" and not all_fixed:
            raise BadRequestError("end_to_end 的 fixed_prompt 需要所有 case 具备固定 retrieved_contexts")

        active_runs = await self._repo.list_runs(100)
        for run in active_runs:
            if (
                run.status in ("queued", "running")
                and run.dataset_id == dataset_id
                and run.target_type == adapter_requested
            ):
                raise ConflictError("该评测集/目标已有进行中的评测任务,请等待完成")

        spec = build_eval_spec(
            dataset_row=dataset,
            fixture=fixture,
            cases=cases,
            adapter=adapter_requested,
            effective_adapter=effective,
            options=opts,
            trials=trials,
            llm=self._llm,
            settings=self._settings,
        )
        config = {
            "task": task,
            "adapter": adapter_requested,
            "effectiveAdapter": effective,
            "specHash": spec["spec_hash"],
            "trials": trials,
            "datasetSeedHash": spec["dataset"]["seed_hash"],
        }
        run = await self._repo.create_run(
            dataset_id=dataset_id,
            dataset_name=str(dataset.name),
            dataset_version=str(dataset.version),
            target_type=adapter_requested or effective,
            target_agent_id=target_agent_id,
            target_agent_name=adapter_requested or effective,
            trials=trials,
            total_cases=len(case_rows) * trials,
            config=config,
            eval_spec=spec,
        )
        if self._producer is None:
            await self._repo.mark_run_failed(int(run.id), "评测队列生产者未就绪")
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
