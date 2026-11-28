# game-server —— AI 生成互动 H5 小游戏服务

> 立项依据:`apps/docs/智能体题材探索/01c-AI生成互动H5小游戏-技术分析.md`
> 一句话:输入一句自然语言("做个答题闯关,中秋主题"),输出一个**可运行、可试玩、可分享**的 H5 互动小游戏,且生成过程**全程可验证、可回放**。
> 当前进度:**P1 构件化改造完成**——quiz 迁入构件库 + 编排运行时 + 描述 DSL 生成已落地:LLM 只生成游戏描述(构件选择 × 编排 × 规则 × 内容),框架按描述装配出单文件可玩产物,五层约束(L0-L4)全程可验证、可回放。

## 文档地图

- **技术方案(开发级,按模块)**:`docs/技术方案/`
  - `00-总体架构与模块划分`｜`01-游戏构件库与描述DSL`｜`02-游戏描述生成与产物合成`｜`03-约束驱动验证与沙箱`｜`04-生成编排、修复循环与事件协议`｜`05-服务装配、数据层与部署`｜`06-多轮交互、自优化与运行观测`
  - 规则:**先写方案文档,再开发**;方案过时即更新。
  - 设计理念:**不限制模板**——用户按意愿生成任意游戏;框架核心是"构件 × 编排 × 规则 × 内容"的方法论与五层约束(L0-L4),保证满足用户要求的同时把游戏做好。
- **开发记录(卡点/问题/优化复盘)**:`docs/开发记录/`
  - `debug/`(bug 与排查)｜`优化/`(取舍与重构);**分点分文档**,规则见其 README。

## 核心设计理念:不限制模板,靠方法论与约束做好任意游戏

LLM 不写代码,只生成一份**游戏描述 DSL**(构件选择 × 编排 × 规则 × 内容),框架按描述装配出
单文件可玩产物:

```
任意游戏 = 玩法构件(稳定实现) × 编排(LLM 自由) × 规则(受控表达式) × 内容(LLM 生成)
质量保证 = 五层约束:L0 表达(schema) → L1 一致性(静态) → L2 运行时 → L3 可玩性(按描述推导断言) → L4 修复兜底
```

- **满足用户意愿**:构件库开放增长(quiz/click/wheel…),组合空间覆盖绝大多数轻互动游戏;
- **把游戏做好**:自由度落在强类型描述里,越界即被约束拒绝;验证断言从描述动态推导;
- **渐进落地**:当前 quiz 为第一个构件(现有代码即参考实现),P1 构件化改造 → P2 加构件。

## 完整业务流程图

```mermaid
flowchart TD
    U["用户"] -->|"POST /api/game/generate<br/>一句话需求"| API["game-http:3102"]
    API -->|"create_run(queued)<br/>+ 入队 Pulsar"| QUEUE[("Pulsar<br/>game-runs")]
    QUEUE --> WORKER["game-worker<br/>RunProcessor"]
    WORKER -->|"run_started"| EV[("事件溯源<br/>PG run_events + Redis 广播")]
    WORKER --> GEN["描述生成器<br/>LLM 构件选择 + 编排 + 规则 + 内容"]
    GEN -->|"L0 schema 校验失败"| RETRY{"重试 &lt; 3 次?"}
    RETRY -->|"是,错误喂回 LLM"| GEN
    RETRY -->|"否"| FAIL["run_failed"]
    GEN -->|"GameDesc 描述"| FILL["Assembler<br/>构件装配 + 编排运行时 → 单文件 HTML"]
    FILL --> L1{"L0/L1 静态约束<br/>schema/构件图闭合/自包含"}
    L1 -->|"失败"| FIX{"修复轮数 &lt; 上限?"}
    FIX -->|"是"| GEN
    FIX -->|"否"| BASE["回退单构件基线描述<br/>(必过 L1)"]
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
│   ├── mechanisms/                     # ★ 技术核心(构件库 + 描述 DSL 层)
│   │   ├── dsl.py                      #   游戏描述 DSL schema(方法论载体)
│   │   ├── expr.py                     #   受控表达式解析器(与产物求值器同语法)
│   │   ├── registry.py                 #   构件注册表(开放增长,构建期注册)
│   │   ├── specgen.py                  #   LLM 生成游戏描述(构件清单 + L0 校验重试)
│   │   ├── assembler.py                #   描述 → 单文件产物(构件装配 + 运行时注入)
│   │   ├── verify.py                   #   L0/L1 静态校验(含描述级 verify_l1_desc)
│   │   ├── sandbox.py                  #   L2/L3 Playwright 沙箱(按描述推导断言)
│   │   └── components/quiz/            #   构件库:quiz 答题闯关(第一个构件)
│   ├── templates/                      # ★ 构件资产(核心资产,非代码)
│   │   ├── runtime/                    #   编排运行时(事件总线/状态机/rules 求值)
│   │   ├── quiz/                       #   quiz 构件渲染(quiz.js/quiz.css/asserts.json)
│   │   └── shell.html                  #   单文件产物骨架(装配器注入填充)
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

## Docker 部署(与 rag-server 同机)

| 文件 | 作用 |
|---|---|
| `apps/game-server/Dockerfile` | 双角色单镜像(默认 CMD 迁移+game-http;worker 覆盖 command) |
| `docker/docker-compose.prod.yml` | `game-http`(:3102, healthcheck) + `game-worker`;共用 postgres/redis/pulsar(独立 schema=game、topic=game-runs);产物落 `game_storage` 卷 |
| `docker/ci-deploy.sh` | .env 生成需注入 **`GAME_LLM_API_KEY`**(必填,DeepSeek key;与 rag 的 `LLM_API_KEY` 分开) |
| `.github/workflows/deploy.yml` | scp 源已含 `apps/game-server` |
| talqora `docker/nginx/conf.d/default.conf` | 新增 `location = /game`(SPA)+ `location /game/` 反代到 `agent-game-http:3102`(SSE 关缓冲) |

**构建/启动**(服务器):
```bash
cd /opt/agent-server/docker
docker compose -f docker-compose.prod.yml build game-http   # 本地构建,不跨墙
docker compose -f docker-compose.prod.yml up -d game-http game-worker
```

**生产环境变量**(compose 锚点 `x-game-app-env`,均可经 .env 覆盖):
`GAME_LLM_API_KEY`(必填)/ `GAME_LLM_PROVIDER`(默认 deepseek)/ `GAME_LLM_CHAT_MODEL`(默认 deepseek-chat)/
`GAME_VERIFY_LEVELS`(默认 l1;L2/L3 需镜像内装浏览器,见 Dockerfile 注释)/ `OAUTH_JWKS_URI`(默认经 oc-shared 直连 our-chat-biz)。

**跨仓契约**:nginx 的 upstream 容器名 `agent-game-http` 与 compose 的 `container_name` 必须一致;前端生产 `VITE_GAME_API_BASE={origin}/game/api`。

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
| **P1(+2 周)** | ✅ 完成 | **构件化改造**:quiz 迁入构件库 + 编排运行时 + 描述 DSL 生成;L2/L3 沙箱按描述推导断言;五层约束(L0-L4)闭环 |
| 多轮交互(P0.5) | ✅ 已实现 | 会话制多轮对话修改(规格演化)+ 每轮自验证闭环 + 前端对话面板/三栏布局/终端占位,详见 `docs/技术方案/06` |
| **P2(+2 周)** | ⬜ 进行中 | ✅ click(打地鼠)+ wheel(抽奖转盘)构件 + 组合编排(答题抽奖)已通;剩余:事件溯源回放 UI、match 构件、20-50 条评测集 + 指标看板、产物对象存储 |

## 验收标准(评测指标,对齐技术分析 §9)

| 指标 | 目标 |
|---|---|
| 生成成功率 | ≥ 90% |
| 一次通过率(无需修复即过 L3) | ≥ 60% |
| 修复后通过率 | ≥ 90% |
| 平均修复轮数 | ≤ 2 |
| 规格合规率(schema 硬校验) | 100% |

## 待办 / 已知取舍(P2)

- [ ] proto 契约化(`ourchat/game/v1`):当前 HTTP 层用 pydantic + dict 响应
- [ ] **扩 2-3 个构件**(点击反应/抽奖转盘/匹配)验证组合编排;组合描述的组合断言 e2e
- [ ] **跨构件 started 断言**:运行时 `components.<id>.started` 已暴露,但 L3 断言器尚未覆盖多构件"非首构件按需启动"语义
- [ ] **按需启动的孤立检查收紧**:`verify_l1_desc` 当前"首个构件=初始入口"恒过,P2 补全"按需启动"语义后再收紧孤立构件检查
- [ ] 产物目录本地盘 → 对象存储/共享卷(HTTP 与 worker 分离部署需共享存储)
- [ ] 底部终端面板接入 `run_events` 渲染为终端行(当前为占位,见 `docs/技术方案/06`)
- [ ] docker compose 生产角色 / CI 部署条目(见 `_template` 清单第 6 条)
- [ ] 沙箱加固:资源配额、页面级超时细粒度(当前:无外网导航 + set_content + 超时)
- [ ] llm-stub 的"首轮非法→修正"路径补端到端用例(specgen 重试路径已测)
