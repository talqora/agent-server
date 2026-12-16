# 数据来源与许可证声明（backend-expert-so-v1）

- 来源：Stack Overflow 公开问答，经 Stack Exchange API 2.3 抓取（`https://api.stackexchange.com/2.3`），抓取时间见 `provenance/stackoverflow-fetch.json`。
- 许可证：本数据集中的所有问答内容均来自内容许可证为 **CC BY-SA 4.0** 的帖子（CC BY-SA 4.0）。
  - 许可证全文：https://creativecommons.org/licenses/by-sa/4.0/
  - 署名：每篇文档（`documents/*.txt` 及 `corpus.jsonl` 的 metadata）保留原问题链接、提问者与回答者显示名、内容许可证。
- 再分发约束：CC BY-SA 4.0 要求署名（BY）且衍生作品以相同许可证共享（SA）；内部评测/研究使用时需保留本声明与来源信息，不得去除署名。
- 转换说明：HTML 正文经 `tools/fetch_backend_expert_so.py` 的 `_HtmlToText` 转为纯文本，保留代码块围栏与段落；未改动问答语义。筛选条件：有已采纳答案、问题与答案均为 CC BY-SA 4.0、问题正文 100–4500 字符、答案正文 100–8000 字符、按各标签票数排序每标签最多取 10 篇（12 标签，满足过滤条件者共 116 篇）。
- 免责声明：问答内容为 Stack Overflow 社区成员观点，可能存在过时信息；仅作为 RAG 知识库检索与群聊 Agent 端到端实验语料。
