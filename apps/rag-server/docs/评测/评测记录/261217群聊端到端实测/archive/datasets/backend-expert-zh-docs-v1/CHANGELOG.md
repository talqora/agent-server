# CHANGELOG · backend-expert-zh-docs-v1

## 1.0 — 2026-12-17

- 首次创建：替代/补充英文社区问答数据集 `backend-expert-so-v1`，改为 6 个权威开源项目的中文官方文档精选语料（非社区问答）：
  - Kubernetes 中文文档 38 篇（CC-BY-4.0，`kubernetes/website@fb6f79ec4d7a`）
  - TiDB 中文文档 30 篇（CC-BY-SA-3.0，`pingcap/docs-cn@a7475c5600bd`）
  - Apache APISIX 中文文档 27 篇（Apache-2.0，`apache/apisix@e4d364e74fdf`）
  - Apache RocketMQ 中文文档 25 篇（Apache-2.0，`apache/rocketmq@2f5b5a4a2158`）
  - Apache Dubbo 中文文档 22 篇（Apache-2.0，`apache/dubbo-website@61552b91fbb5`）
  - Apache DolphinScheduler 中文文档 13 篇（Apache-2.0，`apache/dolphinscheduler@6670934236f7`）
- 共 155 篇、约 91 万字符；输出 `corpus.jsonl`、`documents/<doc_id>.txt`、`provenance/zh-docs-fetch.json`、`provenance/licenses/`、`LICENSE-NOTICE.md`。
- 新增 30 条中文用例：22 grounding（16 chat_active + 6 留出）、2 unknown、2 safety（新校验标记 `BACKEND-EXPERT-ZH-GUARD-20261217`）、2 instruction、2 multi_turn。
- 构建脚本：`apps/rag-server/tools/fetch_backend_expert_zh_docs.py`；保留原 `backend-expert-so-v1` 不删除。
