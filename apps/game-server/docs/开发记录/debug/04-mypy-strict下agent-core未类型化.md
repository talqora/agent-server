# 04 — mypy strict 下 agent-core 未类型化(import-untyped)

> 时间:P0 骨架开发(2026-11-26)｜类型:工具链卡点｜影响:首次跑 mypy 报 33 个"错误"

## 现象

```bash
uv run mypy apps/game-server/src
# error: Skipping analyzing "agent_core.db": module is installed,
#        but missing library stubs or py.typed marker  [import-untyped]
# ... 33 个同类错误(全部指向 agent_core 的 import)
```

初看像 game-server 的问题,实际是 mypy 找不到 agent-core 的类型信息。

## 定位

1. `agent-core` 通过 uv 可编辑安装进 venv,但**没有 `py.typed` 标记**,mypy strict 模式下安装态的包被当作 untyped 而跳过分析;
2. 验证:`uv run mypy apps/rag-server/src` 同样报 52 个同类错误——**这是仓库现状,不是本次新增问题**;
3. 仓库的正确跑法是 Makefile lint 目标:`uv run mypy apps/rag-server/src packages/agent-core/src`——**把 agent-core 源码目录一并传给 mypy**,mypy 直接解析源码,不再依赖安装态的 py.typed。

## 解决

沿用仓库惯例:

```bash
uv run mypy apps/game-server/src packages/agent-core/src   # ✅ no issues found
```

## 教训

1. **先对照既有服务的验证方式再下结论**:遇到工具链报错,先跑一遍 rag-server 的同款命令,能快速区分"我引入的问题"和"仓库既有现状",避免无谓地给 agent-core 加 py.typed 之类的"正确但超出本次范围"的改动;
2. workspace 多包 + strict mypy 的工程里,共享库最好带 `py.typed`(根治),但那是一次独立的基础设施改造,值得单独排期而不是顺手混进业务改动。
