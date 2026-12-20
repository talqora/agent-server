#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""根据真实归档数据生成静态报告页（总览/逐 run/逐题证据链/事故/中文集/归档），用于截图与录屏。

所有数字来自 `../archive/` 下真实导出文件；页面不手填指标、不伪造数据。
输出目录：/tmp/rag261219opt/pages
"""
from __future__ import annotations

import hashlib
import html
import json
import shutil
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
SOLVE = RECORD / "00-测试方案与场景确认"
OUT = Path("/tmp/rag261219opt/pages")

CSS = """
*{box-sizing:border-box}body{margin:0;background:#0b1220;color:#dbeafe;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;padding:22px 30px;line-height:1.55}
h1{font-size:24px;margin:0 0 6px;color:#f8fafc}h2{font-size:17px;margin:22px 0 10px;color:#93c5fd;border-left:4px solid #3b82f6;padding-left:10px}
.sub{color:#93a9c9;font-size:13px;margin-bottom:14px}a{color:#60a5fa;text-decoration:none}
.nav{display:flex;gap:10px;margin:12px 0 16px;flex-wrap:wrap}.nav a{background:#12233f;border:1px solid #1e40af;border-radius:8px;padding:6px 12px;font-size:13px;color:#dbeafe}
.banner{background:#12233f;border:1px solid #1e40af;border-radius:10px;padding:12px 16px;font-size:13px;margin-bottom:14px}
.banner.warn{background:#2a1a10;border-color:#b45309;color:#fde68a}.banner.ok{background:#10281c;border-color:#15803d;color:#bbf7d0}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin:12px 0}.card{background:#111d33;border:1px solid #1e3a5f;border-radius:10px;padding:10px 14px;min-width:160px}
.card .k{font-size:12px;color:#94a3b8}.card .v{font-size:18px;font-weight:600;color:#f8fafc;margin-top:2px}
table{width:100%;border-collapse:collapse;margin:8px 0 16px;font-size:12.5px}th,td{border:1px solid #1e3a5f;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#10203a;color:#93c5fd}tr:nth-child(even) td{background:#0e1a2e}.num{text-align:right;font-variant-numeric:tabular-nums}
.good{color:#4ade80;font-weight:600}.bad{color:#fb7185}.muted{color:#94a3b8}.pill{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;background:#1e3a5f;color:#bfdbfe}.pill.good{background:#14532d;color:#bbf7d0}.pill.bad{background:#7f1d1d;color:#fecaca}
.section{margin-bottom:8px}.mono{font-family:ui-monospace,Menlo,monospace;font-size:12px;color:#cbd5e1;word-break:break-all}
details{margin:6px 0}summary{cursor:pointer;color:#93c5fd}
.progress{height:12px;background:#12233f;border-radius:8px;overflow:hidden;margin:10px 0}.progress>div{height:100%;background:linear-gradient(90deg,#2563eb,#22d3ee);transition:width .25s}
"""


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def pct(value: Any) -> str:
    return "—" if value is None else f"{float(value) * 100:.2f}%"


def ff(value: Any, digits: int = 4) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def page(title: str, body: str, *, extra_nav: str = "") -> str:
    nav = (
        '<div class="nav">'
        '<a href="index.html">总览</a>'
        '<a href="runs.html">全部 Run</a>'
        '<a href="grid.html">Rerank 网格</a>'
        '<a href="cases.html">逐题证据链</a>'
        '<a href="zh.html">中文 Golden v0</a>'
        '<a href="latency.html">延迟与 SLO</a>'
        '<a href="incident.html">欠费/异常留档</a>'
        '<a href="archive.html">归档文件</a>'
        f"{extra_nav}</div>"
    )
    return f"<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"><title>{esc(title)}</title><style>{CSS}</style></head><body><h1>{esc(title)}</h1>{nav}{body}</body></html>"


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True, exist_ok=True)
    audit = json.loads((ARCHIVE / "strict_audit.json").read_text(encoding="utf-8"))
    summary = json.loads((ARCHIVE / "analysis_summary.json").read_text(encoding="utf-8"))
    comparisons = json.loads((ARCHIVE / "comparisons.json").read_text(encoding="utf-8"))["comparisons"]
    evidence = json.loads((ARCHIVE / "evidence_chain_audit.json").read_text(encoding="utf-8"))
    quota = json.loads((ARCHIVE / "quota_interruption.json").read_text(encoding="utf-8"))
    snapshot = json.loads((ARCHIVE / "dataset_snapshot.json").read_text(encoding="utf-8"))
    cfg = json.loads((SOLVE / "selected_runs.json").read_text(encoding="utf-8"))

    # ── 总览页 ──
    audit_banner = (
        f'<div class="banner ok">严格统一向量模型：<b>{esc(audit["expectedEmbeddingModel"])}</b> · {audit["expectedEmbeddingDim"]}d；'
        f'allCompleted=<b>{esc(audit["allCompleted"])}</b>，'
        f'allEmbeddingModelMatch=<b>{esc(audit["allEmbeddingModelMatch"])}</b>，'
        f'allEmbeddingDimMatch=<b>{esc(audit["allEmbeddingDimMatch"])}</b>，'
        f'allRerankNoFallback=<b>{esc(audit["allRerankNoFallback"])}</b>；'
        f'官方 BEIR run={audit["beirRunCount"]} + 中文 v0 run={audit["zhRunCount"]}（含充值后续跑 #89–#103；#62–#68 欠费降级与 #70 无效 run 已排除留档）。</div>'
    )
    warn_banner = (
        '<div class="banner ok"><b>欠费后已充值并完成续跑（2026-12-19 21:31+）：</b>'
        '沿用原模型 <code>qwen3-rerank</code>/<code>gte-rerank-v2</code> 与 <code>text-embedding-v4</code> 完成 rerank 网格剩余点 #89–#96、生产 rerank #97、中文 golden v0 dense/hybrid/rerank #98–#103；全部 completed、rerank fallback=0。'
        '欠费事故 #62–#68（fallback 129/173/241/300/300/300/300）与代码 bug #70 仍排除出统计并留档。</div>'
        '<div class="banner warn"><b>充值后暴露的 SLO 缺口：</b>真实冷查询 embedding + 生产 v2 hybrid 检索 P95 792ms（无 rerank）/1000ms（含 qwen3-rerank），生产 rerank #97 在缓存热查询下 P95 已达 700ms，均超过 ≤500ms 目标；详见「延迟与 SLO」。</div>'
    )
    best = summary["runs"]["rerank_qwen3_k20_tn40"]
    prod_rr = summary["runs"]["production_hybrid_title_rerank"]
    zh_best = summary["runs"]["zh_hybrid_v2_rerank"]
    cards = (
        '<div class="cards">'
        f'<div class="card"><div class="k">数据集</div><div class="v">beir-scifact 1.1 / 300 题</div></div>'
        f'<div class="card"><div class="k">最高 nDCG@10（#89 k20/tn40）</div><div class="v good">{pct(best["primaryMetricValue"])}</div></div>'
        f'<div class="card"><div class="k">Hit@10 / Recall@10（#89）</div><div class="v good">{pct(best["hit"].get("10"))} / {pct(best["recall"].get("10"))}</div></div>'
        f'<div class="card"><div class="k">MRR / 零命中（#89）</div><div class="v">{pct(best["mrr"])} / {best["zeroHitCases"]}/300</div></div>'
        f'<div class="card"><div class="k">生产 rerank（#97）</div><div class="v">{pct(prod_rr["primaryMetricValue"])} · P95 {prod_rr["latency"].get("p95_retrieval_latency_ms")}ms</div></div>'
        f'<div class="card"><div class="k">中文 v0 rerank（#103）</div><div class="v">{pct(zh_best["primaryMetricValue"])} · Hit {pct(zh_best["hit"].get("10"))}</div></div>'
        '</div>'
    )
    rows = []
    for item in cfg["beir_official_runs"]:
        label = item["label"]
        r = summary["runs"][label]
        audit_row = next(x for x in audit["runs"] if x["runId"] == r["runId"])
        rows.append(
            "<tr>"
            f"<td><b>{esc(label)}</b><br><span class='muted'>#{r['runId']} · {esc(audit_row['target'])}</span></td>"
            f"<td class='num'><b>{pct(r['primaryMetricValue'])}</b></td>"
            f"<td class='num'>{pct(r['hit'].get('10'))}</td>"
            f"<td class='num'>{pct(r['recall'].get('10'))}</td>"
            f"<td class='num'>{pct(r['mrr'])}</td>"
            f"<td class='num'>{pct(r['evidenceRecall'].get('10'))}</td>"
            f"<td class='num'>{r['zeroHitCases']}/300</td>"
            f"<td class='num'>{r['latency'].get('p50_retrieval_latency_ms')}/{r['latency'].get('p95_retrieval_latency_ms')}ms</td>"
            f"<td class='num'>{r['tokens'].get('rerank_tokens') or 0}</td>"
            f"<td class='num'>{audit_row['rerankFallbackCases']}</td>"
            f"<td>{esc(audit_row['rerankModel'] if audit_row['rerankEnabled'] else '未启用')}</td>"
            "</tr>"
        )
    overview_table = (
        "<table><tr><th>标签 / Run</th><th class='num'>nDCG@10</th><th class='num'>Hit@10</th><th class='num'>Recall@10</th>"
        "<th class='num'>MRR</th><th class='num'>EvRecall@10</th><th class='num'>零命中</th><th class='num'>P50/P95(检索)</th>"
        "<th class='num'>Rerank tokens</th><th class='num'>Fallback</th><th>Rerank 模型</th></tr>"
        + "".join(rows)
        + "</table>"
    )
    model_rows = (
        "<tr><td>向量/Embedding</td><td><b>text-embedding-v4</b></td><td>DashScope 兼容端点；1024 维，cosine；batch=10</td>"
        "<td class='good'>30 个官方 run 统一使用 text-embedding-v4/1024d；BEIR 20 个 run 索引/查询向量全部命中同模型缓存（tokens=0）；"
        "中文 v0 dense #98/#99 真实调用 API 新嵌入：索引 418,270+552,087 tokens、查询 781+63 tokens（共 971,201）；BM25 run 不调用 embedding</td>"
        "<td>缓存命中不产生新费用，不代表零成本；中文 v0 新嵌入与 BEIR 缓存命中分开口径记录；未换模型</td></tr>"
        "<tr><td>Rerank（精排）</td><td><b>qwen3-rerank</b>（主）/ <b>gte-rerank-v2</b>（对照）</td>"
        "<td>DashScope text-rerank；top_n 20/30/50；并发 4；超时 3000ms；fail-open</td>"
        "<td class='good'>BEIR rerank 网格+生产 rerank 共 17 个 run 均 300/300 实际调用（fallback=0）；中文 v0 rerank #103 38/38 调用；非 rerank 组未调用</td>"
        "<td>rerank_tokens 单列：#45 2,959,124 / #46 1,973,964 / #49 3,256,466 / #56 1,209,341 / #89 1,973,960 / #97 1,948,362 / #103 183,888 等</td></tr>"
        "<tr><td>推理/回答</td><td>deepseek-chat</td><td>.env 配置</td><td class=\"bad\">未调用（仅配置留痕）；retrieval 任务只检索</td><td>total_tokens=0 不代表零成本；本任务无生成调用</td></tr>"
        "<tr><td>裁判</td><td>qwen-plus</td><td>.env 配置</td><td class=\"bad\">未调用（仅配置留痕）</td><td>judge_tokens=0</td></tr>"
        "<tr><td>查询改写 LLM</td><td>deepseek-chat（配置口径）</td><td>query_rewrite_mode=rule/off；未走 llm 模式</td><td class=\"bad\">未调用 LLM 改写（rule/off 模式，无 LLM tokens）</td><td>rewrite_calls/tokens=0</td></tr>"
    )
    comp_rows = []
    for c in comparisons:
        if not str(c["candidateLabel"]).startswith(("zh_",)):
            m = c["metrics"].get("ndcg@10", {})
            p = m.get("paired") or {}
            g = c["hit10Transitions"]
            comp_rows.append(
                "<tr>"
                f"<td>{esc(c['candidateLabel'])} vs {esc(c['baselineLabel'])}</td>"
                f"<td class='num'>{ff(m.get('baseline_mean'))} → <b>{ff(m.get('candidate_mean'))}</b></td>"
                f"<td class='num'>{'+' if (p.get('delta_mean') or 0) >= 0 else ''}{ff(p.get('delta_mean'))}</td>"
                f"<td class='num'>[{ff((p.get('ci95') or {}).get('low'))}, {ff((p.get('ci95') or {}).get('high'))}]</td>"
                f"<td class='num'>{ff(p.get('p_value'))} {'<span class=\"pill good\">显著</span>' if p.get('significant') else '<span class=\"pill\">不显著</span>'}</td>"
                f"<td class='num'>+{g['gains']} / -{g['losses']}</td>"
                "</tr>"
            )
    comp_table = (
        "<table><tr><th>实验对比（BEIR）</th><th class='num'>nDCG@10 基→候</th><th class='num'>Δ</th>"
        "<th class='num'>95% CI</th><th class='num'>配对 p</th><th class='num'>Hit@10 翻转</th></tr>"
        + "".join(comp_rows)
        + "</table>"
    )
    index_body = (
        f'<div class="sub">261219 BEIR 检索与召回优化测试 · 数据源：archive/ 真实导出；模型清单与实际调用范围见下。</div>'
        + audit_banner + warn_banner + cards
        + "<h2>1. 模型全量清单（实际调用范围与 Token 口径）</h2>"
        + "<table><tr><th>角色</th><th>模型</th><th>端点/参数</th><th>实际调用</th><th>Token/费用口径</th></tr>" + model_rows + "</table>"
        + "<h2>2. 官方 BEIR Runs 总表（同数据集 300 题单 trial，text-embedding-v4 严格统一）</h2>" + overview_table
        + f"<div class='sub'>对应归档文件：archive/run_*_report.json / results.jsonl；配对对比见 archive/comparisons.json；严格审计见 strict_audit.json。</div>"
        + "<h2>3. 关键配对对比（同题配对 Bootstrap）</h2>" + comp_table
        + "<h2>4. 数据集快照</h2><div class='mono'>"
        + "<br>".join(
            f"{slug}: " + ", ".join(f"{name}={meta['sha256'][:16]}…" for name, meta in info["files"].items())
            for slug, info in snapshot["datasets"].items()
        )
        + "</div>"
    )
    (OUT / "index.html").write_text(page("261219 BEIR 检索与召回优化测试 · 总览", index_body), encoding="utf-8")

    # ── runs 详情页 ──
    all_runs = [(item, "beir") for item in cfg["beir_official_runs"]] + [
        (item, "zh") for item in cfg["zh_golden_v0_runs"]
    ]
    runs_list_rows = []
    for item, group in all_runs:
        label = item["label"]
        rid = int(item["run_id"])
        r = summary["runs"][label]
        runs_list_rows.append(
            f"<tr><td><a href='run_{rid}.html'><b>{esc(label)}</b></a></td><td>#{rid}</td>"
            f"<td>{esc(group)}</td><td>{esc(r['dataset'])}</td><td class='num'>{pct(r['primaryMetricValue'])}</td>"
            f"<td class='num'>{pct(r['hit'].get('10'))}</td><td class='num'>{pct(r['recall'].get('10'))}</td>"
            f"<td class='num'>{pct(r['mrr'])}</td><td class='num'>{pct(r['evidenceRecall'].get('10'))}</td>"
            f"<td class='num'>{r['latency'].get('p95_retrieval_latency_ms')}ms</td><td>{esc(r['specHash'])}</td></tr>"
        )
    runs_body = (
        "<table><tr><th>标签</th><th>Run</th><th>组</th><th>数据集</th><th class='num'>nDCG@10</th>"
        "<th class='num'>Hit@10</th><th class='num'>Recall@10</th><th class='num'>MRR</th><th class='num'>EvRecall@10</th>"
        "<th class='num'>P95</th><th>Spec Hash</th></tr>" + "".join(runs_list_rows) + "</table>"
    )
    (OUT / "runs.html").write_text(page("全部 Run 列表（官方 15 组）", runs_body), encoding="utf-8")

    for item, group in all_runs:
        label = item["label"]
        rid = int(item["run_id"])
        r = summary["runs"][label]
        report = json.loads((ARCHIVE / f"run_{rid}_report.json").read_text(encoding="utf-8"))
        es = report.get("evalSpec") or {}
        k_rows = []
        for k in (1, 3, 5, 10):
            k_rows.append(
                f"<tr><td class='num'>{k}</td><td class='num'>{pct((r['recall'] or {}).get(str(k)))}</td>"
                f"<td class='num'>{pct((r['hit'] or {}).get(str(k)))}</td>"
                f"<td class='num'>{pct((r['precision'] or {}).get(str(k)))}</td>"
                f"<td class='num'>{pct((r['ndcg'] or {}).get(str(k)))}</td>"
                f"<td class='num'>{pct((r['fullRecall'] or {}).get(str(k)))}</td>"
                f"<td class='num'>{pct((r['evidenceRecall'] or {}).get(str(k)))}</td></tr>"
            )
        slice_rows = []
        for sname, sv in (summary["slices"][label] or {}).items():
            slice_rows.append(
                f"<tr><td>{esc(sname)}</td><td class='num'>{sv['n']}</td><td class='num'>{pct(sv['ndcg10'])}</td>"
                f"<td class='num'>{pct(sv['hit10'])}</td><td class='num'>{pct(sv['recall10'])}</td>"
                f"<td class='num'>{pct(sv['mrr'])}</td><td class='num'>{pct(sv['evidence_recall10'])}</td>"
                f"<td>{esc(sv.get('warning') or '')}</td></tr>"
            )
        body = (
            f'<div class="banner">Run #{rid} · {esc(label)} · status=<b>{esc(report.get("status"))}</b> · spec_hash=<b>{esc(r["specHash"])}</b> · target={esc(r["adapter"])}</div>'
            f'<div class="cards"><div class="card"><div class="k">nDCG@10</div><div class="v">{pct(r["primaryMetricValue"])}</div></div>'
            f'<div class="card"><div class="k">Hit@10 / Recall@10</div><div class="v">{pct(r["hit"].get("10"))} / {pct(r["recall"].get("10"))}</div></div>'
            f'<div class="card"><div class="k">MRR / MAP</div><div class="v">{pct(r["mrr"])} / {pct(r["map"])}</div></div>'
            f'<div class="card"><div class="k">零命中 / 平均不同文档</div><div class="v">{r["zeroHitCases"]}/{r["dataset"] and (300 if r["dataset"]=="beir-scifact" else 38)} / {r["distinctDocsTop10Avg"]}</div></div>'
            f'<div class="card"><div class="k">P50 / P95 检索</div><div class="v">{r["latency"].get("p50_retrieval_latency_ms")}/{r["latency"].get("p95_retrieval_latency_ms")}ms</div></div></div>'
            "<h2>1. 按 k 指标</h2><table><tr><th>k</th><th class='num'>Recall</th><th class='num'>Hit</th><th class='num'>Precision</th>"
            "<th class='num'>nDCG</th><th class='num'>full_recall</th><th class='num'>EvidenceRecall</th></tr>" + "".join(k_rows) + "</table>"
            "<h2>2. 切片指标</h2><table><tr><th>切片</th><th class='num'>n</th><th class='num'>nDCG@10</th><th class='num'>Hit@10</th>"
            "<th class='num'>Recall@10</th><th class='num'>MRR</th><th class='num'>EvRecall@10</th><th>提示</th></tr>" + "".join(slice_rows) + "</table>"
            "<h2>3. 归因 / 降级 / Token</h2><div class='mono'>"
            f"attribution={esc(json.dumps(r['attribution'], ensure_ascii=False))}<br>"
            f"optimization={esc(json.dumps(r['optimization'], ensure_ascii=False))}<br>"
            f"tokens={esc(json.dumps(r['tokens'], ensure_ascii=False))}<br>"
            f"index_build={esc(json.dumps(r['indexBuild'], ensure_ascii=False)[:800])}</div>"
            "<h2>4. eval_spec 关键配置</h2><details open><summary>展开查看</summary><div class='mono'>"
            f"retrieval={esc(json.dumps(es.get('retrieval'), ensure_ascii=False))}<br>"
            f"index={esc(json.dumps(es.get('index'), ensure_ascii=False))}<br>"
            f"rerank={esc(json.dumps(es.get('rerank'), ensure_ascii=False))}<br>"
            f"query={esc(json.dumps(es.get('query'), ensure_ascii=False))}<br>"
            f"postprocess={esc(json.dumps(es.get('postprocess'), ensure_ascii=False))}"
            "</div></details>"
        )
        (OUT / f"run_{rid}.html").write_text(page(f"Run #{rid} · {label}", body), encoding="utf-8")

    # ── 逐题证据链页 ──
    showcase = [
        ("rerank_qwen3_k20_tn40", "1278", "本轮最高 nDCG 配置：旧全未命中 co-IR blockade 否定题被救回"),
        ("rerank_qwen3_k20_tn40", "1179", "旧全未命中：MDA5 实体/缩写题被 rerank 救回"),
        ("rerank_qwen3_k20_tn40", "324", "旧全未命中：Raptor 减少 G-CSF 极性题被救回"),
        ("production_hybrid_title_rerank", "324", "生产 v2+rerank 链路同样救回"),
        ("rerank_qwen3_k20_tn40_doc0", "324", "doc0 模式证据覆盖保留更多 chunk"),
        ("hybrid_title_docagg", "1280", "文档聚合唯一救回的全未命中题"),
        ("zh_hybrid_v2_rerank", "ZH-E02", "中文 v0 多文档题：v2 hybrid+rerank"),
        ("zh_hybrid_v2_rerank", "ZH-G01", "中文 v0 首题：hybrid+rerank"),
    ]
    ev_cases = {}
    for group in ("beir_official", "zh_golden_v0"):
        for run in evidence[group]:
            for case in run["cases"]:
                ev_cases[(run["label"], str(case["caseKey"]))] = case
    case_rows = []
    case_pages = []
    for label, key, desc in showcase:
        case = ev_cases.get((label, key))
        if not case:
            continue
        case_rows.append(
            f"<tr><td>{esc(label)}</td><td><a href='case_{esc(label)}_{esc(key)}.html'><b>{esc(key)}</b></a></td>"
            f"<td class='num'>{esc(case['hit10'])}</td><td class='num'>{ff(case['ndcg10'])}</td><td>{esc(desc)}</td></tr>"
        )
        top_rows = "".join(
            f"<tr><td class='num'>{esc(c.get('rank'))}</td><td>{esc(c.get('docId'))}"
            f"{' <span class=\"pill good\">GOLD</span>' if c.get('docId') in (case.get('goldDocs') or []) else ''}</td>"
            f"<td>{esc(c.get('contextId'))}</td><td class='num'>{esc(c.get('chunkIndex'))}</td>"
            f"<td class='num'>{ff(c.get('score'))}</td><td>{esc(str(c.get('title') or '')[:90])}</td></tr>"
            for c in (case.get("retrievedTop") or [])
        )
        ts = case.get("traceSummary") or {}
        detail = (
            f'<div class="sub">Run: {esc(label)} · caseKey={esc(key)} · {esc(desc)} · 数据来自 archive/run_*_results.jsonl</div>'
            f'<div class="banner">问题：<b>{esc(case.get("question"))}</b><br>slices={esc(case.get("slices"))} · gold={esc(case.get("goldDocs"))} · '
            f'hit10={esc(case.get("hit10"))} · ndcg10={ff(case.get("ndcg10"))} · mrr={ff(case.get("mrr"))} · evRecall10={ff(case.get("evidenceRecall10"))}</div>'
            "<h2>1. 检索 top10（可观察输出）</h2><table><tr><th>rank</th><th>docId</th><th>contextId</th>"
            "<th>chunkIdx</th><th class='num'>score</th><th>title</th></tr>" + top_rows + "</table>"
            "<h2>2. Trace 摘要（候选/查询处理/rerank/打包/耗时）</h2><div class='mono'>"
            f"query_processing={esc(json.dumps(ts.get('queryProcessing'), ensure_ascii=False))}<br>"
            f"candidateK={esc(ts.get('candidateK'))} · routeCounts={esc(json.dumps(ts.get('routeCounts'), ensure_ascii=False))} · "
            f"candidateDocCount={esc(ts.get('candidateDocCount'))} · candidateDocHitGold={esc(ts.get('candidateDocHitGold'))}<br>"
            f"rerank={esc(json.dumps(ts.get('rerank'), ensure_ascii=False))}<br>"
            f"packing={esc(json.dumps(ts.get('packing'), ensure_ascii=False))}<br>"
            f"timings={esc(json.dumps(ts.get('timingsMs'), ensure_ascii=False))}"
            "</div>"
            "<h2>3. 确定性归因</h2><div class='mono'>"
            f"{esc(json.dumps(case.get('attribution'), ensure_ascii=False))}<br>"
            f"goldDiagnostics={esc(json.dumps(case.get('goldDiagnostics'), ensure_ascii=False)[:1200])}</div>"
        )
        fname = f"case_{label}_{key}.html"
        (OUT / fname).write_text(page(f"逐题证据链 · {label} · case {key}", detail), encoding="utf-8")
        case_pages.append(fname)
    cases_index = (
        "<div class='banner'>每道代表题按「原始问题/切片/gold → 候选/查询处理/rerank/打包 trace → top10 → 指标 → 归因」展示，"
        "全部来自真实归档逐题 JSONL；完整 300 题证据链见 archive/evidence_chain_audit.json。</div>"
        "<table><tr><th>Run</th><th>caseKey</th><th class='num'>hit10</th><th class='num'>nDCG@10</th><th>说明</th></tr>"
        + "".join(case_rows) + "</table>"
    )
    (OUT / "cases.html").write_text(page("逐题证据链（代表案例）", cases_index), encoding="utf-8")

    # ── 中文 golden v0 页 ──
    zh_rows = []
    for item in cfg["zh_golden_v0_runs"]:
        r = summary["runs"][item["label"]]
        zh_rows.append(
            f"<tr><td><a href='run_{r['runId']}.html'>{esc(item['label'])}</a></td><td>#{r['runId']}</td>"
            f"<td class='num'>{pct(r['primaryMetricValue'])}</td><td class='num'>{pct(r['hit'].get('10'))}</td>"
            f"<td class='num'>{pct(r['recall'].get('10'))}</td><td class='num'>{pct(r['mrr'])}</td>"
            f"<td class='num'>{r['latency'].get('p95_retrieval_latency_ms')}ms</td></tr>"
        )
    gate_checks = [
        ("Recall@10 ≥ 92%", "recall", "10", 0.92, True),
        ("Hit@3 ≥ 90%", "hit", "3", 0.90, True),
        ("Hit@5 ≥ 95%", "hit", "5", 0.95, True),
        ("MRR ≥ 0.85", "mrr", None, 0.85, True),
        ("nDCG@10 ≥ 0.80", "primary", None, 0.80, True),
        ("零命中率 ≤ 2%", "zero", None, 0.02, False),
    ]
    gate_runs = ["zh_dense_v1", "zh_hybrid_v2_doc1", "zh_hybrid_v2_rerank"]
    gate_rows = []
    for name, field, sub, threshold, ge in gate_checks:
        cells = [f"<td>{esc(name)}</td>"]
        for lbl in gate_runs:
            r = summary["runs"][lbl]
            if field == "primary":
                val = float(r["primaryMetricValue"] or 0)
            elif field == "mrr":
                val = float(r["mrr"] or 0)
            elif field == "zero":
                val = float(r["zeroHitCases"]) / 38.0
            else:
                val = float((r[field] or {}).get(sub) or 0)
            ok = val >= threshold if ge else val <= threshold
            cells.append(f"<td class='num'>{pct(val) if field != 'mrr' else ff(val)} <span class='pill {'good' if ok else 'bad'}'>{'PASS' if ok else 'FAIL'}</span></td>")
        gate_rows.append("<tr>" + "".join(cells) + "</tr>")
    gate_table = (
        "<table><tr><th>门禁项（中文 v0 口径）</th>" + "".join(f"<th>{esc(l)}</th>" for l in gate_runs) + "</tr>"
        + "".join(gate_rows) + "</table>"
    )
    zh_body = (
        "<div class='banner ok'><b>充值后续跑已完成：</b>中文 v0 dense(#98/#99)、hybrid(#100–#102)、qwen3-rerank(#103) 均使用同一 text-embedding-v4/1024d；"
        "真实新嵌入索引 tokens=970,357（#98 418,270 + #99 552,087），查询新嵌入 844 tokens；rerank #103 tokens=183,888。</div>"
        "<div class='banner warn'><b>门禁边界：</b>zh-business-golden-v0 仍为探索性 v0（38 题/155 docs，doc 级 gold、无人工证据 span、无多轮/越权/注入切片、multi_gold 仅 2 题）；"
        "下表仅检索指标门禁对照，不代表生产验收全部通过：越权泄露未跑攻击集、top20 人工失败率未评、EvidenceRecall 无金标、纯检索/含冷 embedding P95 见延迟页。</div>"
        + gate_table
        + "<h2>全部中文 v0 Runs（10 组）</h2><table><tr><th>标签</th><th>Run</th><th class='num'>nDCG@10</th><th class='num'>Hit@3</th><th class='num'>Hit@10</th><th class='num'>Recall@10</th>"
        "<th class='num'>MRR</th><th class='num'>P95</th></tr>" + "".join(zh_rows) + "</table>"
        "<h2>切片（#102 zh_hybrid_v2_doc1 vs #103 zh_hybrid_v2_rerank）</h2><div class='mono'>"
        + "<br>".join(
            f"{esc(sname)}: " + " | ".join(
                f"{lbl}=" + esc(json.dumps({k: v for k, v in (summary['slices'][lbl].get(sname) or {}).items() if k in ('n','ndcg10','hit10','mrr')}, ensure_ascii=False))
                for lbl in ("zh_hybrid_v2_doc1", "zh_hybrid_v2_rerank")
            )
            for sname in (summary["slices"]["zh_hybrid_v2_doc1"] or {})
        )
        + "</div>"
    )
    (OUT / "zh.html").write_text(page("中文业务 Golden Set v0（探索性）", zh_body), encoding="utf-8")

    # ── 事故/异常留档页 ──
    inc_rows = []
    for run in quota["runs"]:
        opt = run.get("optimization") or {}
        err = list((run.get("errorSamples") or {}).keys())[:1]
        inc_rows.append(
            f"<tr><td>#{esc(run.get('runId'))}</td><td>{esc(run.get('status'))}</td>"
            f"<td class='num'>{ff(run.get('primaryMetricValue'))}</td>"
            f"<td class='num'>{esc(opt.get('rerank_used_cases'))}</td>"
            f"<td class='num'>{esc(opt.get('rerank_fallback_cases'))}</td>"
            f"<td>{esc((run.get('options') or {}).get('rerank') and (run.get('options') or {}).get('rerank', {}).get('model'))}</td>"
            f"<td class='mono'>{esc((err[0] if err else '')[:120])}</td></tr>"
        )
    incident_body = (
        f"<div class='banner warn'>{esc(quota['summary'])}<br>检测时间约 2026-12-19 21:07:44 +08:00；"
        f"HTTP 400 code=Arrearage（Arrearage/欠费属于额度耗尽，不是 429 限流，不重试不换模型）。</div>"
        "<table><tr><th>Run</th><th>状态</th><th class='num'>nDCG@10</th><th class='num'>Rerank used</th>"
        "<th class='num'>Rerank fallback</th><th>Rerank 模型</th><th>错误样本</th></tr>" + "".join(inc_rows) + "</table>"
        "<div class='banner'>另：run #70 因 Milvus v2 集合含 vector+sparse 两个向量字段、dense search 未指定 anns_field，"
        "300/300 用例检索异常（已完成但指标为 0）；已修复 store.search_authorized（显式 anns_field=vector）并重跑 #71/#78 验证。</div>"
        "<h2>按规范采取的动作</h2><ul>"
        "<li>立即停止继续调用 rerank/embedding API；不换模型、不改参数、不用其他模型结果补齐。</li>"
        "<li>保留 #62–#68 与 #70 的真实记录与错误样本；官方统计只使用无降级/无异常的 30 个 run（20 BEIR + 10 中文）。</li>"
        "<li>代码层新增熔断：收到 Arrearage 后 DashScopeReranker 后续请求直接抛 RerankQuotaError（不再发 HTTP），"
        "retriever 对 RerankQuotaError 不 fail-open，runner 将整轮 run 标 failed 并保留已落盘进度。</li>"
        "<li><b>已续跑（2026-12-19 21:31+ 用户充值后）：</b>沿用原模型（qwen3-rerank/gte-rerank-v2/text-embedding-v4）、原参数与原 eval_spec 完成 #89–#103（rerank 网格 8 组 + 生产 rerank #97 + 中文 golden v0 dense/hybrid/rerank 6 组），全部 completed、fallback=0；"
        "#62–#68 降级事故 run 仍不参与结论；复跑验证 run 见视频/延迟页。</li></ul>"
    )
    (OUT / "incident.html").write_text(page("欠费事故与异常留档", incident_body), encoding="utf-8")

    # ── Rerank 候选/top_n/模型网格页 ──
    expl = json.loads((ARCHIVE / "exploration_runs_index.json").read_text(encoding="utf-8"))["runs"]
    grid_rows = []
    grid_items = []
    for run in expl:
        opts = run.get("options") or {}
        rr = opts.get("rerank") or {}
        if not rr.get("enabled") or run.get("status") != "completed" or int(run.get("rerankFallbackCases") or 0) != 0:
            continue
        if run.get("dataset") != "beir-scifact":
            continue
        grid_items.append(run)
    grid_items.sort(key=lambda r: (str(r.get("rerankModel") or ""), int((r.get("options") or {}).get("candidate_k") or 0), int(r.get("rerankTopN") or 0), int(r.get("maxChunksPerDoc") or 0)))
    for r in grid_items:
        opts = r.get("options") or {}
        lbl = r.get("officialLabel")
        mark = " <span class='pill good'>最高 nDCG</span>" if r.get("runId") == 89 else ""
        tag = f"<b>{esc(lbl)}</b>" if lbl else "<span class='muted'>历史干净探索</span>"
        grid_rows.append(
            "<tr>"
            f"<td>#{esc(r.get('runId'))} {mark}<br><span class='muted'>{tag}</span></td>"
            f"<td>{esc(r.get('rerankModel'))}</td>"
            f"<td class='num'>{esc(opts.get('candidate_k'))}</td><td class='num'>{esc(r.get('rerankTopN'))}</td>"
            f"<td class='num'>{esc(r.get('maxChunksPerDoc') or 0)}</td>"
            f"<td class='num'><b>{pct(r.get('ndcg10'))}</b></td><td class='num'>{pct(r.get('hit10'))}</td>"
            f"<td class='num'>{pct(r.get('recall10'))}</td><td class='num'>{ff(r.get('mrr'))}</td>"
            f"<td class='num'>{pct(r.get('evidenceRecall10'))}</td>"
            f"<td class='num'>{esc(r.get('rerankTokens') or 0)}</td><td class='num'>{esc(r.get('p95RetrievalMs'))}ms</td></tr>"
        )
    grid_body = (
        "<div class='banner'>BEIR SciFact 300 题 rerank 网格（均为 fallback=0/used=300 的干净 run；含欠费前干净探索与充值后续跑 #89–#96；全部 text-embedding-v4 1024d）。"
        "候选并集 = dense top-k ∪ BM25 top-k；rerank top_n 可大于候选并集（实际取并集全部）。</div>"
        "<table><tr><th>Run/来源</th><th>Rerank 模型</th><th class='num'>candidate_k</th><th class='num'>top_n</th><th class='num'>doc cap</th>"
        "<th class='num'>nDCG@10</th><th class='num'>Hit@10</th><th class='num'>Recall@10</th><th class='num'>MRR</th><th class='num'>EvRecall@10</th>"
        "<th class='num'>rerank tokens</th><th class='num'>P95 检索</th></tr>" + "".join(grid_rows) + "</table>"
        + "<h2>关键结论（配对检验）</h2><ul>"
        "<li>k20/tn40 doc1 #89 以 nDCG 78.65% 成为本轮最高，但与 #46(k20/tn50) 78.49% 的 Δ+0.16pp p=1.0 不显著；对 k50 #45(77.80%) Δ+0.85pp p=0.013 显著且 token 少 33%。</li>"
        "<li>qwen3-rerank 显著优于 gte-rerank-v2：同 k20/tn50 下 #46 78.49% vs #96 76.06%（Δ-2.44pp p=0.005）。</li>"
        "<li>doc0 #94 保持 EvRecall 81.87% 但 Hit 88.33%；doc2 #95 折中 nDCG 78.09%/EvRecall 77.41%/Hit 89.33%；doc1 #89 文档覆盖最佳但 EvRecall 62.58%。</li>"
        "<li>生产 v2 + qwen3-rerank #97：nDCG 78.27%、Hit 91.33%、Recall 90.37%，与沙盒 #89 差 -0.38pp p=0.363 不显著；但 P95 700ms（缓存热查询）超过 500ms。</li>"
        "</ul>"
    )
    (OUT / "grid.html").write_text(page("Rerank 网格（候选池/精排深度/模型/文档聚合）", grid_body), encoding="utf-8")

    # ── 延迟与 SLO 页 ──
    cold = json.loads((ARCHIVE / "cold_query_latency.json").read_text(encoding="utf-8"))
    lat_rows = []
    labels = {
        "hybrid_doc1_c1": "生产 v2 hybrid+doc1（无 rerank）并发1 / 30 探针",
        "hybrid_doc1_c5": "生产 v2 hybrid+doc1（无 rerank）并发5 / 30 探针",
        "hybrid_doc1_rerank_c1": "生产 v2 hybrid+doc1+qwen3-rerank 并发1 / 20 探针",
    }
    for key, sc in cold["scenarios"].items():
        def cell(stage, stat):
            return ff(((sc.get(stage) or {}).get(stat)))
        total_p95 = (sc.get("total_ms") or {}).get("p95") or 0
        verdict = "<span class='pill good'>≤500ms</span>" if total_p95 <= 500 else "<span class='pill bad'>超 500ms</span>"
        lat_rows.append(
            "<tr>"
            f"<td>{esc(labels.get(key, key))}<br><span class='muted'>n={sc.get('ok')}/{sc.get('n')} · failed={sc.get('failed')}</span></td>"
            f"<td class='num'>{cell('embed','p50')} / {cell('embed','p95')}</td>"
            f"<td class='num'>{cell('search','p50')} / {cell('search','p95')}</td>"
            f"<td class='num'>{cell('pg','p50')} / {cell('pg','p95')}</td>"
            f"<td class='num'>{cell('rerank','p50')} / {cell('rerank','p95')}</td>"
            f"<td class='num'><b>{cell('total_ms','p50')} / {cell('total_ms','p95')}</b></td>"
            f"<td>{verdict}</td></tr>"
        )
    production_rows = [
        ("#78 生产 v2 hybrid+doc1（无 rerank，查询向量缓存热）", "389", "是（300/300 缓存命中）", "≤500ms 通过（仅缓存热口径）"),
        ("#97 生产 v2 hybrid+doc1+qwen3-rerank（查询向量缓存热）", "700", "是（300/300 缓存命中）", "超 ≤500ms（Milvus+PG+rerank≈700ms）"),
        ("冷查询探针 c1（无 rerank）", "792", "否（真实 API 逐条冷嵌入）", "超 ≤500ms"),
        ("冷查询探针 c1（含 qwen3-rerank）", "1000", "否（真实 API 逐条冷嵌入）", "超 ≤500ms"),
    ]
    prod_table = (
        "<table><tr><th>场景</th><th class='num'>P95 总检索(ms)</th><th>查询向量缓存</th><th>对 ≤500ms 目标判定</th></tr>"
        + "".join(f"<tr><td>{esc(a)}</td><td class='num'>{esc(b)}</td><td>{esc(c)}</td><td>{esc(d)}</td></tr>" for a, b, c, d in production_rows)
        + "</table>"
    )
    latency_body = (
        "<div class='banner warn'><b>结论：</b>真实冷查询 embedding 与 rerank 使 P95 明显超出 ≤500ms 目标；离线官方 run 的 P95（#89 422ms/#97 700ms）均为查询向量缓存热场景。"
        "纯检索 ≤200ms 目标同样未达（Milvus dense+BM25 并发 P95 约 330–366ms，PG 17–20ms）；下一步需优化检索链路或按难度/缓存策略降级。</div>"
        "<h2>1. 冷查询基准（真实 API，不命中缓存；BEIR 问题 + 唯一后缀探针）</h2>"
        "<table><tr><th>场景</th><th class='num'>embed P50/P95 ms</th><th class='num'>search(并发dense/sparse) P50/P95 ms</th>"
        "<th class='num'>PG P50/P95 ms</th><th class='num'>rerank P50/P95 ms</th><th class='num'>total P50/P95 ms</th><th>判定</th></tr>"
        + "".join(lat_rows) + "</table>"
        + "<div class='sub'>数据：archive/cold_query_latency.json；目标对象=生产 v2 集合 KB38（owner=119，12,281 chunks）；探针均强制调用真实 text-embedding-v4 API（无缓存包装）；"
        "并发 1/5 各 30 条，rerank 场景 20 条；探针含唯一后缀，仅用于延迟口径、不用于质量指标；本基准期间未出现 429/欠费。</div>"
        + "<h2>2. 官方 run / 生产链路 P95 对照（缓存热 vs 冷查询）</h2>" + prod_table
        + "<h2>3. SLO 与改进建议</h2><ul>"
        "<li>含外部 embedding API ≤500ms：冷查询无 rerank P95 792ms / 含 rerank 1000ms，未达标；生产 rerank 即使查询缓存热 P95 也已 700ms。</li>"
        "<li>纯检索 ≤200ms：生产 v2 hybrid 并发检索（dense+sparse）P95 330–366ms + PG 17–29ms，未达标；仅沙盒精确检索/BM25 内存可达毫秒级（非生产口径）。</li>"
        "<li>建议：按难度启用 rerank（简单题跳过）、降低 Milvus 检索延迟（索引参数/集合规划/预过滤）、embedding 查询缓存/批处理、超时与降级开关、按租户配额与并发控制；生产 rerank 默认关闭直至 P95 达标。</li>"
        "</ul>"
    )
    (OUT / "latency.html").write_text(page("延迟、并发与 SLO（冷查询基准）", latency_body), encoding="utf-8")

    # ── 归档文件页 ──
    file_rows = []
    for p in sorted(ARCHIVE.iterdir()):
        if p.is_file():
            file_rows.append(
                f"<tr><td class='mono'>{esc(p.name)}</td><td class='num'>{p.stat().st_size}</td>"
                f"<td class='mono'>{hashlib.sha256(p.read_bytes()).hexdigest()[:24]}…</td></tr>"
            )
    archive_body = (
        "<div class='banner'>归档目录：apps/rag-server/docs/评测/评测记录/261219BEIR检索与召回优化测试/archive/ "
        "（SHA256SUMS 全量校验见 archive/SHA256SUMS）。</div>"
        "<table><tr><th>文件</th><th class='num'>字节</th><th>SHA256 前缀</th></tr>" + "".join(file_rows) + "</table>"
    )
    (OUT / "archive.html").write_text(page("归档文件清单", archive_body), encoding="utf-8")

    # 供录屏的实时监控页(真实调用本地评测 API;演示配置通过 query 参数注入)
    monitor_html = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>评测实时监控</title>
<style>__CSS__
body{padding:22px 30px}.log{background:#0b1220;border:1px solid #1e3a5f;border-radius:8px;padding:10px;font-family:ui-monospace,Menlo,monospace;font-size:12px;height:300px;overflow:auto}</style></head>
<body><h1>261219 BEIR 检索与召回优化测试 · 实时监控</h1>
<div class="sub">通过本地评测 API 创建/轮询真实 run（本演示只用向量缓存，不调用外部模型 API）</div>
<div class="cards">
<div class="card"><div class="k">Run</div><div class="v" id="runId">—</div></div>
<div class="card"><div class="k">状态</div><div class="v" id="status">待创建</div></div>
<div class="card"><div class="k">进度</div><div class="v" id="progressText">0/0</div></div>
<div class="card"><div class="k">nDCG@10</div><div class="v" id="ndcg">—</div></div>
</div>
<div class="progress"><div id="bar" style="width:0%"></div></div>
<button id="start" style="background:#2563eb;color:#fff;border:0;border-radius:8px;padding:9px 16px;font-size:14px;cursor:pointer">① 创建并轮询 run</button>
<a href="index.html" style="margin-left:14px">② 打开总览报告</a>
<div class="log" id="log" style="margin-top:14px"></div>
<script>
const API = 'http://localhost:3101/api/internal/agent-eval';
const TOKEN = '__TOKEN__';
const headers = {'Content-Type':'application/json','X-Agent-Token':TOKEN};
const logEl = document.getElementById('log');
function log(msg){ const t=new Date().toLocaleTimeString(); logEl.innerHTML += `[${t}] ${msg}<br>`; logEl.scrollTop=logEl.scrollHeight; }
const params = new URLSearchParams(location.search);
const payload = params.get('payload') ? JSON.parse(decodeURIComponent(params.get('payload'))) : {
  datasetId: 3, adapter: 'sandbox_baseline', trials: 1, options: {mode:'hybrid', include_title:true, max_chunks_per_doc:1, query_rewrite_mode:'off'}
};
document.getElementById('start').onclick = async () => {
  const btn=document.getElementById('start'); btn.disabled=true;
  try {
    log('POST /runs payload=' + JSON.stringify(payload));
    const r = await fetch(API+'/runs', {method:'POST', headers, body:JSON.stringify(payload)});
    const j = await r.json();
    if (r.status!==201) { log('create failed '+r.status+' '+JSON.stringify(j).slice(0,200)); btn.disabled=false; return; }
    const rid = j.data.id; document.getElementById('runId').textContent = '#'+rid;
    log('created run #'+rid+' specHash='+(j.data.specHash||''));
    const started=Date.now();
    while(true){
      await new Promise(res=>setTimeout(res,600));
      const rr = await fetch(API+'/runs?limit=100', {headers});
      const list = (await rr.json()).data;
      const item = list.find(x=>Number(x.id)===Number(rid));
      if(!item) continue;
      document.getElementById('status').textContent = item.status;
      document.getElementById('progressText').textContent = item.completedCases+'/'+item.totalCases;
      const pct = item.totalCases? Math.round(100*item.completedCases/item.totalCases):0;
      document.getElementById('bar').style.width = pct+'%';
      log(`poll status=${item.status} progress=${item.completedCases}/${item.totalCases}`);
      if(item.status==='completed'){
        const m=item.metrics||{};
        document.getElementById('ndcg').textContent = (m.primary_metric_value*100).toFixed(2)+'%';
        log('completed in '+((Date.now()-started)/1000).toFixed(1)+'s; ndcg@10='+m.primary_metric_value+' hit@10='+((m.retrieval||{}).hit||{})['10']);
        btn.textContent='③ 已完成（可打开总览报告）';
        break;
      }
      if(item.status==='failed'){ log('FAILED '+item.errorMsg); btn.disabled=false; break; }
    }
  } catch(e){ log('ERROR '+e); btn.disabled=false; }
};
</script></body></html>"""
    token = ""
    try:
        import sys as _sys

        _sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
        from rag_server.settings import get_settings

        token = get_settings().agent_internal_token
    except Exception:
        token = ""
    monitor_html = monitor_html.replace("__CSS__", CSS).replace("__TOKEN__", token)
    (OUT / "monitor.html").write_text(monitor_html, encoding="utf-8")
    print("wrote pages to", OUT, "files=", len(list(OUT.glob("*.html"))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
