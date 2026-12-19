# ruff: noqa: RUF002
"""Agent 评测平台内部 API（v3；X-Agent-Token 共享令牌；独立评测队列）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from rag_server.deps import CtxDep, EvalProducerDep
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.bridge.router import AgentTokenDep
from rag_server.modules.evals.repository import EvalRepository
from rag_server.modules.evals.schemas import EvalRunCreateReq
from rag_server.modules.evals.service import EvalService

router = APIRouter(tags=["agent-eval"])


def _ok(data: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"success": True, "data": data})


def _service(ctx: CtxDep, producer: Any = None) -> EvalService:
    return EvalService(
        repo=EvalRepository(ctx.session_factory),
        agent_repo=AgentRepository(ctx.session_factory),
        settings=ctx.settings,
        producer=producer,
        llm=ctx.llm,
    )


@router.get("/internal/agent-eval/datasets")
async def list_eval_datasets(ctx: CtxDep, _auth: AgentTokenDep) -> JSONResponse:
    return _ok(await _service(ctx).list_datasets())


@router.get("/internal/agent-eval/datasets/{dataset_id}/cases")
async def list_eval_cases(dataset_id: int, ctx: CtxDep, _auth: AgentTokenDep) -> JSONResponse:
    return _ok(await _service(ctx).list_cases(dataset_id))


@router.get("/internal/agent-eval/agents")
async def list_eval_agents(ctx: CtxDep, _auth: AgentTokenDep) -> JSONResponse:
    return _ok(await _service(ctx).list_agents())


@router.post("/internal/agent-eval/runs", status_code=201)
async def create_eval_run(
    req: EvalRunCreateReq,
    ctx: CtxDep,
    producer: EvalProducerDep,
    _auth: AgentTokenDep,
) -> JSONResponse:
    data = await _service(ctx, producer).create_run(
        dataset_id=req.dataset_id,
        adapter=req.adapter,
        target_type=req.target_type,
        target_agent_id=req.target_agent_id,
        trials=req.trials,
        options=req.options,
    )
    return _ok(data, status_code=201)


@router.get("/internal/agent-eval/runs")
async def list_eval_runs(
    ctx: CtxDep, _auth: AgentTokenDep, limit: int = 20
) -> JSONResponse:
    return _ok(await _service(ctx).list_runs(limit=limit))


@router.get("/internal/agent-eval/runs/{run_id}")
async def get_eval_run(run_id: int, ctx: CtxDep, _auth: AgentTokenDep) -> JSONResponse:
    return _ok(await _service(ctx).get_run_detail(run_id))


@router.get("/internal/agent-eval/runs/{run_id}/compare")
async def compare_eval_runs(
    run_id: int,
    baseline_id: int,
    ctx: CtxDep,
    _auth: AgentTokenDep,
) -> JSONResponse:
    return _ok(await _service(ctx).compare_runs(run_id, baseline_id))
