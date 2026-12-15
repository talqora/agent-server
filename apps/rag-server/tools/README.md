# rag-server 工具脚本

旧单助手/群助手时代的 e2e 脚本(`e2e_test.py` / `e2e_jwks_test.py` / `e2e_files_test.py` /
`scaling_test.py` / `e2e_bridge_test.py`)随旧模块一并删除;新的用户自建 Agent 端到端脚本在
talqora 仓库 `web/e2e/17-user-agent.mjs`(覆盖面板创建/要求与知识/群邀请/@ 应答/停用启用/移出/删除,
需 web:5173、biz:3007、gateway:8090、rag-http:3101、rag-worker 已启动)。当前质量门禁见仓库根
README / Makefile 的 `pytest`、`ruff`、`mypy` 命令。
