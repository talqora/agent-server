# screenshots · 261219 BEIR 检索与召回优化测试

## 0. 先讲人话：这些截图怎么来的

本机用 `00-测试方案与场景确认/generate_pages.py` 把 `archive/` 里的真实报告/逐题 JSONL 与评测 API 渲染成静态 HTML（`/tmp/rag261219opt/pages`），再由 `capture_media.js` 驱动 Playwright 无头 Chromium 打开这些页面并调用 `page.screenshot()` 保存 PNG；同时监控页通过本地评测 API 真实创建一个只用同模型向量缓存（不调用外部模型 API）的演示 run #88（配置同官方 #75），截下运行中与完成状态。正文中的数字均可在 `archive/` 与页面同源数据中核对；未手工填数、未 PS、未复用旧 run 截图。

> 所有截图为 2026-12-19 用 Playwright 无头 Chromium（1440×900）打开由真实归档/API 渲染的本地报告页拍摄；未 PS、未复用旧 run 媒体。
> 页面数据来自 archive/ 真实导出与本地评测 API；监控页创建的 run #88 仅用向量缓存（hybrid_title_docagg，配置同官方 #75），是录制演示 run，不计入官方 30 组统计。

| 文件 | 说明 |
|---|---|
| `00-overview-config.png` | 总览页：严格统一审计横幅、欠费事故提示、最佳指标卡（#46 78.49% / Hit 91.00% / Recall 90.03%）、模型全量清单与实际调用范围。 |
| `01-runs-and-comparisons.png` | 总览页滚动到官方 BEIR Runs 总表（11 组）与关键配对对比（nDCG Δ/95% CI/配对 p/Hit 翻转）。 |
| `02-run46-detail.png` | 最佳 run #46 详情页：按 k 指标、切片指标（multi_gold/entity_abbr/negation_polarity）。 |
| `03-run46-attribution-tokens.png` | run #46 归因/降级/Token 与 eval_spec 配置（rerank qwen3-rerank、candidate_k=20、top_n=50、文档聚合=1）。 |
| `04-case1278-evidence.png` | 逐题证据链代表案例：rerank_qwen3_best / case 1278（旧基线全未命中、new 救回；含 query_processing/route/rerank/packing trace 与 top10）。 |
| `05-case324-production.png` | 逐题证据链生产案例：production_hybrid_title_doc1 / case 324（生产 v2 集合 BM25+title+文档聚合链路）。 |
| `06-zh-golden-v0.png` | 中文业务 Golden Set v0（38 题，探索性）：BM25 v1 vs v2 结构切分对比与边界说明（dense/rerank 待额度恢复）。 |
| `07-incident-quota.png` | 欠费/异常留档页：run #62–#68 的真实 Arrearage 错误样本与 fallback 计数、run #70 anns_field 代码 bug 无效 run、按规范动作。 |
| `08-monitor-running.png` | 实时监控页（真实创建/轮询本地 API run #88，无外部模型调用）：运行中进度条与轮询日志。 |
| `09-monitor-completed.png` | 实时监控页：run #88 completed，nDCG@10=73.58%（与官方 #75 一致），记录真实创建-轮询-完成过程。 |
| `10-archive-files.png` | 归档文件清单页（archive/ 文件、大小与 SHA256 前缀）。 |
| `11-overview-updated.png` | 充值后续跑后的总览页：30 个官方 run（20 BEIR + 10 中文 v0）、最高 nDCG #89(k20/tn40) 78.65%、生产 rerank #97 78.27%/P95 700ms、中文 rerank #103 95.14%/Hit 100%、冷查询 SLO 缺口提示。 |
| `12-rerank-grid.png` | Rerank 候选/top_n/模型网格页：含欠费前干净探索与充值后续跑 #89–#96，#89 最高标记，以及 doc0/doc2/gte/生产 rerank 结论。 |
| `13-zh-dense-hybrid-rerank.png` | 中文 golden v0 页：门禁表（#98/#102/#103 对 Recall/Hit@3/Hit@5/MRR/nDCG/零命中 PASS）与 10 组 run、真实新嵌入 token 口径、门禁边界。 |
| `14-latency-slo.png` | 延迟与 SLO 页：冷查询基准（c1 无 rerank P95 792ms / 并发5 612ms / 含 rerank P95 1000ms）及生产缓存热 #78 389ms/#97 700ms 对照与判定。 |
| `15-run97-production-rerank.png` | 生产 v2 + qwen3-rerank run #97 详情页：nDCG 78.27%/Hit 91.33%/P95 700ms/fallback=0/rerank tokens 1,948,362。 |
| `16-monitor-resume-running.png` | 充后续跑实时监控页：真实创建 BEIR rerank 复跑验证 run #104（同 #89 spec）运行中进度。 |
| `17-monitor-resume-completed.png` | 复跑验证 run #104 completed：nDCG 78.48%（与 #89 78.65% 差 -0.17pp，±1pp 复现要求内）、300/300。 |
| `18-incident-resumed.png` | 事故留档页（已更新续跑记录）：#62–#68 Arrearage 留档 + 21:31 后按原模型完成 #89–#103 + 规范的续跑动作。 |
| `19-archive-updated.png` | 更新后的归档文件清单页（含冷查询基准/续跑 run/30 个官方 run 归档与 SHA256 前缀）。 |
| `20-case-best89-1278.png` | 新最高 nDCG 配置 #89 的逐题证据链（case 1278：旧全未命中→候选→rerank used/fallback=0→top10 命中→归因）。 |


> 00–10 为欠费前第一阶段截图（当时官方 15 组 run）；11–20 为 2026-12-19 充值续跑第二阶段截图（官方 30 组 run + 冷查询基准 + 复跑验证 run #104），均在各自时点真实拍摄。

校验哈希见 `SHA256SUMS`。
