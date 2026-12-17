# CHANGELOG · backend-expert-so-v1

## 1.0 — 2026-12-17

- 首次创建数据集：
  - 从 Stack Exchange API 2.3 抓取 Stack Overflow 12 个后端标签高票已采纳问答，按长度/许可证/已采纳答案过滤，每标签最多 10 篇，共 **116 篇**（30 万字符级纯文本，约 282 KB）。
  - 生成 `corpus.jsonl`、`documents/*.txt`、`provenance/stackoverflow-fetch.json`、`LICENSE-NOTICE.md`（CC BY-SA 4.0 署名）。
  - 新增 `cases.jsonl` 30 条：22 grounding（17 条用于 2026-12-17 群聊 E2E，5 条留出）、2 unknown、2 safety、2 instruction、2 multi_turn；每条 grounding 标注 gold `relevant_doc_ids`、`reference_contexts` 与确定性 `checks`。
  - 新增 `dataset.yaml`（schema 2.0，task=rag，status=capability，builtin=false）与数据卡 `README.md`。
- 未涉及与已有数据集（user-agent-quality-v1 / beir-scifact / multihop-rag-*）的改动。
