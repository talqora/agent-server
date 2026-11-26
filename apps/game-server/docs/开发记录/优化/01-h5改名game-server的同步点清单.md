# 01 — h5 → game-server 改名同步复盘

> 时间:2026-11-26｜类型:重命名重构｜范围:目录/包/命名空间/入口/文档全量同步

## 背景

服务定位是"AI 生成互动 H5 小游戏",最初立项命名 `h5-server`;后续定名 `game-server`(H5 是产物形态,game 才是服务域)。目录改名后,内部包名、命名空间、入口、路由仍是 `h5_*`,需要全量同步。

## 同步点清单(共 12 类)

| # | 命名点 | 改前 → 改后 | 位置 |
|---|---|---|---|
| 1 | 目录/包 | `apps/h5-server/`、`src/h5_server/` → `apps/game-server/`、`src/game_server/` | 目录 |
| 2 | 业务模块 | `modules/h5/` → `modules/game/` | 目录 |
| 3 | console 入口 | `h5-http`/`h5-worker` → `game-http`/`game-worker` | pyproject scripts |
| 4 | Python 标识符 | `H5Spec`/`H5GenerationService`/`RUN_JOB_KIND_H5` → `GameSpec`/`GameGenerationService`/`RUN_JOB_KIND_GAME` | 全仓 |
| 5 | PG schema | `h5` → `game` | models/migration |
| 6 | Pulsar | `h5-runs`/`h5-worker` → `game-runs`/`game-worker` | settings/.env |
| 7 | Redis 前缀 | service_name `h5` → `game` | settings |
| 8 | HTTP 路由 | `/api/h5/*` → `/api/game/*`(含 docstring 里的路径) | router |
| 9 | 配置项 | `h5_verify_levels` 等 5 个字段 + `H5_*` 环境变量 → `game_*`/`GAME_*` | settings/.env.example |
| 10 | 队列 kind 值 | `"h5"` → `"game"`(入库/入队消息的值,历史数据无兼容负担:未上生产) | kinds.py |
| 11 | Makefile | `h5-env/h5-dev/h5-start/h5-stop`、`H5_APP_DIR`、`/tmp/h5-*` 日志 → `game-*` | 仓库根 |
| 12 | 工作区注册 | 根 pyproject members/testpaths/mypy 路径、uv.lock(uv sync 重生成) | 仓库根 |

## 保留不改(判定原则)

**产物层契约**是生成物内部的稳定协议,与"服务叫什么"无关,改名不应破坏:

- `window.__H5_STATE__`(沙箱状态契约)、`h5-config` 注入块、`__H5_TITLE__`/`__H5_CONFIG__` 占位符;
- 产品/文档中的"H5 小游戏"表述(HTML5 产物形态);
- 端口 3102(资源分配与改名无关)。

判定原则一句话:**服务命名空间(服务怎么注册/隔离/部署)跟着服务名走;产物格式(生成什么)跟着产物协议走**。

## 执行与验证

- 批量替换用 sed 分层做(先长标识符后短词),改完 `grep -rn "h5"` 复查残留;
- 中途两个易错点:① `@router.post("/h5/generate")` 这类**不带 `/api` 前缀**的路由路径,首轮 sed 规则漏掉;② Makefile 变量替换时一度把 `H5_APP_DIR` 错写成指向 rag-server,复查时纠正;
- 验证:`uv run pytest -q`(50 通过)+ `ruff check` + `mypy apps/game-server/src packages/agent-core/src` 全绿;`uv sync` 后 uv.lock 由 h5-server 正确切换为 game-server。

## 教训

1. **改名要给 grep 复查留清单**:sed 批量替换后必须用排除式 grep(`grep h5 | grep -v 保留词`)人工过一遍,本次两个漏网点都是复查抓出来的;
2. **迁移未上生产是改名成本最低的窗口期**——初始 migration 文件直接改 schema 名即可,无需兼容旧数据;若已上生产,则需要"新 schema + 数据迁移"两段式。
