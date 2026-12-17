# rag-server 工具脚本

旧单助手/群助手时代的 e2e 脚本(`e2e_test.py` / `e2e_jwks_test.py` / `e2e_files_test.py` /
`scaling_test.py` / `e2e_bridge_test.py`)随旧模块一并删除;新的用户自建 Agent 端到端脚本在
talqora 仓库 `web/e2e/17-user-agent.mjs`(覆盖面板创建/要求与知识/群邀请/@ 应答/停用启用/移出/删除,
需 web:5173、biz:3007、gateway:8090、rag-http:3101、rag-worker 已启动)。当前质量门禁见仓库根
README / Makefile 的 `pytest`、`ruff`、`mypy` 命令。

评测数据集构建脚本:
- `fetch_backend_expert_so.py`: 抓取 Stack Overflow 后端主题高票问答构建 `eval_datasets/backend-expert-so-v1`(116 篇,CC BY-SA 4.0,旧基线保留)。
- `fetch_backend_expert_zh_docs.py`: 从 6 个权威开源项目中文官方文档固定 commit 构建 `eval_datasets/backend-expert-zh-docs-v1`(155 篇,约 91 万字符),生成 `corpus.jsonl`/`documents/*.txt`/provenance/许可证声明,支持 `--upload-only` 镜像到 COS(本地 LocalStack S3)。
- 对应真实群聊端到端实验脚本:`talqora/web/e2e/22-backend-expert-group-experiment.mjs`,评测记录与存档见 `docs/评测/评测记录/261217群聊端到端实测/`。
