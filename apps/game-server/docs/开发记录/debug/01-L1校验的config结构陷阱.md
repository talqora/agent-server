# 01 — L1 校验的 config 结构陷阱

> 时间:P0 骨架开发(2026-11-26)｜类型:bug 漏检｜影响:规格篡改不被发现

## 现象

`tests/test_verify.py::test_l1_fails_when_config_mismatch` 失败——把一个与规格不一致的 config 塞进产物后,`verify_l1` 竟然返回 `passed=True`(应当检出不一致)。

```python
html = filler.fill(mechanism, SPEC)  # 产物 title="答题闯关"
tampered = GameSpec(mechanism=SPEC.mechanism, config={**SPEC.config, "title": "别的标题"})
result = verify_l1(html, tampered)
assert not result.passed  # ❌ 实际 passed=True
```

## 定位

校验代码假设产物 config 块是**嵌套结构**(`{"mechanism": ..., "config": {...}}`):

```python
config = decoded.get("config")  # ← 实际产物是扁平结构,这里永远 None
if isinstance(config, dict) and config != spec.config:  # ← 条件恒 False,检查被跳过
    errors.append("config 块参数与规格不一致")
```

而 `GameSpec.config_json()` 生成的是**扁平结构**(`{"mechanism": ..., **config}`)——`mechanism` 与参数平铺,没有 `config` 键。两处结构认知不一致,校验静默失效。

## 修复

按产物真实结构整体比对:

```python
expected = {"mechanism": spec.mechanism, **spec.config}
if decoded != expected:
    errors.append("config 块内容与规格不一致")
```

## 教训

1. **读写两侧必须共用同一个逆操作**——校验用 `decode_config_block`,填充自检也用 `decode_config_block`,且校验断言"整体相等"而不是"抽字段比对",结构认知不一致的空间被压到零;
2. **漏检比报错更危险**:这段代码不抛异常、日志正常,只有篡改场景才暴露——离线单测里"构造不一致并断言失败"的用例是这类问题的唯一防线(测试先行救场);
3. 序列化格式(扁平/嵌套)是跨模块契约,值得在 `config_json()` 的 docstring 里写死,避免后人"顺手"改成嵌套。
