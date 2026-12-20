# zh-business-golden-v0 来源与边界

- 语料：复制自 `eval_datasets/backend-expert-zh-docs-v1/corpus.jsonl`（155 篇官方中文文档，许可证/固定 commit 见 `LICENSE-NOTICE.md`）。
- 用例：22 条源 grounding 题 + 8 条源 `metadata.chat_message` 口语化提问 + 8 条基于官方文档内容手写的检索题（共 38 条）。
- 标注：v0 只标注 doc 级 gold（无人工证据 span；EvidenceRecall 不适用）；切片分布不足 20 题的仅作趋势。
- 状态：探索性 capability 集；后续扩到 100–300 题并补人工证据金标/多轮/越权/注入切片。
