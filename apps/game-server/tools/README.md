# game-server 工具脚本

| 脚本 | 用途 | 运行 |
|---|---|---|
| `game_smoke.py` | 核心链路冒烟:自起 llm-stub → LLM 规格 → 填充 → L1(不依赖中间件) | `make game-smoke` |
| `game_e2e_web.py` | 前端 e2e:Playwright 走 注册→登录→智能体→生成→试玩→游玩结算 | `make game-e2e` |

前置(仅 e2e):talqora web(https://localhost:5173)+ biz(:3007)+ game 双角色 + llm-stub。
共享的 `llm-stub` 是仓库全局工具,在仓库根 `tools/llm_stub.py`(`make llm-stub`)。
