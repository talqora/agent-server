# videos · 261220 BEIR 本地模型对比评测

## 0. 先讲人话：这段录屏怎么来的

`capture_media.js` 用 Playwright 无头 Chromium（1440×900，recordVideo）打开本地 `monitor.html`（`serve_pages.py` 提供静态页与评测 API 代理，token 不进入页面），点击“创建并轮询本地 run”：真实 POST 本地评测 API 创建 BEIR sandbox run #126（配置同 `local_hybrid_title_docagg`/261219 #75，仅用本地 `qwen3-embedding:0.6b`，无 rerank；向量缓存已热，约 9s 完成），轮询到 completed（nDCG@10=72.37%）后，连续打开由真实归档渲染的总览/差距/延迟/模型配置/本地最佳 run #124/逐题证据案例/配对明细/归档页。录像从点击开始到归档页结束连续未裁剪、未拼接、未遮盖失败或异常过程；Chromium 解码验证可播放（22.6s，1440×900）。

| 文件 | 时长 | 分辨率 | bytes | SHA256 |
|---|---:|---|---:|---|
| `01-local-model-batch-and-report-review.webm` | 22.6s | 1440×900 | 5465162 | `9ab2bdc5709edef92ac759196929de59dda0c7eec621bdac12fc33cbc8f122a8` |

- 元数据：[`video-metadata.json`](./video-metadata.json)
- 入口页：monitor.html（演示 run #126，仅验证真实创建/轮询；不计入官方 18 run）
- 验证：Chromium video element duration=22.6s, videoWidth=1440, videoHeight=900, readyState=4, error=null；官方 18 run 均 completed 并由 archive 记录（见 ../archive/）。
