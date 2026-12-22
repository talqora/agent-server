#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""生成 screenshots/README.md+SHA256SUMS 与 videos/video-metadata.json+README+SHA256SUMS。"""
from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
SHOTS = RECORD / "screenshots"
VIDEOS = RECORD / "videos"
SOLVE = RECORD / "00-测试方案与场景确认"
RESULT = Path("/tmp/rag261220bench/video-capture-result.json")

SHOT_DESC = {
    "00-monitor-idle.png": "monitor.html 初始页：真实本地评测 API 代理的 B0 演示 run 监控（不计入正式统计）",
    "01-monitor-running.png": "monitor.html 运行中：演示 run 真实创建后轮询进度",
    "02-monitor-completed.png": "monitor.html completed：演示 run 完成并显示 nDCG@10",
    "03-overview-top.png": "报告总览页顶部：范围/模型/边界与关键卡片（正式 runs、B0 nDCG@10、P0-INGEST 状态、gold v2 覆盖）",
    "04-comparisons.png": "相对 B0 同题配对对比表（nDCG@10 Δ/95% CI/p/BH-FDR q）",
    "05-runs-table.png": "正式 runs 总表（指标/零命中/候选命中/多样性/延迟/rerank fallback）",
    "06-funnel-diversity-packing.png": "候选漏斗/rerank 前后收益/多样性/packing 统计表",
    "07-failure-attribution.png": "确定性阶段失败归因（F-RECALL/F-FUSION/F-RERANK/F-PACK/F-CHUNK/F-REWRITE）",
    "08-chunk-quality.png": "splitter-v2 各切分配置 chunk 质量与 gold evidence 覆盖",
    "09-rewrite-main-and-diagnostic.png": "Query 改写主集统计 + Q3 诊断切片 off/rule/llm 汇总",
    "10-ingest-parity.png": "P0-INGEST 真实上传/COS/Pulsar/worker 摄取 vs 直建索引样本一致性门禁",
    "11-models-strict-audit.png": "模型清单、严格性审计、数据集/派生 gold 与单组件延迟基准",
    "12-cases-index.png": "逐题证据链代表案例索引",
    "13-case-evidence.png": "代表案例完整证据链页（gold/改写/候选/rerank/packing/top10/归因）",
    "14-best-run-detail.png": "最佳组 run 详情页（指标+95%CI/切片/延迟/索引/归因）",
    "15-b0-run-detail.png": "B0 基线 run 详情页",
    "16-archive-files.png": "archive 归档文件列表页",
}


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    cap = json.loads(RESULT.read_text(encoding="utf-8")) if RESULT.is_file() else {}
    demo_run_id = str(cap.get("demoRunId") or "").lstrip("#")
    if demo_run_id:
        (RECORD / "archive" / "extra_demo_runs.json").write_text(
            json.dumps(
                {
                    "generatedAt": now(),
                    "policy": "媒体录制过程中通过 monitor.html 经本地评测 API 真实创建/轮询的 B0 配置演示 run；复用 B0 KB 与 rerank 缓存，不计入正式 run 统计",
                    "runs": [
                        {
                            "runId": int(demo_run_id),
                            "config": "B0（production_knowledge, splitter-v2 500/800/50, hybrid, k20, local rerank top40, doc1, rule）",
                            "purpose": "连续录屏与运行截图真实过程证据",
                            "demoNdcg10Text": cap.get("demoNdcg"),
                        }
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    # screenshots
    rows = []
    for p in sorted(SHOTS.glob("*.png")):
        rows.append(f"| `{p.name}` | {SHOT_DESC.get(p.name, '真实运行截图')} | {p.stat().st_size} | `{sha256(p)}` |")
    shots_readme = f"""# screenshots · 261220 BEIR 检索与召回优化本地模型基准

- 生成方式：`00-测试方案与场景确认/generate_pages.py` 由真实 `archive/` 渲染报告页，`serve_pages.py` 本地服务，`capture_media.js` 使用 Playwright 无头 Chromium（1440×900）真实操作截图；同一录制上下文产出 `videos/01-benchmark-run-and-report-review.webm`。
- 数字口径：页面数字全部来自 `archive/analysis_summary.json`、`comparisons.json`、`chunk_quality.json`、`rewrite_diagnostic.json`、`ingest_parity.json`、`failure_attribution.json`、run report；演示 run #{demo_run_id or '?'} 经 monitor 页真实创建/轮询，不计入正式统计。
- 边界：本地 Q8_0/nvfp4 量化模型；B0 全量索引为 ProductionKnowledgeTarget 直建 + 样本级真实摄取 parity；未测中文/生成/生产并发 SLA。
- 说明：截图数字与正文/存档同源；未裁剪或覆盖失败信息。

| 文件 | 说明 | bytes | SHA256 |
|---|---|---:|---|
""" + "\n".join(rows) + "\n"
    (SHOTS / "README.md").write_text(shots_readme, encoding="utf-8")
    (SHOTS / "SHA256SUMS").write_text(
        "\n".join(f"{sha256(p)}  {p.name}" for p in sorted(SHOTS.glob("*.png"))) + "\n", encoding="utf-8"
    )

    # videos
    vfiles = sorted(VIDEOS.glob("*.webm"))
    if not vfiles:
        raise SystemExit("no webm in videos/")
    video_path = vfiles[0]
    verify: dict[str, Any] = {}
    try:
        out = subprocess.run(
            ["node", str(SOLVE / "verify_video.js"), str(video_path)],
            capture_output=True, text=True, timeout=60,
        )
        if out.returncode == 0 and out.stdout.strip():
            verify = json.loads(out.stdout.strip().splitlines()[-1])
    except Exception as exc:
        verify = {"verifyError": str(exc)}
    meta = {
        "videos": [
            {
                "file": video_path.name,
                "scenario": "B0 配置演示 run 真实创建/轮询（monitor.html via 本地评测 API 代理）→ 完成 → 连续浏览报告总览/对比/漏斗/切分/改写/摄取/模型/逐题证据/run详情/归档",
                "runIds": [int(demo_run_id)] if demo_run_id else [],
                "steps": [
                    "打开 monitor.html 并点击创建（真实 POST /api/internal/agent-eval/runs，B0 配置）",
                    "轮询运行中→completed 并截图 01/02",
                    "浏览 index.html 总览/配对对比/runs 表（截图 03/04/05）",
                    "浏览 funnel.html 漏斗/多样性/packing/失败归因（06/07）",
                    "浏览 chunks.html 切分质量（08）",
                    "浏览 rewrite.html 改写主集与 Q3 诊断（09）",
                    "浏览 ingest.html P0-INGEST 门禁（10）",
                    "浏览 models.html 严格性/延迟基准（11）",
                    "浏览 cases.html 与代表案例证据链（12/13）",
                    "浏览最佳/B0 run 详情与 archive 页（14/15/16）",
                ],
                "durationSeconds": verify.get("duration") if isinstance(verify.get("duration"), (int, float)) else cap.get("durationSeconds"),
                "width": verify.get("width") or 1440,
                "height": verify.get("height") or 900,
                "bytes": video_path.stat().st_size,
                "sha256": sha256(video_path),
                "codec": "VP9/WebM (Chromium recordVideo)",
                "decodeVerification": verify,
                "notCropped": True,
                "note": "未裁剪/未拼接/未遮盖；覆盖真实创建/轮询与失败/归因/边界页面；演示 run 不计入正式统计。",
            }
        ]
    }
    (VIDEOS / "video-metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (VIDEOS / "README.md").write_text(
        f"""# videos · 261220 BEIR 检索与召回优化本地模型基准

- 录屏：`{video_path.name}`（WebM，约 {meta['videos'][0]['durationSeconds']} 秒，1440×900，{video_path.stat().st_size} bytes），由 Playwright `recordVideo` 连续录制真实操作过程（未裁剪/未拼接/未遮盖）。
- 内容：monitor.html 真实创建并轮询 B0 演示 run #{demo_run_id or '?'}（不计入正式统计）→ 完成 → 连续浏览总览、配对对比、漏斗/多样性/打包/归因、切分质量、Query 改写与 Q3 诊断、P0-INGEST、模型与严格性、逐题证据链、run 详情与归档页。
- 校验：`video-metadata.json` 记录 SHA256/时长/分辨率/解码验证（Chromium 加载 WebM 后读取 duration/readyState/width/height）；`SHA256SUMS` 覆盖本目录文件。
- 边界：演示 run 复用 B0 隔离 KB 与本地 rerank 缓存（延迟偏热，不代表冷请求）；正式质量结论以 archive/ 与分析文档为准。
""",
        encoding="utf-8",
    )
    entries = []
    for p in sorted(VIDEOS.iterdir()):
        if p.is_file() and p.name != "SHA256SUMS":
            entries.append(f"{sha256(p)}  {p.name}")
    (VIDEOS / "SHA256SUMS").write_text("\n".join(entries) + "\n", encoding="utf-8")
    print("media metadata ok: shots", len(rows), "video", video_path.name, "decode", verify)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
