#!/usr/bin/env bash
# CI(ssh-action)在服务器执行的部署编排:生成 .env → 后台(脱离 SSH 会话)构建并 up → 轮询结果。
#
# 为何后台 + 轮询:runner(海外)→服务器(国内)的 SSH 在几分钟长构建期间易被 GFW 重置(此前实测部署在第 8s
#   就掉线、但 build 其实在服务器孤儿续跑)。这里把 build+up 用 setsid 脱离 SSH 会话(断连也跑完),
#   再轮询结果文件 deploy.rc;轮询期每 10s tail 一次 deploy.log,既给可见进度,也让 SSH 通道保持有流量、
#   降低空闲被重置的概率。会话即便仍被重置,build 也不丢(只是这步显示失败)。
#
# 机密由 ssh-action 经 envs 注入到本脚本环境(不硬编码)。须在 compose 所在的 docker/ 目录下执行。
set -euo pipefail
cd "$(dirname "$0")"

# 共享网络（与 our-chat 互通）：不存在则建（幂等）
docker network inspect oc-shared >/dev/null 2>&1 || docker network create oc-shared

# Agent 原始文档对象存储(COS/S3 兼容私有桶):优先用独立 DOCUMENT_S3_* 变量,
# 未显式配置时复用已有私有 COS 桶配置(MILVUS_COS_*),用 agent-documents/ 前缀与 Milvus 对象隔离;
# endpoint 去掉 :443 后缀(boto3 不需要,避免签名 Host 带默认端口).
DOCUMENT_S3_ENDPOINT_VALUE="${DOCUMENT_S3_ENDPOINT:-${MILVUS_COS_ENDPOINT:-}}"
DOCUMENT_S3_ENDPOINT_VALUE="${DOCUMENT_S3_ENDPOINT_VALUE%:443}"
case "$DOCUMENT_S3_ENDPOINT_VALUE" in
  ""|http://*|https://*) ;;
  *) DOCUMENT_S3_ENDPOINT_VALUE="https://${DOCUMENT_S3_ENDPOINT_VALUE}" ;;
esac
DOCUMENT_S3_REGION_VALUE="${DOCUMENT_S3_REGION:-${MILVUS_COS_REGION:-}}"
DOCUMENT_S3_BUCKET_VALUE="${DOCUMENT_S3_BUCKET:-${MILVUS_COS_BUCKET:-}}"
DOCUMENT_S3_ACCESS_KEY_VALUE="${DOCUMENT_S3_ACCESS_KEY:-${MILVUS_COS_ACCESS_KEY:-}}"
DOCUMENT_S3_SECRET_KEY_VALUE="${DOCUMENT_S3_SECRET_KEY:-${MILVUS_COS_SECRET_KEY:-}}"

# —— 生成 .env（仅机密/环境相关；通用默认在 compose）。空值的可选项不写入，留 compose 默认 ——
{
  # 代码版本：评测 eval_spec 依赖 GIT_SHA 记录代码版本，缺失会记 NOT_VERIFIED
  echo "GIT_SHA=${GIT_SHA:-}"
  echo "POSTGRES_USER=${POSTGRES_USER:-agent}"
  echo "POSTGRES_DB=${POSTGRES_DB:-agent_server}"
  echo "POSTGRES_PASSWORD=${POSTGRES_PASSWORD:?POSTGRES_PASSWORD 未设置}"
  # JWT_SECRET 与 our-chat 共享:空值会让生产退回到 dev-secret 默认,必须硬失败。
  echo "JWT_SECRET=${JWT_SECRET:?JWT_SECRET 未设置}"
  echo "LLM_API_KEY=${LLM_API_KEY:?LLM_API_KEY 未设置}"
  # [2026-12-13 下线] 游戏模块不再部署，以下 GAME_* 不再写入 .env。
  # 恢复游戏模块时取消注释，并让 .github/workflows/deploy.yml 重新注入 GAME_LLM_API_KEY。
  # echo "GAME_LLM_API_KEY=${GAME_LLM_API_KEY:?GAME_LLM_API_KEY 未设置}"
  # [ -n "${GAME_LLM_PROVIDER:-}" ] && echo "GAME_LLM_PROVIDER=${GAME_LLM_PROVIDER}"
  # [ -n "${GAME_LLM_CHAT_MODEL:-}" ] && echo "GAME_LLM_CHAT_MODEL=${GAME_LLM_CHAT_MODEL}"
  echo "OAUTH_ISSUER=${OAUTH_ISSUER}"
  echo "MILVUS_COS_ENDPOINT=${MILVUS_COS_ENDPOINT}"
  echo "MILVUS_COS_ACCESS_KEY=${MILVUS_COS_ACCESS_KEY}"
  echo "MILVUS_COS_SECRET_KEY=${MILVUS_COS_SECRET_KEY}"
  echo "MILVUS_COS_BUCKET=${MILVUS_COS_BUCKET}"
  echo "MILVUS_COS_REGION=${MILVUS_COS_REGION:?MILVUS_COS_REGION 未设置}"
  # 文档原始文件私有 COS(S3 兼容);必填,空值启动拒绝
  echo "DOCUMENT_S3_ENDPOINT=${DOCUMENT_S3_ENDPOINT_VALUE:?DOCUMENT_S3_ENDPOINT/MILVUS_COS_ENDPOINT 未设置}"
  echo "DOCUMENT_S3_REGION=${DOCUMENT_S3_REGION_VALUE:?DOCUMENT_S3_REGION/MILVUS_COS_REGION 未设置}"
  echo "DOCUMENT_S3_BUCKET=${DOCUMENT_S3_BUCKET_VALUE:?DOCUMENT_S3_BUCKET/MILVUS_COS_BUCKET 未设置}"
  echo "DOCUMENT_S3_ACCESS_KEY=${DOCUMENT_S3_ACCESS_KEY_VALUE:?DOCUMENT_S3_ACCESS_KEY/MILVUS_COS_ACCESS_KEY 未设置}"
  echo "DOCUMENT_S3_SECRET_KEY=${DOCUMENT_S3_SECRET_KEY_VALUE:?DOCUMENT_S3_SECRET_KEY/MILVUS_COS_SECRET_KEY 未设置}"
  echo "DOCUMENT_S3_PREFIX=${DOCUMENT_S3_PREFIX:-agent-documents/}"
  echo "DOCUMENT_S3_FORCE_PATH_STYLE=${DOCUMENT_S3_FORCE_PATH_STYLE:-false}"
  [ -n "${MILVUS_VECTOR_SIZE:-}" ] && echo "MILVUS_VECTOR_SIZE=${MILVUS_VECTOR_SIZE}"
  [ -n "${LLM_PROVIDER:-}" ]       && echo "LLM_PROVIDER=${LLM_PROVIDER}"
  [ -n "${LLM_BASE_URL:-}" ]       && echo "LLM_BASE_URL=${LLM_BASE_URL}"
  [ -n "${LLM_CHAT_MODEL:-}" ]     && echo "LLM_CHAT_MODEL=${LLM_CHAT_MODEL}"
  [ -n "${LLM_EMBED_MODEL:-}" ]    && echo "LLM_EMBED_MODEL=${LLM_EMBED_MODEL}"
  # embedding 端点/密钥分离(chat 用 DeepSeek、向量用通义千问 DashScope 时必填)
  [ -n "${LLM_EMBED_BASE_URL:-}" ] && echo "LLM_EMBED_BASE_URL=${LLM_EMBED_BASE_URL}"
  [ -n "${LLM_EMBED_API_KEY:-}" ]  && echo "LLM_EMBED_API_KEY=${LLM_EMBED_API_KEY}"
  # token 计费:与 talqora biz 共享的内部令牌。空值会让 agent-server 调 biz 的
  # /api/internal/billing/* 全量 401 → fail-open 放行、用量永远不落库(计费恒为 0),
  # 故必须硬失败。BIZ_BILLING_BASE_URL 默认走 compose(http://our-chat-biz:3007)。
  echo "BILLING_INTERNAL_TOKEN=${BILLING_INTERNAL_TOKEN:?BILLING_INTERNAL_TOKEN 未设置(需与 talqora biz 一致)}"
  # Agent 桥接共享令牌:与 talqora biz 的 AGENT_SERVER_TOKEN 必须一致;空值会让创建 Agent 502、
  # 群 @ webhook 全量 401,故与计费令牌一样硬失败。
  echo "AGENT_INTERNAL_TOKEN=${AGENT_INTERNAL_TOKEN:?AGENT_INTERNAL_TOKEN 未设置(需与 talqora 的 AGENT_SERVER_TOKEN 一致)}"
  # ── 向量集合 / 知识检索模型与参数(2026-12-25 补齐生产显式配置;默认保持旧链路) ──
  echo "MILVUS_COLLECTION=${MILVUS_COLLECTION:-knowledge_base_chunks}"
  echo "RAG_TOP_K=${RAG_TOP_K:-6}"
  echo "KNOWLEDGE_RETRIEVAL_MODE=${KNOWLEDGE_RETRIEVAL_MODE:-dense}"
  echo "KNOWLEDGE_CANDIDATE_K=${KNOWLEDGE_CANDIDATE_K:-0}"
  echo "KNOWLEDGE_INDEX_VERSION=${KNOWLEDGE_INDEX_VERSION:-v1}"
  echo "KNOWLEDGE_COLLECTION_V2=${KNOWLEDGE_COLLECTION_V2:-knowledge_base_chunks_v2}"
  echo "KNOWLEDGE_BM25_ANALYZER=${KNOWLEDGE_BM25_ANALYZER:-english}"
  echo "KNOWLEDGE_CHUNKER_VERSION=${KNOWLEDGE_CHUNKER_VERSION:-splitter-v1}"
  echo "KNOWLEDGE_PARSER_VERSION=${KNOWLEDGE_PARSER_VERSION:-builtin-v1}"
  echo "KNOWLEDGE_INCLUDE_TITLE=${KNOWLEDGE_INCLUDE_TITLE:-false}"
  echo "KNOWLEDGE_INCLUDE_SECTION_PATH=${KNOWLEDGE_INCLUDE_SECTION_PATH:-false}"
  echo "KNOWLEDGE_MAX_CHUNKS_PER_DOC=${KNOWLEDGE_MAX_CHUNKS_PER_DOC:-0}"
  echo "KNOWLEDGE_PACKING_ENABLED=${KNOWLEDGE_PACKING_ENABLED:-false}"
  echo "KNOWLEDGE_QUERY_REWRITE_MODE=${KNOWLEDGE_QUERY_REWRITE_MODE:-rule}"
  echo "KNOWLEDGE_QUERY_REWRITE_MODEL=${KNOWLEDGE_QUERY_REWRITE_MODEL:-deepseek-chat}"
  echo "KNOWLEDGE_RERANK_ENABLED=${KNOWLEDGE_RERANK_ENABLED:-false}"
  echo "KNOWLEDGE_RERANK_PROVIDER=${KNOWLEDGE_RERANK_PROVIDER:-dashscope}"
  echo "KNOWLEDGE_RERANK_MODEL=${KNOWLEDGE_RERANK_MODEL:-qwen3-rerank}"
  echo "KNOWLEDGE_RERANK_BASE_URL=${KNOWLEDGE_RERANK_BASE_URL:-https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank}"
  [ -n "${KNOWLEDGE_RERANK_API_KEY:-}" ] && echo "KNOWLEDGE_RERANK_API_KEY=${KNOWLEDGE_RERANK_API_KEY}"
  echo "KNOWLEDGE_RERANK_TOP_N=${KNOWLEDGE_RERANK_TOP_N:-50}"
  echo "KNOWLEDGE_RERANK_TIMEOUT_MS=${KNOWLEDGE_RERANK_TIMEOUT_MS:-2000}"
  echo "KNOWLEDGE_RERANK_FAIL_OPEN=${KNOWLEDGE_RERANK_FAIL_OPEN:-true}"
  # ── 群聊分层记忆流水线(默认开启;生产粒度见 settings.py 默认值) ──
  echo "GROUP_PIPELINE_ENABLED=${GROUP_PIPELINE_ENABLED:-true}"
  echo "RAW_INDEX_ENABLED=${RAW_INDEX_ENABLED:-true}"
  echo "SUMMARY_TREE_ENABLED=${SUMMARY_TREE_ENABLED:-true}"
  echo "FACTS_TIMELINE_ENABLED=${FACTS_TIMELINE_ENABLED:-true}"
  echo "THREADS_ENABLED=${THREADS_ENABLED:-true}"
  echo "L5_CONTEXT_V2_ENABLED=${L5_CONTEXT_V2_ENABLED:-true}"
  echo "GROUP_MESSAGE_INDEX_ENABLED=${GROUP_MESSAGE_INDEX_ENABLED:-true}"
  echo "GROUP_MESSAGE_INDEX_COLLECTION=${GROUP_MESSAGE_INDEX_COLLECTION:-group_message_chunks}"
  echo "GROUP_AGENT_MEMORY_MANAGE_ENABLED=${GROUP_AGENT_MEMORY_MANAGE_ENABLED:-true}"
  # ── 评测平台(v3 独立 worker + 独立裁判;EVAL_JUDGE_* 硬失败防同源自评) ──
  echo "EVAL_PULSAR_TOPIC=${EVAL_PULSAR_TOPIC:-rag-eval-runs}"
  echo "EVAL_PULSAR_SUBSCRIPTION=${EVAL_PULSAR_SUBSCRIPTION:-rag-eval-worker}"
  echo "EVAL_CASE_CONCURRENCY=${EVAL_CASE_CONCURRENCY:-3}"
  echo "EVAL_EMBED_CONCURRENCY=${EVAL_EMBED_CONCURRENCY:-8}"
  echo "EVAL_ANSWER_TEMPERATURE=${EVAL_ANSWER_TEMPERATURE:-0.0}"
  echo "EVAL_REQUIRE_INDEPENDENT_JUDGE=${EVAL_REQUIRE_INDEPENDENT_JUDGE:-true}"
  echo "EVAL_JUDGE_MODEL=${EVAL_JUDGE_MODEL:?EVAL_JUDGE_MODEL 未设置(需配置独立裁判模型)}"
  echo "EVAL_JUDGE_BASE_URL=${EVAL_JUDGE_BASE_URL:?EVAL_JUDGE_BASE_URL 未设置(独立裁判端点)}"
  echo "EVAL_JUDGE_API_KEY=${EVAL_JUDGE_API_KEY:?EVAL_JUDGE_API_KEY 未设置(独立裁判密钥)}"
} > .env
chmod 600 .env

# —— 后台(脱离 SSH 会话)跑 build+up;结果码落 deploy.rc ——
rm -f deploy.rc deploy.log
setsid bash -c 'bash deploy-build.sh >deploy.log 2>&1; echo $? >deploy.rc' </dev/null >/dev/null 2>&1 &
echo "build+up 已后台启动(脱离 SSH 会话,断连也会跑完);轮询结果中…"

rc=""
# 240 * 10s = 40min 上限(基础镜像/依赖层已缓存时通常几分钟内完成;首跑拉 milvus 等基础镜像偏久)
for _ in $(seq 1 240); do
  if [ -f deploy.rc ]; then rc="$(cat deploy.rc)"; break; fi
  sleep 10
  tail -n 3 deploy.log 2>/dev/null || true
done

echo "===== 部署日志末尾 ====="
tail -n 60 deploy.log 2>/dev/null || true
docker compose -f docker-compose.prod.yml ps || true

if [ "${rc}" = "0" ]; then
  echo "✅ agent-server 部署完成"
else
  echo "::error::部署未成功(rc=${rc:-TIMEOUT});见上方日志"
  exit 1
fi
