"""FastAPI Prometheus 指标挂载:统一 /metrics 端点(生产监控用)。

每个服务(rag/game)独立进程与端口,Prometheus 按 job 分别抓取,无需 service label。
排除 /metrics 与 /api/health 自身请求,避免指标噪音(健康检查高频)。
"""

from __future__ import annotations

from fastapi import FastAPI
from prometheus_fastapi_instrumentator import Instrumentator


def install_metrics(app: FastAPI) -> None:
    """挂载请求指标中间件并暴露 /metrics(不在 openapi schema 中)。"""
    Instrumentator(
        excluded_handlers=["/metrics", "/api/health", "/api/game/health"],
    ).instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)
