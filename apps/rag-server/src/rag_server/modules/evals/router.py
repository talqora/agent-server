"""Agent 评测平台内部 API(biz 管理员代理调用,X-Agent-Token 共享令牌).

main.py 以 prefix=/api 挂载,故路径为 /api/internal/agent-eval/....
所有写操作只落库+入队,真正的评测执行在 rag-worker(异步,不阻塞群 @ 应答).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from rag_server.deps import CtxDep, ProducerDep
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
    )


# 【RAG-57】内部端点:列出评测集(首次访问自动 seed 内置 30 例基准).
@router.get("/internal/agent-eval/datasets")
async def list_eval_datasets(ctx: CtxDep, _auth: AgentTokenDep) -> JSONResponse:
    return _ok(await _service(ctx).list_datasets())


# 【RAG-58】内部端点:查看某评测集的全部用例(问题/期望答案/规则 checks/检索关键词).
@router.get("/internal/agent-eval/datasets/{dataset_id}/cases")
async def list_eval_cases(dataset_id: int, ctx: CtxDep, _auth: AgentTokenDep) -> JSONResponse:
    return _ok(await _service(ctx).list_cases(dataset_id))


# 【RAG-59】内部端点:可选评测目标(非 deleted Agent 摘要 + 知识源数量).
@router.get("/internal/agent-eval/agents")
async def list_eval_agents(ctx: CtxDep, _auth: AgentTokenDep) -> JSONResponse:
    return _ok(await _service(ctx).list_agents())


# 【RAG-60】内部端点:创建评测运行(校验数据集/目标/重复任务 → 落 queued → Pulsar 入队).
@router.post("/internal/agent-eval/runs", status_code=201)
async def create_eval_run(
    req: EvalRunCreateReq,
    ctx: CtxDep,
    producer: ProducerDep,
    _auth: AgentTokenDep,
) -> JSONResponse:
    data = await _service(ctx, producer).create_run(
        dataset_id=req.dataset_id,
        target_type=req.target_type,
        target_agent_id=req.target_agent_id,
        trials=req.trials,
    )
    return _ok(data, status_code=201)


# 【RAG-61】内部端点:最近评测运行列表(管理页轮询进度/历史对比).
@router.get("/internal/agent-eval/runs")
async def list_eval_runs(
    ctx: CtxDep, _auth: AgentTokenDep, limit: int = 20
) -> JSONResponse:
    return _ok(await _service(ctx).list_runs(limit=limit))


# 【RAG-62】内部端点:单次运行详情(运行摘要 + 逐题结果/检索上下文/裁判理由).
@router.get("/internal/agent-eval/runs/{run_id}")
async def get_eval_run(run_id: int, ctx: CtxDep, _auth: AgentTokenDep) -> JSONResponse:
    return _ok(await _service(ctx).get_run_detail(run_id))
