# screenshots · 261220 BEIR 检索与召回优化本地模型基准

- 生成方式：`00-测试方案与场景确认/generate_pages.py` 由真实 `archive/` 渲染报告页，`serve_pages.py` 本地服务，`capture_media.js` 使用 Playwright 无头 Chromium（1440×900）真实操作截图；同一录制上下文产出 `videos/01-benchmark-run-and-report-review.webm`。
- 数字口径：页面数字全部来自 `archive/analysis_summary.json`、`comparisons.json`、`chunk_quality.json`、`rewrite_diagnostic.json`、`ingest_parity.json`、`failure_attribution.json`、run report；演示 run #144 经 monitor 页真实创建/轮询，不计入正式统计。
- 边界：本地 Q8_0/nvfp4 量化模型；B0 全量索引为 ProductionKnowledgeTarget 直建 + 样本级真实摄取 parity；未测中文/生成/生产并发 SLA。
- 说明：截图数字与正文/存档同源；未裁剪或覆盖失败信息。

| 文件 | 说明 | bytes | SHA256 |
|---|---|---:|---|
| `00-monitor-idle.png` | monitor.html 初始页：真实本地评测 API 代理的 B0 演示 run 监控（不计入正式统计） | 49515 | `2e6cb6482671a64873f2f1a9c08b0f09bae749fb4c6aae963597ca8e2e8b10d4` |
| `01-monitor-running.png` | monitor.html 运行中：演示 run 真实创建后轮询进度 | 68070 | `2db80e19707321268b9ec49bde5855b162cbd5e3426f02c31e124f56bd24a7a9` |
| `02-monitor-completed.png` | monitor.html completed：演示 run 完成并显示 nDCG@10 | 194099 | `729dedea83efce4d99b9689d00a0b5010e4a9b7e0c0611f44a7cf4b44e08e15b` |
| `03-overview-top.png` | 报告总览页顶部：范围/模型/边界与关键卡片（正式 runs、B0 nDCG@10、P0-INGEST 状态、gold v2 覆盖） | 254301 | `49a94c8ac9c990fa71fe5b8f81e18fe614e1f0bb1208732e4609b30089fb3299` |
| `04-comparisons.png` | 相对 B0 同题配对对比表（nDCG@10 Δ/95% CI/p/BH-FDR q） | 243980 | `cdb4491b5cebe6dbf501678168e6f51656ec3dea161b585cb859041259620179` |
| `05-runs-table.png` | 正式 runs 总表（指标/零命中/候选命中/多样性/延迟/rerank fallback） | 202080 | `9b5260fe24ca8d5582aced6589dec679bda2149f311cb1636002f3168f739ffe` |
| `06-funnel-diversity-packing.png` | 候选漏斗/rerank 前后收益/多样性/packing 统计表 | 182018 | `2c6aec6c124a3a6e8254ca566f8d6551d9958755bfc0de55da3a9a512badaee2` |
| `07-failure-attribution.png` | 确定性阶段失败归因（F-RECALL/F-FUSION/F-RERANK/F-PACK/F-CHUNK/F-REWRITE） | 152732 | `badc7b18ff499c967dd209a3f0376564dd92fb23ee9b2cc22de3d4fe8410c91c` |
| `08-chunk-quality.png` | splitter-v2 各切分配置 chunk 质量与 gold evidence 覆盖 | 137840 | `1a6f9eb7a5cc35f9732edb75e06610c58f623361fa71761615b4df8448ea8a8c` |
| `09-rewrite-main-and-diagnostic.png` | Query 改写主集统计 + Q3 诊断切片 off/rule/llm 汇总 | 223932 | `42910599fdcb04fb3803d8f8d492b0861f00f7711bbab4fbef195b5e03cfb464` |
| `10-ingest-parity.png` | P0-INGEST 真实上传/COS/Pulsar/worker 摄取 vs 直建索引样本一致性门禁 | 133361 | `d3cc5322b7e41dd178c05b73c0715d8fdabe848298a8ff1556e2953767004895` |
| `11-models-strict-audit.png` | 模型清单、严格性审计、数据集/派生 gold 与单组件延迟基准 | 180792 | `eb0661d84e9cfae8bf9f370a391c7f65ea03a4ca3eeac6b5496d61d754f3c95a` |
| `12-cases-index.png` | 逐题证据链代表案例索引 | 123292 | `645ec1d197a6f8285be7b4fa3d8b5c7d84bb171f33b0aa10e88681de4ab4a2af` |
| `13-case-evidence.png` | 代表案例完整证据链页（gold/改写/候选/rerank/packing/top10/归因） | 120388 | `f90b2548959c196bcd776e287293c7b20fd03e63f159e87fb217c502ebff340f` |
| `14-best-run-detail.png` | 最佳组 run 详情页（指标+95%CI/切片/延迟/索引/归因） | 128656 | `31ad493239bb2f54f1e8168b6fb98e0f1b272ee0762b72ab5384e0271ef02f68` |
| `15-b0-run-detail.png` | B0 基线 run 详情页 | 125125 | `3a908dd87365971d1e6ce6185205e973a417c8ad71da586547475fc2fbceaebf` |
| `16-archive-files.png` | archive 归档文件列表页 | 99342 | `281c5adba0ee45666e17b0545a35d17d6e3a3e9fcdca7c3e6a7159cecb856d8b` |
