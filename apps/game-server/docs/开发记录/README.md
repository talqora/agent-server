# 开发记录索引

> 规则:开发中遇到的卡点、问题、优化,**分点分文档**沉淀到这里;每篇固定结构:
> `现象 → 定位 → 修复 → 教训`。技术方案(`../技术方案/`)是"怎么设计",这里是"实际踩过什么"。

| 目录 | 内容 |
|---|---|
| `debug/` | 卡点、bug、排查过程 |
| `优化/` | 设计取舍、重构、工程化改进 |

## debug/(问题与卡点)

| 文档 | 一句话 |
|---|---|
| [01-L1校验的config结构陷阱](debug/01-L1校验的config结构陷阱.md) | 按"嵌套结构"取 `decoded["config"]` 永远取到 None,校验恒通过、篡改漏检 |
| [02-产物注入转义安全](debug/02-产物注入转义安全.md) | `__H5_TITLE__` 未转义,恶意标题可直接闭合 `<title>`(真实 XSS) |
| [03-规格生成重试的变量作用域](debug/03-规格生成重试的变量作用域.md) | 重试分支引用 try 内 `raw`,首次失败即 NameError 掩盖原始错误 |
| [04-mypy-strict下agent-core未类型化](debug/04-mypy-strict下agent-core未类型化.md) | 单跑服务目录报 33 个 import-untyped,正确跑法要连 agent-core 源码 |
| [05-LLM输出线格式的嵌套与扁平不一致](debug/05-LLM输出线格式的嵌套与扁平不一致.md) | stub 按产物格式臆测 LLM 输出格式,端到端必挂;契约要三方对齐 + 假件测试钉住 |
| [11-南京服务器首次部署的五连坑](debug/11-南京服务器首次部署的五连坑.md) | 跨仓库私有包 403 / 契约包版本没 bump / uv 在 Linux 卡死改 pip / AppleDouble 污染 / milvus endpoint 格式 |
| [06-前端接入联调问题清单](debug/06-前端接入联调问题清单.md) | Playwright 实测抓出 4 个 API 层测不到的问题(JWKS 缺配/worker 被杀/终态时序/环境噪音) |
| [07-右侧对话输入框被感知为不可用](debug/07-右侧对话输入框被感知为不可用.md) | disabled 态最易被感知为 bug:输入框永远可用,约束放发送时机(toast 引导) |
| [08-camelCase与snake_case契约不匹配](debug/08-camelCase与snake_case契约不匹配静默丢字段.md) | 前端 sessionId/后端 session_id 静默丢字段;请求侧 camelCase 必须加 pydantic alias |
| [09-产物运行时时序与前后端表达式解析器不一致](debug/09-产物运行时时序与前后端表达式解析器不一致.md) | `#app` 在脚本之后 + 前端求值器漏 `.` token,静态门禁全绿但浏览器不渲染 |
| [10-构件state_keys在registry重建时丢失](debug/10-构件state_keys在registry重建时丢失.md) | ComponentDef 加字段后 registry 重建漏传,导致 rules 状态键语义校验误报 |
| [11-旧session的latest_spec格式与新GameDesc不兼容](debug/11-旧session的latest_spec格式与新GameDesc不兼容.md) | latest_spec 从扁平 spec 换嵌套 desc,旧 session 成毒数据 + 无限重投 |
| [12-多题quiz沙箱点击撞上切题锁定期](debug/12-多题quiz沙箱点击撞上切题锁定期.md) | 断言连续同步点击撞上 300ms locked;AssertStep 加 wait_before_ms 对齐真实节奏 |
| [10-构件state_keys在registry重建时丢失](debug/10-构件state_keys在registry重建时丢失.md) | registry `_bind_template_dir` 重建 `ComponentDef` 漏传 `state_keys`,合法描述被 rules 状态键语义校验误判 |

## 优化/(取舍与重构)

| 文档 | 一句话 |
|---|---|
| [01-h5改名game-server的同步点清单](优化/01-h5改名game-server的同步点清单.md) | 目录改名要同步的 12 类命名点,以及"哪些该保留"的判定原则 |
| [02-修复循环与基线回退的取舍](优化/02-修复循环与基线回退的取舍.md) | 为什么 L1 失败走"喂回 LLM 重出规格"而不是"改代码";基线回退保证"总有可玩产物" |
| [03-前端拆分为独立gameView与真实模型接入](优化/03-前端拆分为独立gameView与真实模型接入.md) | rag/game 两个 agent 域解耦(/game 独立路由);llm-stub 让位 Ollama qwen2.5:7b,e2e 与模型解耦 |
| [04-LLM厂商预设接入](优化/04-LLM厂商预设接入.md) | `LLM_PROVIDER` 一行切厂商;OpenAI/DeepSeek/Qwen/Claude 均 OpenAI 兼容,一套 LlmClient 全覆盖 |
| [05-恢复作品列表新建入口](优化/05-恢复作品列表新建入口.md) | i18n 文案与样式残留但组件未挂载 = 死代码;列表页要有显式新建按钮,自动默认会话只是兜底 |
