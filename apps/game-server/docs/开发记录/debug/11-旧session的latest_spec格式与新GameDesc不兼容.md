# 11 — 旧 session 的 latest_spec 格式与新 GameDesc 不兼容

## 现象

P1 改造完成、重启 game-worker 后,worker 日志持续刷 `pydantic ValidationError`,并反复出现
`处理失败,消息将重投 run=run-8d5a0cf0-...`(无限循环):

```
ValidationError: 4 validation errors for GameDesc
mechanics   Field required [missing]
subtitle    Extra inputs are not permitted
mechanism   Extra inputs are not permitted
questions   Extra inputs are not permitted
```

## 定位

这个 run 是 **P0.5 时代的 `kind=game_edit`** 残留消息,属于一个旧 session。其
`game_sessions.latest_spec` 存的是旧 GameSpec 的**扁平格式**:

```json
{"mechanism": "quiz", "title": "…", "subtitle": "…", "theme": {}, "questions": [...]}
```

P1 把「规格即状态」升级为「**描述即状态**」,`latest_spec` 改为 GameDesc 嵌套格式
(`version/title/theme/mechanics/flow/rules/content/notes`)。`service.edit` → `_spec_from_flat`
用 `GameDesc.model_validate` 解析旧扁平数据,必然失败:

```
service.py:132 edit → current = self._spec_from_flat(session.latest_spec)
service.py:267 _spec_from_flat → GameDesc.model_validate(flat)  ← 旧格式在此崩
```

又因为 `agent-core` 的 `RunJobConsumer` 是 **nack 无限重投**(至少一次语义、无 max retries),
这条毒消息被反复消费、反复失败、反复重投。

## 修复(建议方案,未落地)

这是 P1 存储契约变更的**已知代价**。两条路径:

1. **开发环境(推荐)**:清空 game schema 的旧测试数据(`game_sessions` / `game_messages` /
   `runs` / `run_events`),让毒消息对应的 run 一并消失——本次**未动数据**,等用户确认;
2. **生产**:P1 上线前需做数据迁移(旧扁平 latest_spec → 新 GameDesc 基线)或兼容层
   (`_spec_from_flat` 识别旧格式时降级为 `baseline_desc()` 或直接 fail 该轮),否则旧账号的
   多轮编辑会全部失败。

## 教训

存储契约变更(latest_spec 从扁平 spec 换成嵌套 desc)必须同步考虑**存量数据**。「描述即状态」
的升级让所有旧 session 成了"毒数据",配合 agent-core 的无限重投,worker 会被毒消息持续拖累。
P1 上线前必须明确旧数据处置(清理 / 迁移 / 兼容),并优先验证「旧 session 的编辑轮」这类存量路径,
而不只是新用户的首轮生成。
