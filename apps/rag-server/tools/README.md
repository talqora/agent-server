# rag-server 工具脚本

| 脚本 | 用途 | 运行 |
|---|---|---|
| `e2e_test.py` | 全链路端到端(真实全栈:PG/Redis/Pulsar/Milvus + llm-stub) | `make e2e` |
| `e2e_jwks_test.py` | RS256/JWKS 联邦身份端到端(自起自停 :3104 实例与 JWKS 服务) | `uv run python apps/rag-server/tools/e2e_jwks_test.py` |
| `e2e_files_test.py` | 文件类型端到端(PDF/DOCX 真实解析 + 白名单拒绝) | `uv run python apps/rag-server/tools/e2e_files_test.py` |
| `scaling_test.py` | 独立扩缩容四条(跨副本 SSE/竞争消费/两层独立/滚动重启) | `make scaling` |

前置:中间件栈 + llm-stub + rag 双角色已启动(详见各脚本 docstring)。
共享的 `llm-stub` 是仓库全局工具,在仓库根 `tools/llm_stub.py`(`make llm-stub`)。
