"""评测域持久化访问(SQLAlchemy async,每个方法一个短事务).

负责数据集/用例/运行/逐题结果四张表的 CRUD,以及评测目标 Agent 列表查询;
服务层/执行器/worker 均通过本类访问数据库,便于单测替换为内存 fake.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import (
    Agent,
    AgentEvalCase,
    AgentEvalCorpus,
    AgentEvalDataset,
    AgentEvalResult,
    AgentEvalRun,
    AgentKnowledgeGrant,
)


class EvalRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    # ── 数据集 ──

    async def get_dataset_by_slug(self, slug: str) -> AgentEvalDataset | None:
        async with self._sf() as session:
            row: AgentEvalDataset | None = await session.scalar(
                select(AgentEvalDataset).where(AgentEvalDataset.slug == slug)
            )
            return row

    async def get_dataset(self, dataset_id: int) -> AgentEvalDataset | None:
        async with self._sf() as session:
            row: AgentEvalDataset | None = await session.scalar(
                select(AgentEvalDataset).where(AgentEvalDataset.id == dataset_id)
            )
            return row

    async def list_datasets(self) -> list[AgentEvalDataset]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(AgentEvalDataset).order_by(
                    AgentEvalDataset.is_builtin.desc(), AgentEvalDataset.id
                )
            )
            return list(rows)

    async def create_dataset(
        self,
        *,
        slug: str,
        name: str,
        description: str,
        version: str,
        fixture: dict[str, Any],
        is_builtin: bool,
        schema_version: str = "1.0",
        status: str = "regression",
        language: str = "zh-CN",
        license: str = "internal-use",
        task: str = "rag",
        corpus_hash: str | None = None,
    ) -> AgentEvalDataset:
        async with self._sf() as session:
            row = AgentEvalDataset(
                slug=slug,
                name=name,
                description=description,
                version=version,
                fixture=fixture,
                is_builtin=is_builtin,
                schema_version=schema_version,
                status=status,
                language=language,
                license=license,
                task=task,
                corpus_hash=corpus_hash,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def update_dataset(
        self,
        dataset_id: int,
        *,
        name: str,
        description: str,
        version: str,
        fixture: dict[str, Any],
        schema_version: str = "1.0",
        status: str = "regression",
        language: str = "zh-CN",
        license: str = "internal-use",
        task: str = "rag",
        corpus_hash: str | None = None,
    ) -> None:
        async with self._sf() as session:
            await session.execute(
                update(AgentEvalDataset)
                .where(AgentEvalDataset.id == dataset_id)
                .values(
                    name=name,
                    description=description,
                    version=version,
                    fixture=fixture,
                    schema_version=schema_version,
                    status=status,
                    language=language,
                    license=license,
                    task=task,
                    corpus_hash=corpus_hash,
                    updated_at=func.now(),
                )
            )
            await session.commit()

    async def list_cases(self, dataset_id: int) -> list[AgentEvalCase]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(AgentEvalCase)
                .where(AgentEvalCase.dataset_id == dataset_id)
                .order_by(AgentEvalCase.order_index, AgentEvalCase.id)
            )
            return list(rows)

    async def count_cases(self, dataset_id: int) -> int:
        async with self._sf() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(AgentEvalCase)
                .where(AgentEvalCase.dataset_id == dataset_id)
            )
            return int(value or 0)

    async def replace_cases(self, dataset_id: int, cases: list[dict[str, Any]]) -> int:
        """整批替换数据集用例(版本升级/内容变更时重建;历史结果靠 case 快照保留)."""
        async with self._sf() as session:
            await session.execute(delete(AgentEvalCase).where(AgentEvalCase.dataset_id == dataset_id))
            for idx, item in enumerate(cases):
                session.add(
                    AgentEvalCase(
                        dataset_id=dataset_id,
                        case_key=str(item["case_key"]),
                        name=str(item["name"]),
                        category=str(item["category"]),
                        difficulty=str(item.get("difficulty") or "medium"),
                        question=str(item["question"]),
                        history=list(item.get("history") or []),
                        expected_answer=str(item.get("expected_answer") or ""),
                        checks=list(item.get("checks") or []),
                        retrieval_keywords=list(item.get("retrieval_keywords") or []),
                        judge_enabled=bool(item.get("judge_enabled", True)),
                        weight=float(item.get("weight", 1.0)),
                        order_index=int(item.get("order_index", idx)),
                        split=str(item.get("split") or "test"),
                        accepted_answers=list(item.get("accepted_answers") or []),
                        reference_contexts=list(item.get("reference_contexts") or []),
                        retrieved_contexts=(
                            list(item["retrieved_contexts"])
                            if item.get("retrieved_contexts") is not None
                            else None
                        ),
                        relevant_doc_ids=list(item.get("relevant_doc_ids") or []),
                        relevant_doc_scores=dict(item.get("relevant_doc_scores") or {}),
                        meta={
                            **dict(item.get("metadata") or {}),
                            **{
                                key: item[key]
                                for key in (
                                    "slices",
                                    "expected_behavior",
                                    "auth_scope",
                                    "gold_docs",
                                    "gold_evidence",
                                )
                                if key in item
                            },
                        },
                    )
                )
            await session.commit()
            return len(cases)

    async def replace_corpus(self, dataset_id: int, docs: list[dict[str, Any]]) -> int:
        """整批替换数据集语料(空列表即清空)."""
        async with self._sf() as session:
            await session.execute(
                delete(AgentEvalCorpus).where(AgentEvalCorpus.dataset_id == dataset_id)
            )
            for start in range(0, len(docs), 1000):
                batch = docs[start : start + 1000]
                session.add_all(
                    [
                        AgentEvalCorpus(
                            dataset_id=dataset_id,
                            doc_id=str(item["id"]),
                            title=str(item.get("title") or ""),
                            content=str(item["text"]),
                            meta=dict(item.get("metadata") or {}),
                        )
                        for item in batch
                    ]
                )
                await session.flush()
            await session.commit()
            return len(docs)

    async def list_corpus(self, dataset_id: int) -> list[dict[str, Any]]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(AgentEvalCorpus)
                .where(AgentEvalCorpus.dataset_id == dataset_id)
                .order_by(AgentEvalCorpus.id)
            )
            return [
                {
                    "id": str(row.doc_id),
                    "title": str(row.title or ""),
                    "text": str(row.content),
                    "metadata": dict(row.meta or {}),
                }
                for row in rows
            ]

    # ── 评测目标 Agent 列表 ──

    async def list_agents_for_eval(self) -> list[dict[str, Any]]:
        """列出可评测的 Agent(非 deleted),附已授权知识库数量;只返回管理需要的摘要字段."""
        grant_counts = (
            select(AgentKnowledgeGrant.agent_id, func.count().label("cnt"))
            .group_by(AgentKnowledgeGrant.agent_id)
            .subquery()
        )
        async with self._sf() as session:
            rows = await session.execute(
                select(
                    Agent.id,
                    Agent.name,
                    Agent.avatar,
                    Agent.description,
                    Agent.status,
                    Agent.owner_user_id,
                    func.coalesce(grant_counts.c.cnt, 0).label("knowledge_count"),
                )
                .outerjoin(grant_counts, grant_counts.c.agent_id == Agent.id)
                .where(Agent.status != "deleted")
                .order_by(Agent.id.desc())
            )
            return [
                {
                    "id": int(row.id),
                    "name": str(row.name),
                    "avatar": row.avatar,
                    "description": row.description,
                    "status": str(row.status),
                    "ownerUserId": int(row.owner_user_id),
                    "knowledgeCount": int(row.knowledge_count or 0),
                }
                for row in rows.all()
                if not str(row.name).startswith("__eval_agent__:")
            ]

    # ── 运行 ──

    async def create_run(
        self,
        *,
        dataset_id: int,
        dataset_name: str,
        dataset_version: str,
        target_type: str,
        target_agent_id: int | None,
        target_agent_name: str | None,
        trials: int,
        total_cases: int,
        config: dict[str, Any],
        eval_spec: dict[str, Any] | None = None,
    ) -> AgentEvalRun:
        async with self._sf() as session:
            row = AgentEvalRun(
                dataset_id=dataset_id,
                dataset_name=dataset_name,
                dataset_version=dataset_version,
                target_type=target_type,
                target_agent_id=target_agent_id,
                target_agent_name=target_agent_name,
                status="queued",
                trials=trials,
                total_cases=total_cases,
                completed_cases=0,
                config=config,
                eval_spec=eval_spec or {},
                metrics={},
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def get_run(self, run_id: int) -> AgentEvalRun | None:
        async with self._sf() as session:
            row: AgentEvalRun | None = await session.scalar(
                select(AgentEvalRun).where(AgentEvalRun.id == run_id)
            )
            return row

    async def list_runs(self, limit: int = 20) -> list[AgentEvalRun]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(AgentEvalRun).order_by(AgentEvalRun.id.desc()).limit(max(1, min(limit, 100)))
            )
            return list(rows)

    async def claim_run(self, run_id: int) -> AgentEvalRun | None:
        """原子地把 queued 置 running;已被领取/已完成返回 None(幂等闸)."""
        async with self._sf() as session:
            res = await session.execute(
                update(AgentEvalRun)
                .where(AgentEvalRun.id == run_id, AgentEvalRun.status == "queued")
                .values(status="running", started_at=func.now(), updated_at=func.now())
                .returning(AgentEvalRun.id)
            )
            claimed = res.scalar_one_or_none()
            await session.commit()
        if claimed is None:
            return None
        return await self.get_run(run_id)

    async def increment_progress(self, run_id: int) -> None:
        async with self._sf() as session:
            await session.execute(
                update(AgentEvalRun)
                .where(AgentEvalRun.id == run_id)
                .values(
                    completed_cases=AgentEvalRun.completed_cases + 1,
                    updated_at=func.now(),
                )
            )
            await session.commit()

    async def finish_run(self, run_id: int, metrics: dict[str, Any]) -> None:
        async with self._sf() as session:
            await session.execute(
                update(AgentEvalRun)
                .where(AgentEvalRun.id == run_id)
                .values(
                    status="completed",
                    metrics=metrics,
                    completed_cases=AgentEvalRun.total_cases,
                    finished_at=func.now(),
                    updated_at=func.now(),
                )
            )
            await session.commit()

    async def mark_run_failed(self, run_id: int, error_msg: str) -> None:
        async with self._sf() as session:
            await session.execute(
                update(AgentEvalRun)
                .where(AgentEvalRun.id == run_id)
                .values(
                    status="failed",
                    error_msg=error_msg[:2000],
                    finished_at=func.now(),
                    updated_at=func.now(),
                )
            )
            await session.commit()

    async def fail_interrupted_runs(self, error_msg: str) -> int:
        """worker 启动时清理遗留 queued/running 运行,避免页面永久卡在进行中."""
        async with self._sf() as session:
            res = cast(
                Any,
                await session.execute(
                    update(AgentEvalRun)
                    .where(AgentEvalRun.status.in_(("queued", "running")))
                    .values(
                        status="failed",
                        error_msg=error_msg,
                        finished_at=datetime.now(UTC),
                        updated_at=func.now(),
                    )
                ),
            )
            await session.commit()
            return int(res.rowcount or 0)

    # ── 结果 ──

    async def insert_result(self, **values: Any) -> AgentEvalResult:
        async with self._sf() as session:
            row = AgentEvalResult(**values)
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def list_results(self, run_id: int) -> list[AgentEvalResult]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(AgentEvalResult)
                .where(AgentEvalResult.run_id == run_id)
                .order_by(
                    AgentEvalResult.order_index,
                    AgentEvalResult.trial_index,
                    AgentEvalResult.id,
                )
            )
            return list(rows)
