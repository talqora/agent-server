# game-server —— AI 生成互动 H5 小游戏服务

> 立项依据:`apps/docs/智能体题材探索/01c-AI生成互动H5小游戏-技术分析.md`
> 一句话:输入一句自然语言("做个答题闯关,中秋主题"),输出一个**可运行、可试玩、可分享**的 H5 互动小游戏,且生成过程**全程可验证、可回放**。
> 当前进度:**P0 骨架已立项**——单机制族(答题闯关 quiz)闭环:服务装配、机制族模板库、规格生成、骨架填充、L1 静态校验、事件溯源、SSE 进度流、产物试玩全部就位;Playwright 沙箱(L2/L3)代码已备,待 P1 启用。

## 文档地图

- **技术方案(开发级,按模块)**:`docs/技术方案/`
  - `00-总体架构与模块划分`｜`01-机制族模板库`｜`02-规格生成与骨架填充`｜`03-分层验证与浏览器沙箱`｜`04-生成编排、修复循环与事件协议`｜`05-服务装配、数据层与部署`
  - 规则:**先写方案文档,再开发**;方案过时即更新。
- **开发记录(卡点/问题/优化复盘)**:`docs/开发记录/`
  - `debug/`(bug 与排查)｜`优化/`(取舍与重构);**分点分文档**,规则见其 README。

## 为什么是机制族(核心设计)

LLM **只做"填钩子"**(题目/主题/参数的 JSON),不写游戏循环、不写渲染、不写状态机:

```
机制族(封闭集合) ──三件套──▶ 骨架代码(稳定,禁止生成) + 钩子契约(JSON schema) + 断言集(确定性)
```

- 跨文件一致性问题被"稳定骨架"消灭在源头;
- 分类可靠(封闭集合好分类)、生成可控(schema 硬校验)、验证可断言(每类机制自带断言集);
- 机制族可渐进扩展:先跑通 quiz,再逐个加(抽奖/反应点击/网格消除…)。

## 完整业务流程图

```mermaid
flowchart TD
    U["用户"] -->|"POST /api/game/generate<br/>一句话需求"| API["game-http:3102"]
    API -->|"create_run(queued)<br/>+ 入队 Pulsar"| QUEUE[("Pulsar<br/>game-runs")]
    QUEUE --> WORKER["game-worker<br/>RunProcessor"]
    WORKER -->|"run_started"| EV[("事件溯源<br/>PG run_events + Redis 广播")]
    WORKER --> GEN["SpecGenerator<br/>LLM 机制族路由 + 参数抽取"]
    GEN -->|"JSON 解析/schema 校验失败"| RETRY{"重试 &lt; 3 次?"}
    RETRY -->|"是,错误喂回 LLM"| GEN
    RETRY -->|"否"| FAIL["run_failed"]
    GEN -->|"GameSpec 规格"| FILL["TemplateFiller<br/>注入 quiz 骨架 → 单文件 HTML"]
    FILL --> L1{"L1 静态校验<br/>config 回读/锚点/自包含"}
    L1 -->|"失败"| FIX{"修复轮数 &lt; 上限?"}
    FIX -->|"是"| GEN
    FIX -->|"否"| BASE["回退模板基线 config<br/>(内置必过 L1)"]
    BASE --> L1
    L1 -->|"通过"| LEVELS{"开启 L2/L3?<br/>GAME_VERIFY_LEVELS"}
    LEVELS -->|"是(P1)"| SB["Playwright 沙箱<br/>无外网/超时隔离"]
    SB -->|"console 错误<br/>或断言失败"| FAIL
    SB -->|"通过"| PUB
    LEVELS -->|"否(P0)"| PUB["产物落盘<br/>artifacts/&#123;runId&#125;/index.html"]
    PUB -->|"run_completed<br/>+ playUrl"| EV
    EV -.->|"SSE 实时推送<br/>(断线补发)"| API
    API -->|"GET /api/game/games/:id/play"| PLAY["手机扫码<br/>即点即玩"]
```

## 目录结构

```
apps/game-server/
├── pyproject.toml / .env.example / README.md
├── alembic.ini / alembic/              # 迁移(game schema:users/runs/run_events)
├── src/game_server/
│   ├── main.py / worker.py             # 双角色入口(game-http / game-worker)
│   ├── settings.py / context.py        # 配置 + 核心上下文(无 Milvus,更轻)
│   ├── deps.py / errors.py             # FastAPI 依赖与统一错误
│   ├── db/                             # ORM 模型 + agent-core 端口适配器
│   ├── mechanisms/                     # ★ 技术核心(机制族层)
│   │   ├── registry.py                 #   封闭集合 + 三件套注册表
│   │   ├── spec.py / specgen.py        #   规格 schema / LLM 规格生成(重试)
│   │   ├── fill.py                     #   骨架填充(占位符注入 + 转义安全)
│   │   ├── verify.py                   #   L1 静态校验(确定性)
│   │   └── sandbox.py                  #   L2/L3 Playwright 沙箱(P1,延迟导入)
│   ├── templates/quiz/                 # ★ 机制族资产(核心资产,非代码)
│   │   ├── skeleton.html               #   稳定骨架:状态机+渲染+计分,禁止 LLM 触碰
│   │   └── asserts.json                #   断言集(L2 静态部分)
│   └── modules/
│       ├── health/router.py            #   GET /api/health
│       ├── game/                         #   生成业务:router/service/schemas
│       └── runs/processor.py           #   队列消费(kind=game 分派)
└── tests/                              # 离线单测(spec/fill/verify/断言集)
```

## 复用 / 新增清单(对齐技术分析 §7)

| 直接复用(agent-core 零改动) | 新增(本项目工作量) |
|---|---|
| `RunEngine` 事件溯源 + SSE 补发 | `modules/game/` 生成业务模块 |
| `RunJobProducer/Consumer`(Pulsar) | **机制族模板库**(骨架+钩子+断言集) |
| `LlmClient`(OpenAI 兼容) | **Playwright 沙箱**(L2/L3,代码已备) |
| 多租户 + JWKS 鉴权 | **分层验证器** + 修复循环 + 基线回退 |
| HTTP 装配/路由模式(照搬 rag) | 产物落盘 + 分享链接(P2 换对象存储) |

## 命名空间(多服务纪律)

| 资源 | 取值 |
|---|---|
| PG schema | `game`(与 rag 同库不同 schema) |
| Pulsar topic | `game-runs` / 订阅 `game-worker` |
| Redis 频道前缀 | `game:`(service_name 决定) |
| HTTP 端口 | `3102`(路由前缀 `/api/game/*`,P1 加 nginx location) |
| 队列 kind | `game`(game_server/mechanisms/kinds.py) |

## 本地开发

```bash
make game-dev            # 一键:env + 依赖 + 中间件 + 迁移 + game-http/game-worker
# 另开终端
make llm-stub            # 无 Ollama/API key 时的协议级 LLM stub(含 game 规格确定性输出)
# 核心链路冒烟(不依赖中间件,自起 stub:LLM→规格→填充→L1)
make game-smoke            # = uv run python apps/game-server/tools/game_smoke.py
# 验证(离线,不依赖中间件)
cd apps/game-server && uv run pytest
```

**冒烟链路**(需要 llm-stub 或真实 LLM):

1. `POST /api/game/generate {"prompt":"做个答题闯关,中秋主题"} → 202 {runId}`
2. `GET /api/game/runs/{runId}/stream`(SSE):`run_started → mechanism_routed → spec_generated → verify_l1_passed → code_generated(playUrl) → run_completed`
3. `GET /api/game/games/{runId}/play` → 手机可玩的单文件 HTML(答题 → 得分 → 结算 → 再来一次)

## 里程碑

| 阶段 | 状态 | 内容 |
|---|---|---|
| **P0 骨架(立项)** | ✅ 已就位 | 服务装配 + quiz 机制族三件套 + 规格生成 + 填充 + L1 + 修复循环/基线回退 + 事件流/SSE + 产物试玩 |
| P0 收尾 | ✅ 完成 | llm-stub 规格 stub + temperature=0 + 冒烟/e2e 脚本 + **真实模型(Ollama qwen2.5:7b)联调通过** + 前端独立 /game 页面 e2e 全流程(生成→试玩→结算) |
| **P1(+2 周)** | ⬜ 骨架已备 | 开启 L2/L3:`GAME_VERIFY_LEVELS=l1,l2,l3` + `playwright install chromium`;失败修复循环演示 |
| **P2(+2 周)** | ⬜ | 事件溯源回放 UI;扩 2-3 个机制族;20-50 条评测集 + 指标看板;产物对象存储 |

## 验收标准(评测指标,对齐技术分析 §9)

| 指标 | 目标 |
|---|---|
| 生成成功率 | ≥ 90% |
| 一次通过率(无需修复即过 L3) | ≥ 60% |
| 修复后通过率 | ≥ 90% |
| 平均修复轮数 | ≤ 2 |
| 规格合规率(schema 硬校验) | 100% |

## 待办 / 已知取舍(骨架阶段)

- [ ] proto 契约化(`ourchat/game/v1`):当前 HTTP 层用 pydantic + dict 响应
- [x] `LlmClient` 支持 `temperature` 参数,规格生成固定 `temperature=0`
- [x] llm-stub 支持 game 规格的确定性输出 + `apps/game-server/tools/game_smoke.py` 核心链路冒烟
- [ ] 产物目录本地盘 → P2 对象存储/共享卷(HTTP 与 worker 分离部署需共享存储)
- [ ] docker compose 生产角色 / CI 部署条目(见 `_template` 清单第 6 条)
- [ ] 沙箱加固:资源配额、页面级超时细粒度(当前:无外网导航 + set_content + 超时)
- [ ] specgen 重试路径已测,llm-stub 的"首轮非法→修正"路径待补端到端用例
