# 08 — camelCase 与 snake_case 契约不匹配,静默丢字段

> 时间:2026-11-26｜类型:前后端契约 bug｜现象:生成 completed 但前端永远不切 iframe

## 现象

单输入框改造后,e2e 里首轮生成在后端 **completed**(事件流完整),但前端中区永远不切
iframe——选中的默认会话始终无产物。

## 定位

查库发现:每次生成都会**新建一个会话**(session 11 "春节…"),而前端选中的默认会话
(session 10)的 `current_run_id` 永远是 NULL。

请求体是 camelCase(`{"prompt": ..., "sessionId": 10}`),后端 pydantic 模型:

```python
session_id: int | None = None   # ← pydantic 按 snake_case 解析,sessionId 字段被忽略
```

`session_id` 恒为 None → 后端走"新建会话"分支 → **静默丢字段,无任何报错**。

## 修复

```python
class GenerateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    session_id: int | None = Field(default=None, alias="sessionId")
```

## 为什么 e2e 之前"看起来通过"

- 旧流程:首轮生成新建会话 → 响应携带新 sessionId → 前端用它 loadDetail → 一切正常;
- 单输入框 + 默认会话改造后:前端用**本地 activeId(默认会话)**做后续判断,而实际产物
  落在了后端新建的会话里 → 两边状态错位,问题才暴露;
- **教训:响应侧手拼 camelCase 没问题,请求侧的 camelCase 字段必须有 alias**——
  契约还没 proto 化时,这是最容易漏的一类坑。已在 schemas.py 顶部写明纪律。

## 排障方法论(这次用了 30 分钟)

1. 先查 DB 而不是猜前端:run completed + 新会话多了一个 → 请求没带 sessionId;
2. 对比"上次通过 / 这次失败"的代码差异,把怀疑面缩小到"提交参数"上;
3. `assert tas.count() == 1` 这类**页面结构断言**放在 e2e 关键路径上,一旦布局回归立刻炸。
