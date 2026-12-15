"""HTTP 进程入口:FastAPI app 装配 + uvicorn 启动。

角色:接请求(Agent 面板 CRUD、知识管理、biz 事件 webhook);
重活入队(Pulsar)交给 worker 进程。
"""

# 【RAG 链路索引】按序号从小到大读即可串起 Agent 后端主流程:
# RAG-01 main.py:create_app(lifespan) —— 装配应用,启停核心上下文与队列生产者
# RAG-02 context.py:build_core —— 建立 DB/Milvus/鉴权/计费/biz 客户端核心上下文
# RAG-03 agents/knowledge_store.py:ensure_collection —— 启动时幂等建 Milvus 集合并校验维度
# RAG-04 deps.py:get_ctx/get_producer —— 从 app.state 取出上下文与队列生产者
# RAG-05 deps.py:get_session —— 为每个请求开数据库会话,请求结束自动关闭
# RAG-06 deps.py:get_current_user —— 验签 token、映射本地用户 id 并登记计费身份
# RAG-07 bridge/router.py:require_agent_token —— 校验 biz webhook 的 X-Agent-Token 共享令牌
# RAG-08 bridge/router.py:receive_agent_event —— 接收 group_mention,幂等落库后仅新建成功才入队
# RAG-09 bridge/service.py:record_event —— 用唯一键 ON CONFLICT 幂等落库事件并告知是否新建
# RAG-10 worker.py:_run —— 启动 worker 消费循环与周期对账,收到信号后优雅退出
# RAG-11 agents/processor.py:process —— 按 job.kind 分派事件应答与知识摄取两类任务
# RAG-12 agents/processor.py:_process_agent_event —— 事件幂等闸、分发 group_mention、标记 processed
# RAG-13 agents/processor.py:_process_knowledge_ingest —— 解析文档 id、设定计费用户后触发文档摄取
# RAG-14 agents/router.py:create_agent —— 接收创建 Agent 请求并委派服务层
# RAG-15 agents/service.py:create_agent —— 校验数量上限,落 pending 行后调 biz 开通
# RAG-16 bridge/client.py:provision_agent —— 调 biz 内部端点开通 Agent 的 bot 身份
# RAG-17 agents/service.py:_provision_agent —— 调 biz 开通并回填 botUserId/active 到 agents 行
# RAG-18 agents/router.py:update_agent —— 接收更新 Agent 请求,只传显式传入字段
# RAG-19 agents/service.py:update_agent —— 更新可改字段,改名/头像时同步 biz profile
# RAG-20 bridge/client.py:update_agent_profile —— 调 biz 同步 bot 昵称/头像
# RAG-21 agents/router.py:delete_agent —— 接收删除 Agent 请求
# RAG-22 agents/service.py:delete_agent —— 置 deleted→注销 biz→清理知识→写 cleaned_at
# RAG-23 bridge/client.py:revoke_agent —— 调 biz 注销 Agent 的 bot 身份并移出所有群
# RAG-24 agents/service.py:reconcile_pending_agents —— 对账扫描 pending Agent 重试 biz 开通
# RAG-25 agents/service.py:reconcile_deleted_agents —— 对账扫描 deleted 未清理 Agent 补齐清理
# RAG-26 worker.py:_reconcile_loop —— 周期执行对账,异常记日志后继续下一轮
# RAG-27 agents/router.py:create_knowledge_item —— 接收知识条目创建请求
# RAG-28 agents/service.py:create_item —— 落 pending 条目并同步摄取
# RAG-29 agents/service.py:_ingest_item_and_refresh —— 调摄取(失败只记日志)后重读条目返回
# RAG-30 agents/ingestion.py:ingest_item —— 切分条目→清旧数据→双写→置 ready 或 failed
# RAG-31 agents/router.py:upload_knowledge_document —— 读取上传文件字节并委派服务层
# RAG-32 agents/service.py:upload_document —— 校验类型/大小,落盘建 queued 文档行并投递摄取作业
# RAG-33 agents/ingestion.py:ingest_document —— 解析→切分→清场→双写→更新 ready/failed 与 chunk_count
# RAG-34 agents/ingestion.py:_clear_source —— 重试前先删旧 Milvus 向量,成功后再删 PG 旧分片
# RAG-35 agents/ingestion.py:_write_source —— 分批 embedding,先写 PG 分片再 upsert Milvus
# RAG-36 agents/knowledge_store.py:upsert_chunks —— 批量 upsert 向量点,返回后即可检索
# RAG-37 agents/knowledge_store.py:search_by_agent —— 强制按 agent_id 过滤的唯一向量检索出口
# RAG-38 agents/retriever.py:retrieve —— 向量检索后按 agent_id 回查 PG 原文与来源标题
# RAG-39 agents/responder.py:handle_group_mention —— 解析事件字段,逐个被 @ bot 隔离处理
# RAG-40 agents/responder.py:_reply_one(定位/限流/拉消息) —— 查 active Agent、过限流后拉群消息
# RAG-41 bridge/client.py:pull_messages_bot —— 以 bot 身份拉会话最近消息
# RAG-42 agents/responder.py:_load_group_info —— 拉群名与成员昵称/类型,失败降级为空
# RAG-43 bridge/client.py:pull_group_info —— 以 bot 身份拉群资料
# RAG-44 agents/responder.py:_reply_one(校验/取 query) —— 拦 bot 提问者,取触发原文或真人消息兜底
# RAG-45 agents/responder.py:_reply_one(计费/检索) —— 把计费归属设为 Agent 所有者,检索知识并容错降级
# RAG-46 agents/prompts.py:build_messages —— 拼 system 要求/安全基线与 user 知识/群消息两条消息
# RAG-47 agents/prompts.py:_knowledge_block —— 把检索分片带来源标题拼成参考资料并截断
# RAG-48 agents/responder.py:_reply_one(生成) —— 调 LLM 生成回复
# RAG-49 agents/responder.py:_reply_one(发送) —— 截断回复后以 bot 身份发送并 @ 提问者
# RAG-50 bridge/client.py:send_message_bot —— 以 bot 身份发消息(clientMsgId 幂等)
# RAG-51 context.py:close_core —— 进程退出时按与建立相反的顺序释放核心上下文资源
# RAG-52 agents/router.py:enable_agent —— 接收启用 Agent 请求并委派服务层
# RAG-53 agents/router.py:disable_agent —— 接收停用 Agent 请求并委派服务层
# RAG-54 agents/service.py:set_agent_enabled —— 校验归属与开通状态后切 active/disabled 并返回最新视图
# RAG-55 evals/service.py:ensure_builtin_dataset —— 内置 30 例评测基准幂等 seed(按内容哈希更新)
# RAG-56 evals/runner.py:AgentEvalRunner.run —— 异步执行评测(sandbox/agent 目标 + 规则/裁判 + 聚合)
# RAG-57 evals/router.py:list_eval_datasets —— 内部端点:评测集列表(首次访问 seed 内置基准)
# RAG-58 evals/router.py:list_eval_cases —— 内部端点:评测集用例详情
# RAG-59 evals/router.py:list_eval_agents —— 内部端点:可评测 Agent 目标列表
# RAG-60 evals/router.py:create_eval_run —— 内部端点:创建评测运行并入队 Pulsar
# RAG-61 evals/router.py:list_eval_runs —— 内部端点:评测运行历史/进度
# RAG-62 evals/router.py:get_eval_run —— 内部端点:单次运行详情(指标+逐题证据)
# RAG-63 agents/processor.py:_spawn_eval —— worker 把 agent_eval 作业启动为后台任务(不阻塞群 @)
# RAG-64 agents/processor.py:_run_eval_job —— 清空计费上下文后装配裁判并执行 AgentEvalRunner
# RAG-65 evals/dataset_loader.py:load_builtin_dataset —— 从 eval_datasets/ 独立目录加载并严格校验内置评测数据集
# RAG-66 agents/service.py:get_knowledge_history —— 知识变更历史查询(owner 校验 + beforeId 游标分页)
# RAG-67 agents/router.py:list_knowledge_history —— 知识变更历史 HTTP 端点

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from agent_core.billing import install_quota_handler
from agent_core.logging import setup_logging
from agent_core.metrics import install_metrics
from agent_core.queue import RunJobProducer
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from rag_server import __version__
from rag_server.context import build_core, close_core
from rag_server.errors import install_error_handlers
from rag_server.modules.agents.router import router as agents_router
from rag_server.modules.auth.router import router as auth_router
from rag_server.modules.bridge.router import router as bridge_router
from rag_server.modules.evals.router import router as evals_router
from rag_server.modules.health.router import router as health_router
from rag_server.settings import get_settings

logger = logging.getLogger("rag_server.main")


def _install_cors(app: FastAPI, env: str, origins: list[str]) -> None:
    """CORS 与 Node 版行为对齐:
    - 白名单非空 → 精确匹配;
    - 空白名单 + 非生产 → 反射任意 origin(开发友好);
    - 空白名单 + 生产 → 不加中间件(等同拒所有跨源)。
    """
    common: dict[str, Any] = {
        "allow_credentials": True,
        "allow_methods": ["*"],
        "allow_headers": ["*"],
        "expose_headers": ["Last-Event-ID"],
    }
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins, **common)
    elif env != "production":
        app.add_middleware(CORSMiddleware, allow_origin_regex=".*", **common)


# 【RAG-01】装配 FastAPI 应用,并在 lifespan(应用的启动/退出钩子)里建连与关停共享资源。
#
# 【执行流程】启动时调 build_core 建好 DB/Milvus/LLM/计费/biz 客户端,再启动 Pulsar 队列生产者
# (Pulsar 是消息队列,生产者负责发任务);两者挂到 app.state 供依赖函数取用,yield 之后开始接请求;
# 退出时先关生产者再关核心上下文。随后注册 CORS、错误处理、计费额度处理、指标采集和四组路由
# (health/auth/bridge/agents,统一挂 /api 前缀)。
def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ctx = await build_core(settings)
        producer = RunJobProducer(settings.pulsar_url, settings.pulsar_topic)
        await producer.start()
        app.state.ctx = ctx
        app.state.producer = producer
        try:
            yield
        finally:
            await producer.close()
            await close_core(ctx)

    app = FastAPI(title="rag-server", version=__version__, lifespan=lifespan)
    _install_cors(app, settings.env, settings.cors_origin_list())
    install_error_handlers(app)
    install_quota_handler(app)
    install_metrics(app)

    # 路由(全局前缀 /api):
    # - health:探活
    # - auth:本地注册/登录 + /auth/me 一键鉴权
    # - bridge:biz 内部 webhook(/api/internal/agent/events,X-Agent-Token)
    # - agents:我的 Agent 面板 CRUD + 知识管理(用户态 JWT)
    # - evals:Agent 评测平台内部 API(/api/internal/agent-eval/*,X-Agent-Token,供 biz 管理员代理)
    api_prefix = "/api"
    app.include_router(health_router, prefix=api_prefix)
    app.include_router(auth_router, prefix=api_prefix)
    app.include_router(bridge_router, prefix=api_prefix)
    app.include_router(agents_router, prefix=api_prefix)
    app.include_router(evals_router, prefix=api_prefix)
    return app


def run() -> None:
    """console script 入口:rag-http。"""
    settings = get_settings()
    setup_logging("rag-http", settings.log_level)
    uvicorn.run(
        create_app(),
        host="0.0.0.0",
        port=settings.port,
        log_level=settings.log_level.lower(),
        timeout_graceful_shutdown=10,
    )
