# videos · 261219 BEIR 检索与召回优化测试

## 0. 先讲人话：这段录屏怎么来的

`capture_media.js` 用 Playwright 无头 Chromium（1440×900）开启 `recordVideo`，先打开本地监控页点击“创建并轮询 run”，通过本地评测 API 真实创建演示 run #88（BEIR sandbox hybrid_title_docagg，配置同官方 #75，全部向量命中缓存、不调用外部模型 API），轮询到 completed（nDCG@10=73.58%）后，连续打开由真实归档渲染的总览/run #46/逐题证据链/中文 v0/欠费事故/归档页。录屏从点击开始到归档页结束连续未裁剪、未拼接、未遮盖失败/欠费内容；随后用本机 ms-playwright 自带 ffmpeg 校验为可解码 VP9 WebM（16.8s）。边界：欠费阻塞的续跑实验未执行，录屏不伪造续跑。

| 文件 | 时长 | 分辨率 | 字节 | SHA256 |
|---|---:|---|---:|---|
| `01-batch-run-and-report-review.webm` | 16.8s | 1440×900 | 4344627 | `1ba0332302d4d2dfaae7af48…` |

- 元数据：[`video-metadata.json`](./video-metadata.json)
- 录屏内容：真实创建/轮询演示 run #88（BEIR sandbox hybrid_title_docagg，配置同 #75，nDCG@10=73.58%）→ 完成 → 打开归档报告总览/run #46 详情/逐题证据链/中文 v0/欠费事故/归档文件页；连续未裁剪。
- 浏览器：本机 Playwright 1.65.1 无头 Chromium；报告页由 `00-测试方案与场景确认/generate_pages.py` 从真实归档/API 渲染，非手填数字。
- 边界：第一阶段录屏拍摄时续跑尚未执行（受 DashScope Arrearage 阻塞），录屏不伪造续跑；欠费与失败详情见 `../archive/quota_interruption.json` 与事故页截图；充值后的真实续跑验证（#104）与更新报告页浏览见 02 号录屏。
- 校验哈希见 `SHA256SUMS`。

## 充值后续跑录屏（2026-12-19 21:4x）

| 文件 | 时长 | 分辨率 | 字节 | SHA256 |
|---|---:|---|---:|---|
| `02-resume-rerank-and-report-review.webm` | 29.44s | 1440×900 | 6242427 | `d84bbf869f32cc82e66e94e5…` |

- 内容：monitor 页真实创建/轮询/完成 BEIR rerank 复跑验证 run #104（同 #89 spec，qwen3-rerank top40，nDCG 78.48%、300/300、fallback=0）→ 浏览更新后的总览/网格/中文 dense+hybrid+rerank/延迟 SLO/生产 rerank #97/事故续跑/归档/逐题证据链页面；连续未裁剪，29.44s。
- 复现验证：#104 与 #89 nDCG 差 -0.17pp（±1pp 内），不计入官方 30 组统计。
- 元数据见 `video-metadata.json`。
