# videos · 261220 BEIR 检索与召回优化本地模型基准

- 录屏：`01-benchmark-run-and-report-review.webm`（WebM，约 119.08 秒，1440×900，14062561 bytes），由 Playwright `recordVideo` 连续录制真实操作过程（未裁剪/未拼接/未遮盖）。
- 内容：monitor.html 真实创建并轮询 B0 演示 run #144（不计入正式统计）→ 完成 → 连续浏览总览、配对对比、漏斗/多样性/打包/归因、切分质量、Query 改写与 Q3 诊断、P0-INGEST、模型与严格性、逐题证据链、run 详情与归档页。
- 校验：`video-metadata.json` 记录 SHA256/时长/分辨率/解码验证（Chromium 加载 WebM 后读取 duration/readyState/width/height）；`SHA256SUMS` 覆盖本目录文件。
- 边界：演示 run 复用 B0 隔离 KB 与本地 rerank 缓存（延迟偏热，不代表冷请求）；正式质量结论以 archive/ 与分析文档为准。
