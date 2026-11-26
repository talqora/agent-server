# 03 — 前端拆分为独立 gameView 与真实模型接入

> 时间:2026-11-26｜类型:重构 + 环境配置｜范围:talqora web 前端 + game-server LLM 配置

## 1. 前端拆分:rag agent 与 game agent 解耦

gamesTab 原本挂在 agentView 里作为第四个 tab。两个 agent 功能域完全不同(rag 文档/对话/任务
vs 游戏生成/试玩),继续塞在一个页面里会让"智能体"概念越来越含糊。拆分结果:

| 项 | 改前 | 改后 |
|---|---|---|
| 路由 | `/agent`(games 是其内部 tab) | 独立 `/game`(一级二级路由,与 /agent 平级) |
| 导航 | 智能体内切 tab | 左侧导航独立入口"小游戏"(icon-play-circle-fill) |
| 代码 | `agentView/gameApi.ts`、`agentView/tabs/gamesTab/` | `gameView/gameApi.ts`、`gameView/panel.tsx`(+index) |
| i18n | `agent.games.*` / `agent.tabs.games` | 独立顶层 `game.*` 命名空间 + `layout.tab.game` |

要点:
- **token 复用不改**:gameView 与 agentView 共用 `localStorage['agentServer.token']`
  (同一枚 biz 签发的 RS256 token,两个 agent 服务各自只验自己域的 API);
- panel.tsx 组件逻辑零改动,只改 import 路径与 i18n 命名空间;
- e2e 同步改:直达 `/game`,游玩断言与模型解耦(见下)。

## 2. 真实模型接入:llm-stub 让位本机 Ollama

- 现象:之前生成走的都是 llm-stub 的确定性内置题目,不是真实生成;
- 侦查:本机 `ollama` 已装但未启动,仅有一个 embedding 模型(`qwen3-embedding:0.6b`),无 chat 模型;
- 动作:停 llm-stub(腾出 11434)→ `ollama serve` → `ollama pull qwen2.5:7b` →
  game-server `.env` 本就指向 `http://localhost:11434/v1 + qwen2.5:7b`,**零配置改动**;
- 验证:真实生成"做一个关于春节习俗的答题闯关小游戏"——LLM 产出
  标题"春节习俗知识大挑战"、春节配色(#ff6700)、3 道春节习俗题,**一次通过 schema + L1**,
  事件流干净(run_started→routed→spec→verify_l1→code→completed),全程约 40s。

## 3. e2e 与模型解耦

llm-stub 时代 e2e 断言了确定题目文本("月饼/圆形/嫦娥奔月"),真实模型下必挂。改法:

- 游玩改为**与内容无关**:循环点击 iframe 里第一个可见选项,直到结算页("再来一次")出现,
  上限 20 次覆盖 1-20 题;
- 生成等待超时 30s → **180s**(本地 7b 生成需要数十秒);
- 结论:**断言"机制可玩"(出现选项→可点击→可结算),不断言"内容具体"**——内容质量是
  评测集(P2)的职责,e2e 只守链路。

## 4. 遗留观察

- 真实模型生成内容有小瑕疵(如"春联/对联"选项语义重叠)——这正是 §9 评测指标
  (一次通过率/内容质量)要量化的事,属 P2 评测集范围;
- llm-stub 仍保留为仓库全局工具(`make llm-stub`):CI/无模型环境下的确定性回归依赖它,
  与真实模型是互补而非替代。
