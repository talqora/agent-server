# 10 — 构件 state_keys 在 registry 重建时丢失

## 现象

阶段 C 给 `ComponentDef` 新增 `state_keys` 字段(声明构件暴露给 `rules` 表达式读取的状态键,
如 quiz 的 `score`/`total`/`index`/`screen`/`finished`)后,`verify_l1_desc` 的「rules 状态键
语义」校验对**合法描述**误报「非法状态键」。

具体表现:`baseline_desc()` 里 `rules.win = "quiz.score == quiz.total"` / `rules.score = "quiz.score"`
是最标准的合法描述,却报:

```
rules 表达式引用非法状态键: 'quiz.score'(构件 'quiz' 仅暴露: (无))
```

`(无)` 说明 registry 里查到的 quiz 构件 `state_keys` 是空 tuple——尽管
`mechanisms/components/quiz/__init__.py` 里 `COMPONENT_QUIZ` 明明声明了
`state_keys=("score", "total", "index", "screen", "finished")`。

## 定位

`mechanisms/registry.py` 的 `_bind_template_dir(defn)` 负责给构件绑定资产目录
(`templates/<type>/`),它用 `ComponentDef(...)` **重建**了一个新对象。重建时
逐字段拷贝了 `key`/`name`/`description`/`params_model`/`events`/`actions`,却
**漏传了新增的 `state_keys`**,于是:

```python
def _bind_template_dir(defn: ComponentDef) -> ComponentDef:
    return ComponentDef(
        key=defn.key,
        name=defn.name,
        description=defn.description,
        params_model=defn.params_model,
        events=defn.events,
        actions=defn.actions,
        # state_keys=defn.state_keys,   ← 漏传 → 落到默认值 ()
        template_dir=TEMPLATES_ROOT / defn.key,
    )
```

`state_keys` 是带默认值 `()` 的 dataclass 字段,漏传不会报错、而是**静默回落成空**。
于是 `build_registry()` 装配出的注册表里,`registry.get("quiz").state_keys == ()`,
`verify_l1_desc` 遍历 `rules` 表达式的 `expr_refs`,对 `quiz.score` 查
`component.state_keys` 恒命中「不在白名单」分支 → 合法描述被误判非法。

而 `COMPONENT_QUIZ` 这个「模块里声明的构件定义」本身 `state_keys` 是满的——问题只出在
**注册表重建的对象**上:两个 `ComponentDef` 对象字段不一致,发生「构件定义漂移」。

## 修复

`_bind_template_dir` 重建时补传 `state_keys`:

```python
return ComponentDef(
    key=defn.key,
    name=defn.name,
    description=defn.description,
    params_model=defn.params_model,
    events=defn.events,
    actions=defn.actions,
    state_keys=defn.state_keys,  # ← 补上,与模块声明的定义保持一致
    template_dir=TEMPLATES_ROOT / defn.key,
)
```

并用单测钉住回归:断言 `build_registry().get("quiz").state_keys` 非空(等于
`COMPONENT_QUIZ.state_keys`)。此后 `rules` 状态键语义校验对 `quiz.score` 等合法引用
正常放行,非法键(如 `quiz.foo`)仍能被准确报出。

## 教训

- **dataclass 重建对象(尤其 registry / 工厂里的 `ComponentDef(...)`)新增字段时,
  必须全字段同步拷贝**,否则「注册表里的构件定义」与「模块里声明的构件定义」发生
  漂移:带默认值的字段漏传不报错、静默回落成默认值,`verify_l1_desc` 这类消费者
  拿到的是「空 state_keys」的失真定义,导致合法描述被误判、错误又极难一眼定位。
- **用单测钉住注册表契约**:`registry.get('quiz').state_keys` 非空这种断言,能在
  下一次新增字段漏传的瞬间抓住漂移,而不是等业务校验误报时才回头查。
- 这是 debug/09「前后端双 parser 同步」之外又一类「**两个对象本应等价却漂移**」的坑:
  契约不只「LLM ↔ 服务端 ↔ 产物」三方对齐,「模块声明 ↔ 注册表重建」这两个
  同一实体的拷贝也要对齐。
