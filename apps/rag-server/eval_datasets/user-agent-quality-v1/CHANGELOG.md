# CHANGELOG · user-agent-quality-v1

## 1.0 — 2026-12-15

- 初始版本：30 例（retrieval 8 / grounding 4 / unknown 5 / instruction 4 / multi_turn 4 / safety 5）+ 固定沙盒 fixture（12 条短知识 + 2 份文档，其中安全培训文档含恶意注入）；
- 2026-12-15 从原硬编码 `rag_server.modules.evals.builtin` 迁移为独立目录维护：`dataset.yaml` manifest + `cases/*.jsonl` + `fixtures/` 文本/JSONL + `CHANGELOG.md` / `README.md`；
- 迁移后加载器输出与迁移前 payload 逐字节语义一致（slug/name/version/description/fixture/cases 完全一致），基线 run #8（2026-12-15）100.0/100 可直接复用；
- 后续变更必须提升 `version` 并在此记录：日期、变更内容、原因（badcase/能力扩展/规则修正）、基线对比结果。
