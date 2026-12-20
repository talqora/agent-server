# screenshots · 261220 BEIR 本地模型对比评测

- 生成方式：`00-测试方案与场景确认/generate_pages.py` 从真实 `archive/` 渲染报告页，`serve_pages.py` 本地服务，`capture_media.js` 用 Playwright 无头 Chromium（1440×900）真实截图；媒体采集过程同时录制 `videos/01-local-model-batch-and-report-review.webm`。
- 数字口径：页面数字均来自 `archive/analysis_summary.json`、`comparisons.json`、`gap_overview.json`、run report；演示 run #126 为 monitor 页通过本地评测 API 真实创建/轮询（同 #108 配置，仅用于过程展示，不计入官方 18 run）。
- 边界：本地模型为 Q8_0 量化；本地 rerank provider 进程内缓存影响部分 run 延迟口径（见评测分析 04）；本批只测 BEIR，未测中文/生成/生产灰度。

| 文件 | 说明 | bytes | SHA256 |
|---|---|---:|---|
| `00-overview-config.png` | 总览页顶部：评测范围/模型清单/本地18 run与API对照卡片 | 241657 | `40f1381210217ab1c47b5a7eff24302f1e2e91f2e6b7daaa8614767cb45a36b5` |
| `01-local-vs-api-summary.png` | 总览页「本地模型 vs API 模型」20 组配对对照表 | 258175 | `b8fcade73e95d0ea30fda232db802f40e832480d9b6126eeb24b2d644571a80a` |
| `02-local-runs.png` | 总览页「本地模型 Runs 总表」18 个本地 run 指标/延迟/token | 252380 | `c14595374ef5083bc0f0a815ed54d1fb946c00abd6195260389466bc4439a827` |
| `03-gap-quality-summary.png` | **历史截图（修正前页面）**：原分组质量均值差距页；分组均值因各组配置不同已废弃，现行口径为 `00-总览与指标口径.md` 5.1/5.2 的逐对表 | 287290 | `5c1c6b22535b7fa21859e01c3ef111cbe1377a86666e088c02a3103b99626eac` |
| `04-latency-tokens.png` | 差距汇总页：延迟与 token 对照表（P50/P95、token） | 217363 | `a7cfd4c2e8d435b90914c3e543f962ee18925d30bec84a0de16ba3307ebd72e3` |
| `05-models-config.png` | 模型与配置页：本地/API 模型清单、本地服务/权重、严格性审计、eval 场景 | 231136 | `30c8f818788f9f87bceb8c5594272aa55f1f0d419166d27d12d975a799f45f4c` |
| `06-best-local-run.png` | 本地最佳 run #124（local_production_hybrid_title_rerank）详情与配置/指标 | 163749 | `e9bb5bf460b2a9506667cf744dbc9d499039634d48b7f76f31eebc692e876ff3` |
| `07-best-local-run-slices.png` | 本地最佳 run #124 切片指标 | 166140 | `54241e153e648606376280f7bccb76192c8686b2e2be0a8278407e9b26fa8151` |
| `08-cases-index.png` | 逐题证据链索引（代表案例） | 143779 | `15082eb730bd7f9aa2300795b975add34d667b05c6ddc1e75d983e375b90fd0c` |
| `09-case-evidence.png` | 代表逐题证据链：local_dense vs API #73 case 535（退化/差异对照，含本地与API top10） | 197072 | `bd92b10d945ba91253503e962e0528abe19139a5683ce31474cb13762e1a892c` |
| `10-comparisons-detail.png` | 配对对比明细页（20 组、13 项指标 local/API/Δ/p） | 211617 | `ee478542d2e4600f902a6336ab36b46a4fc03722eb7db00e0de442bc3317be21` |
| `11-archive-files.png` | 归档文件列表页 | 92644 | `d1ef3baf099d245f265af14bf6a9a52d3d4aba8ca2aa0ddb6fd95c8f9a503f95` |
| `12-monitor-running.png` | monitor.html 真实创建并轮询本地验证 run #126（运行中） | 78234 | `32896f51227202b79f230d1f3aa1ce34b5323bcb074827c539828365bdbf10c9` |
| `13-monitor-completed.png` | monitor.html 本地验证 run #126 completed（nDCG 72.37%，同 local_hybrid_title_docagg/#108 配置） | 108703 | `00c969a073b3733805cdad5833bb8bd45571b48acf2c9a3a7c2278f10892ff99` |
