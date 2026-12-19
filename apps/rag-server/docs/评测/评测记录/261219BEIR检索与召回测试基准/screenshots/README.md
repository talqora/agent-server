# 截图说明 · 261219 BEIR SciFact 重跑

> 截图均由 Playwright + 真实 Chrome 打开**由真实 API/归档数据渲染的页面**产生（旧管理端未适配 v3 报告字段，因此使用本地监控/报告页消费真实 API 与 archive/ 数据；页面不手填指标、不伪造数据）。
> 截图与 archive/、正文数字口径一致；videos/ 为真实连续录屏（未裁剪/拼接/遮盖）。

| 文件 | 内容/口径 | 数据来源 |
|---|---|---|
| `01-config-and-model.png` | 模型全量清单、数据集规模、5 组 run 配置与严格性审计、异常策略 | archive/strict_audit.json、dataset_snapshot.json、run report eval_spec |
| `02-dashboard-running.png` | 运行中监控：BM25 #29 completed、Dense #30 running（233/300），实时轮询真实 API | dashboard 页面 + GET /runs + driver log |
| `03-dashboard-title-running.png` | 运行中监控：前 4 组 completed、Hybrid+Title #33 running（索引嵌入/检索阶段） | 同上 |
| `04-dashboard-completed.png` | 全部 5 组 run completed，显示 nDCG@10、Hit@10、MRR | 同上 |
| `05-overview-metrics.png` | 总体指标、切片、归因、10 组配对 Bootstrap、命中迁移、不同文档数、全未命中题 | archive/run_*_report.json + analysis_summary.json + comparisons.json |
| `06-case-all-miss-failure.png` | 逐题证据链失败样例：全 run 未命中题 caseKey=1（question/gold/top10/归因/trace） | archive/run_*_results.jsonl（evidence_chain_audit） |
| `07-case-title-gain.png` | 逐题证据链增益样例：Hybrid+Title 相对 Hybrid 命中题 caseKey=1049 | 同上 |
| `08-case-production-loss.png` | 逐题证据链生产链路损失样例：Production Dense 相对 Sandbox Dense 未命中题 caseKey=198 | 同上 |
| `09-case-dense-success.png` | 逐题证据链命中样例：Dense nDCG 最高成功题 caseKey=100 | 同上 |
| `10-archive-and-export.png` | archive 文件清单、SHA256SUMS 摘录、strict_audit 摘要 | archive/ |
