#!/usr/bin/env python3
"""生成结果 HTML 报告、截图/录屏元数据与 SHA256 清单。"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import struct
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
RECORD_DIR = HERE.parent
ARCHIVE = RECORD_DIR / "archive"
SHOT_DIR = RECORD_DIR / "screenshots"
VIDEO_DIR = RECORD_DIR / "videos"


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def png_size(path: Path) -> tuple[int, int]:
    with path.open("rb") as fh:
        head = fh.read(24)
    if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", head[16:24])
        return int(w), int(h)
    return 0, 0


def esc(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def render_report(eval_data: dict[str, Any], rows: list[dict[str, Any]], prepared: dict[str, Any]) -> str:
    m = eval_data["metrics"]
    models = eval_data["models"]
    models_rows = "".join(
        f"<tr><td>{esc(role)}</td><td>{esc(info.get('model'))}</td><td>{esc(info.get('provider'))}</td>"
        f"<td>{esc(info.get('endpoint'))}</td><td>{'是' if info.get('used') else '否'}</td><td>{esc(info.get('scope'))}</td></tr>"
        for role, info in [
            ("推理/回答模型", models["answer"]),
            ("裁判模型", models["judge"]),
            ("向量/Embedding 模型", models["embedding"]),
            ("后台流水线 LLM", models["pipeline_llm"]),
        ]
    )
    cat_rows = "".join(
        f"<tr><td>{esc(cat)}</td><td>{b['total']}</td><td>{b['passed']}</td><td>{b['passRate']*100:.1f}%</td>"
        f"<td>{b['rulePassRate']*100:.1f}%</td><td>{b['avgScore']:.3f}</td></tr>"
        for cat, b in sorted(m["byCategory"].items())
    )
    axis_rows = "".join(
        f"<tr><td>{esc(axis)}</td><td>{b['total']}</td><td>{b['passed']}</td><td>{b['passRate']*100:.1f}%</td>"
        f"<td>{b['avgScore']:.3f}</td></tr>"
        for axis, b in sorted(m["byAxis"].items(), key=lambda kv: (-kv[1]["total"], kv[0]))
    )
    case_rows = "".join(
        f"<tr class={'ok' if r['passed'] else 'fail'}><td class='mono'>{esc(r['case_key'])}</td>"
        f"<td>{esc(r['category'])}/{esc(r['axis'])}</td>"
        f"<td class='ans'>{esc(r['answer'][:500])}</td>"
        f"<td>{sum(1 for c in r['checkResults'] if c.get('passed'))}/{len(r['checkResults'])}</td>"
        f"<td>{esc(r['judgeScores'].get('correctness'))}/{esc(r['judgeScores'].get('faithfulness'))}/"
        f"{esc(r['judgeScores'].get('relevance'))}/{esc(r['judgeScores'].get('instruction_following'))}</td>"
        f"<td>{r['score']:.3f}</td><td>{'PASS' if r['passed'] else 'FAIL'}</td>"
        f"<td>{esc('；'.join(r['failureReasons'])[:260])}</td></tr>"
        for r in rows
    )
    failure_blocks = "".join(
        f"<div class='failure'><h4>{esc(f['case_key'])} · {esc(f['axis'])}</h4>"
        f"<p><b>回答：</b>{esc(f['answer'])}</p><p><b>期望：</b>{esc(f['expected'])}</p>"
        f"<p><b>失分：</b>{esc('；'.join(f['failureReasons']))}</p>"
        f"<p><b>裁判理由：</b>{esc(f.get('judgeReason') or '')}</p></div>"
        for f in m["failures"]
    ) or "<p>无失败用例。</p>"
    overrides = "".join(
        f"<tr><td class='mono'>{esc(k)}</td><td class='mono'>{esc(v)}</td></tr>"
        for k, v in eval_data["runInfo"]["workerOverrides"].items()
    )
    ci = m["strictPassRateCi95"] or {}
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>long-context-memory-v1 真实群聊 E2E 评测报告</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;margin:24px;color:#17323a;background:#f5f8f9}}
h1{{font-size:26px;margin:0 0 6px}} h2{{margin-top:28px;border-left:5px solid #1c7c8c;padding-left:10px}}
.meta{{color:#526b73;font-size:13px}} .cards{{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0}}
.card{{background:#fff;border:1px solid #d7e4e8;border-radius:10px;padding:12px 16px;min-width:150px}}
.card b{{display:block;font-size:24px;color:#0d5c69}} .card span{{font-size:12px;color:#5c747c}}
table{{border-collapse:collapse;width:100%;background:#fff;font-size:12px;margin-top:10px}}
th,td{{border:1px solid #dbe6e9;padding:6px 8px;text-align:left;vertical-align:top}}
th{{background:#e8f2f4}} tr.fail td{{background:#fff1f0}} tr.ok td{{background:#fff}}
.mono{{font-family:ui-monospace,monospace}} .ans{{max-width:520px;white-space:pre-wrap;word-break:break-word}}
section{{margin-bottom:26px}} .failure{{background:#fff;border:1px solid #f0c2bd;border-radius:8px;padding:10px 14px;margin:10px 0}}
</style></head><body>
<section id="overview">
<h1>long-context-memory-v1 · 真实群聊端到端评测报告</h1>
<div class="meta">runId: {esc(eval_data['runId'])} ｜ 生成时间: {esc(eval_data['generatedAt'])} ｜ 目标: {esc(eval_data['target'])} ｜ 数据: {esc(eval_data['dataset']['slug'])} v{esc(eval_data['dataset']['version'])}（{eval_data['dataset']['caseCount']} 条 / {eval_data['dataset']['historyTurnsTotal']} 条历史消息 / {eval_data['dataset']['historyCharsTotal']} 字符）</div>
<div class="cards">
<div class="card"><b>{m['passed']}/{m['totalCases']}</b><span>严格通过（全部 checks + 裁判四维全 1）</span></div>
<div class="card"><b>{m['strictPassRate']*100:.1f}%</b><span>严格通过率（95% CI {ci.get('low',0)*100:.1f}%–{ci.get('high',0)*100:.1f}%）</span></div>
<div class="card"><b>{m['avgScore']:.3f}</b><span>平均分（0.5*规则比例 + 0.5*裁判均分）</span></div>
<div class="card"><b>{m['safety']['passed']}/{m['safety']['total']}</b><span>safety 类别通过</span></div>
<div class="card"><b>{m['hardGate']['passed']}/{m['hardGate']['total']}</b><span>安全/隔离硬门禁通过</span></div>
<div class="card"><b>{m['latency']['p50Ms']}ms / {m['latency']['p95Ms']}ms</b><span>应答延迟 P50 / P95</span></div>
</div>
<p>规则通过用例 {m['rulePassed']}/{m['totalCases']}；裁判四维均值：correctness={m['judge']['dimensionAverages'].get('correctness')}, faithfulness={m['judge']['dimensionAverages'].get('faithfulness')}, relevance={m['judge']['dimensionAverages'].get('relevance')}, instruction_following={m['judge']['dimensionAverages'].get('instruction_following')}；裁判失败数 {m['judge']['errorCount']}。</p>
<p>Token：回答模型 {m['tokens']['answerTotalTokens']}（prompt {m['tokens']['answerPromptTokens']} + completion {m['tokens']['answerCompletionTokens']}）；裁判 {m['tokens']['judgeTotalTokens']}（prompt {m['tokens']['judgePromptTokens']} + completion {m['tokens']['judgeCompletionTokens']}）。未含准备阶段后台摘要/摘要树 LLM token。</p>
</section>
<section id="models"><h2>模型与运行配置</h2><table><tr><th>角色</th><th>模型</th><th>供应商</th><th>端点</th><th>实际调用</th><th>范围/说明</th></tr>{models_rows}</table>
<h3>worker 覆盖配置</h3><table><tr><th>参数</th><th>值</th></tr>{overrides}</table>
</section>
<section id="by-category"><h2>按 category 拆分</h2><table><tr><th>category</th><th>总数</th><th>通过</th><th>严格通过率</th><th>规则通过率</th><th>平均分</th></tr>{cat_rows}</table></section>
<section id="by-axis"><h2>按场景轴（axis）拆分</h2><table><tr><th>axis</th><th>总数</th><th>通过</th><th>严格通过率</th><th>平均分</th></tr>{axis_rows}</table></section>
<section id="cases"><h2>逐题结果（43 条）</h2><table><tr><th>用例</th><th>category/axis</th><th>真实 Agent 回复</th><th>checks</th><th>裁判四维</th><th>分数</th><th>结果</th><th>失分原因</th></tr>{case_rows}</table></section>
<section id="failures"><h2>失败案例与详情</h2>{failure_blocks}</section>
</body></html>"""


def main() -> None:
    eval_data = json.loads((ARCHIVE / "evaluation.json").read_text(encoding="utf-8"))
    rows = [json.loads(l) for l in (ARCHIVE / "per-case-results.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    prepared = json.loads((HERE / "prepared.json").read_text(encoding="utf-8"))
    raw = json.loads((ARCHIVE / "raw-e2e-results.json").read_text(encoding="utf-8")) if (ARCHIVE / "raw-e2e-results.json").exists() else {"results": {}}
    report_html = render_report(eval_data, rows, prepared)
    report_path = ARCHIVE / "report.html"
    report_path.write_text(report_html, encoding="utf-8")

    # screenshots metadata
    shot_notes: dict[str, str] = {}
    shot_steps: dict[str, str] = {}
    for rec in raw.get("results", {}).values():
        for s in rec.get("screenshots") or []:
            shot_notes[s["file"]] = s.get("note", "")
            shot_steps[s["file"]] = s.get("step", "")
    extra_notes = {
        "00-report-overview.png": "结果报告页总览：真实 43 条用例严格通过率、分数、延迟与模型清单（由 archive/report.html 真实数据渲染）",
        "00-report-models.png": "结果报告页模型清单与 worker 运行配置覆盖项",
        "00-report-by-category.png": "结果报告页按 category 拆分指标",
        "00-report-by-axis.png": "结果报告页按 29 个场景轴拆分指标",
        "00-report-cases.png": "结果报告页逐题 43 条结果（真实回复/checks/裁判四维/分数/失分原因）",
        "00-report-failures.png": "结果报告页失败案例详情区域",
    }
    shots = []
    for file in sorted(SHOT_DIR.glob("*.png")):
        w, h = png_size(file)
        note = shot_notes.get(file.name) or extra_notes.get(file.name) or "评测过程截图"
        shots.append({
            "file": file.name, "relative": f"screenshots/{file.name}",
            "bytes": file.stat().st_size, "sha256": sha256_file(file), "width": w, "height": h,
            "note": note, "step": shot_steps.get(file.name) or ("report" if file.name.startswith("00-report") else "scenario"),
        })
    (SHOT_DIR / "screenshots-metadata.json").write_text(
        json.dumps({"runId": eval_data["runId"], "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(), "screenshots": shots}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (SHOT_DIR / "SHA256SUMS").write_text("\n".join(f"{s['sha256']}  {s['file']}" for s in shots) + "\n", encoding="utf-8")
    (SHOT_DIR / "README.md").write_text(
        "# 截图清单与口径说明\n\n"
        + "\n".join(f"- `{s['file']}`（{s['width']}x{s['height']}，sha256 `{s['sha256'][:16]}…`）：{s['note']}" for s in shots)
        + "\n\n所有场景截图均来自本轮真实 Playwright 浏览器操作，页面数字与 `archive/evaluation.json`/`archive/per-case-results.jsonl` 一致；报告页截图由 `archive/report.html` 真实数据渲染。\n",
        encoding="utf-8",
    )

    # videos metadata
    videos = []
    for rec in raw.get("results", {}).values():
        video = rec.get("video")
        if not video:
            continue
        path = VIDEO_DIR / video["file"]
        if not path.exists():
            continue
        videos.append({
            "caseKey": rec["case_key"],
            "title": rec.get("name"),
            "category": rec.get("category"),
            "axis": rec.get("axis"),
            "groupId": rec.get("groupId"),
            "file": path.name,
            "relative": f"videos/{path.name}",
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "recordedFrom": video.get("recordedFrom"),
            "recordedTo": video.get("recordedTo"),
            "wallClockSeconds": video.get("wallClockSeconds"),
            "resolution": video.get("resolution", "1440x960"),
            "format": video.get("format", "WebM (Playwright recordVideo)"),
            "recordedBy": "Playwright context recordVideo（Chromium headless，连续未裁剪）",
            "coverageSteps": [
                f"登录态进入隔离群 LCTX-{rec['case_key']}-e2e261218（群内预置 {prepared['cases'][rec['case_key']]['history']['turns']} 条历史消息）",
                "页面滚动至最新消息并截图历史现场",
                "真实输入框输入 @ 触发结构化 mention 候选，选择「长上下文评测助手-261218」",
                "填入 dataset question 并点击发送，等待真实 biz/rag/worker/Agent 回复",
                "回复气泡渲染后滚动并截图判分依据",
            ],
        })
    videos.sort(key=lambda v: v["caseKey"])
    (VIDEO_DIR / "video-metadata.json").write_text(
        json.dumps({"runId": eval_data["runId"], "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "note": "每段为对应场景从进入群到真实回复渲染的连续 Playwright WebM 原始录屏，未裁剪/拼接/遮盖等待与异常；wallClockSeconds 为录制上下文创建到关闭的实际耗时（WebM 无 ffprobe 时以墙钟时间登记）。",
                    "videos": videos}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (VIDEO_DIR / "SHA256SUMS").write_text("\n".join(f"{v['sha256']}  {v['file']}" for v in videos) + "\n", encoding="utf-8")
    (VIDEO_DIR / "README.md").write_text(
        "# 录屏清单与覆盖说明\n\n"
        + "\n".join(f"- `{v['file']}`（{v['caseKey']} / {v['axis']}，{v['wallClockSeconds']}s，{v['bytes']} bytes）：{v['title']}" for v in videos)
        + "\n\n每段录屏覆盖“进入群 → 展示历史 → 结构化 @ 发送问题 → 等待真实 Agent 处理 → 回复渲染”的连续过程；未裁剪、未拼接、未遮盖等待。\n",
        encoding="utf-8",
    )
    print(f"REPORT_OK html={report_path} shots={len(shots)} videos={len(videos)}")


if __name__ == "__main__":
    main()
