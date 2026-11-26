# 05 — LLM 输出线格式的嵌套与扁平不一致

> 时间:P0 收尾(llm-stub 开发,2026-11-26)｜类型:跨组件契约不一致｜影响:端到端冒烟必挂(重试 3 次全失败)

## 现象

为 game-server 做 llm-stub 时,内置三套规格写成了**扁平结构**;用新写的 specgen 单测一跑,5 个用例全挂,报错是:

```
ValidationError: title Field required [input_value={}]
```

——specgen 取到的是空 config `{}`。

## 定位

同一条数据在链路里存在**两种格式**,三个组件各执一词:

| 组件 | 视角 | 格式 |
|---|---|---|
| specgen 提示词/解析 | LLM 输出 | **嵌套**:`{"mechanism": "quiz", "config": {题目...}}` |
| llm-stub 内置规格(首版) | 臆测的 LLM 输出 | **扁平**:`{"mechanism": "quiz", "title": ..., "questions": [...]}` |
| `GameSpec.config_json()` / fill / verify | 产物 h5-config 块 | **扁平**:`{"mechanism": ..., **config}` |

specgen 按嵌套取 `parsed["config"]`,遇到扁平 stub 输出 → 取到 `{}` → schema 校验必败 → 重试 3 次耗尽 → `SpecGenerationError`。**若没有单测直接端到端冒烟,现象就是"莫名其妙重试 3 次然后 run_failed",非常难查。**

## 修复(双层)

1. **stub 侧**:内置规格改为嵌套线格式(与 specgen 提示词契约一致);
2. **specgen 侧**:解析加宽容——无 `config` 键时,除 `mechanism` 外的字段整体视作参数(LLM 偶尔输出扁平也能救回);
3. **测试侧**:`VALID_SPEC_JSON` 用嵌套格式 + FakeLlm 覆盖重试/围栏/耗尽路径(`tests/test_specgen.py` 6 例)。

## 教训

1. **"LLM 输出格式"是跨组件契约,不能靠读代码推断,要靠契约两侧都对齐的假件测试钉住**——llm-stub、specgen、单测三方必须用同一种线格式;本次就是 stub 照着 `GameSpec.config_json()`(产物格式)臆测了 LLM 输出格式;
2. **两种格式各司其职,职责要在 docstring 写死**:
   - LLM 输出线格式(嵌套):`mechanism` 是路由结果,与参数分层;
   - 产物注入块(扁平):骨架只需要一份平铺 config;
   - 转换发生在 `specgen.generate`(拆出参数)→ `config_json()`(重组平铺),两侧职责清晰才不会互串;
3. 宽容解析(兼容扁平)是防御性的,但**主契约必须是唯一的**(提示词/stub/测试都按嵌套),宽容只是兜底 LLM 的不老实。
