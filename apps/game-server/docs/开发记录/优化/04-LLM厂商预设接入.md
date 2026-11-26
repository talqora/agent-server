# 04 — LLM 厂商预设接入

> 时间:2026-11-26｜类型:能力扩展｜范围:agent-core + 两个服务的 settings/context

## 需求与结论

"第三方模型 API 怎么接入?deepseek/qwen/claude/openai 格式一样吗?"——
**是的,一套 LlmClient 全覆盖**:四家都是 OpenAI 兼容协议,只是 base_url/api_key/model 三件套不同:

| 厂商 | OpenAI 兼容? | base_url |
|---|---|---|
| OpenAI | 原生 | `https://api.openai.com/v1` |
| DeepSeek | 原生 | `https://api.deepseek.com/v1` |
| 通义千问(DashScope) | 官方兼容模式 | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| Claude(Anthropic) | **官方 OpenAI SDK 兼容端点** | `https://api.anthropic.com/v1` |
| Kimi / 智谱 GLM / Ollama | 原生兼容 | 见预设表 |

因此**不需要任何新适配器**,缺的只是"换厂商要查各家 base_url"的麻烦——补一个预设表解决。

## 实现(agent-core/llm_providers.py)

```python
LLM_PROVIDER_PRESETS = {"openai": ..., "deepseek": ..., "dashscope": ..., "anthropic": ..., ...}

def resolve_llm_base_url(provider, explicit_base_url) -> str:
    # 预设命中 → 预设 URL;custom/未知 → 显式配置(向后兼容,不炸)
```

两个服务的 Settings 各加 `llm_provider: str = "custom"` + `resolved_llm_base_url` property;
context.py 改用解析后的 URL。使用方式(`.env` 三件套):

```bash
LLM_PROVIDER=deepseek          # 一行切厂商(其余厂商同理)
LLM_API_KEY=sk-...
LLM_CHAT_MODEL=deepseek-chat
```

## 实测(切换 DashScope 验证)

- 第一次切换失败:`.env` 里原本没有 `LLM_PROVIDER` 行,sed 改不存在的行无效,
  默认 custom 走 Ollama → 模型 404。**教训:改 .env 用 sed 时先确认行存在,或直接追加**;
- 补行后重启:请求正确打到 DashScope,返回 `Arrearage`(该阿里云账号欠费)——
  **这恰好证明厂商切换生效**(404-at-Ollama → 400-at-DashScope);
- 切回 `LLM_PROVIDER=ollama` + qwen2.5:7b,生成"端午龙舟知识大挑战"恢复正常;
- 单测钉住预设解析 6 例(含 anthropic 兼容端点、未知 provider 兜底、向后兼容)。

## 遗留

- rag-server 的 DashScope key 当前欠费,rag 的线上模型不可用(账号侧问题,与本改动无关);
- 各厂商"模型名"仍需用户手填(各家命名不同,预设只给 base_url)——后续可加
  provider 默认模型映射,按需再说。
