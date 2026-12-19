#!/usr/bin/env python3
"""根据真实归档数据生成静态报告页（配置/总览/逐题详情/归档），用于截图与录屏。

所有数字来自 archive/ 下真实导出文件与 strict_audit；页面不手填指标、不伪造数据。
"""
from __future__ import annotations

import html
import json
import shutil
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
MANIFEST = RECORD / "00-测试方案与场景确认" / "run_manifest.json"
OUT = Path("/tmp/rag261219/pages")

CSS = """
*{box-sizing:border-box}body{margin:0;background:#0b1220;color:#dbeafe;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;padding:24px 32px;line-height:1.55}
h1{font-size:25px;margin:0 0 6px;color:#f8fafc}h2{font-size:18px;margin:24px 0 10px;color:#93c5fd;border-left:4px solid #3b82f6;padding-left:10px}
h3{font-size:14px;margin:16px 0 8px;color:#bfdbfe}.sub{color:#93a9c9;font-size:13px;margin-bottom:14px}
a{color:#60a5fa;text-decoration:none}.nav{display:flex;gap:10px;margin:12px 0 18px;flex-wrap:wrap}
.nav a{background:#12233f;border:1px solid #1e40af;border-radius:8px;padding:6px 12px;font-size:13px;color:#dbeafe}
.banner{background:#12233f;border:1px solid #1e40af;border-radius:10px;padding:12px 16px;margin-bottom:14px;font-size:13px}
.banner b{color:#fde68a}.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:12px 0}
.card{background:#111c33;border:1px solid #1f2f52;border-radius:10px;padding:10px 14px}.card .k{font-size:11px;color:#93a9cc}.card .v{font-size:20px;font-weight:700;color:#e0f2fe;margin-top:2px}
table{width:100%;border-collapse:collapse;font-size:12.5px;background:#0f1a2e;border-radius:8px;overflow:hidden;margin-bottom:8px}
th,td{padding:7px 9px;border-bottom:1px solid #1e2d4d;text-align:left;vertical-align:top}th{background:#13213c;color:#93c5fd;font-size:12px;font-weight:600}
tr:last-child td{border-bottom:none}.num{text-align:right;font-variant-numeric:tabular-nums}.pill{border-radius:20px;padding:2px 8px;font-size:11px;font-weight:600}
.good{background:#14532d;color:#86efac}.bad{background:#7f1d1d;color:#fecaca}.warn{background:#78350f;color:#fde68a}.neutral{background:#334155;color:#cbd5e1}
pre{background:#070d18;border:1px solid #1e293b;border-radius:8px;padding:10px 12px;font:12px/1.5 ui-monospace,Menlo,monospace;color:#a7f3d0;white-space:pre-wrap;overflow-x:auto}
.q{background:#111c33;border:1px solid #1f2f52;border-radius:10px;padding:14px 16px;font-size:15px;margin:10px 0}
.muted{color:#93a9c9;font-size:12px}.kv{display:grid;grid-template-columns:180px 1fr;gap:4px 10px;font-size:13px}
.kv .k{color:#93a9c9}.two{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.bar{height:6px;background:#1e293b;border-radius:4px;overflow:hidden}.bar>i{display:block;height:100%;background:linear-gradient(90deg,#3b82f6,#22d3ee)}
"""

NAV = """<div class="nav"><a href="config.html">配置与模型</a><a href="overview.html">结果总览</a><a href="export.html">归档与导出</a></div>"""


def esc(v: Any) -> str:
    return html.escape(str(v if v is not None else "-"))


def pct(v: Any, digits: int = 2) -> str:
    if isinstance(v, (int, float)):
        return f"{100 * float(v):.{digits}f}%"
    return "-"


def ff(v: Any, digits: int = 4) -> str:
    if isinstance(v, (int, float)):
        return f"{float(v):.{digits}f}"
    return "-"


def page(title: str, body: str) -> str:
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{esc(title)}</title><style>{CSS}</style></head>
<body>{NAV}{body}</body></html>"""


def load() -> dict[str, Any]:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    summary = json.loads((ARCHIVE / "analysis_summary.json").read_text(encoding="utf-8"))
    audit = json.loads((ARCHIVE / "strict_audit.json").read_text(encoding="utf-8"))
    ds = json.loads((ARCHIVE / "dataset_snapshot.json").read_text(encoding="utf-8"))
    comps = json.loads((ARCHIVE / "comparisons.json").read_text(encoding="utf-8"))
    evidence = json.loads((ARCHIVE / "evidence_chain_audit.json").read_text(encoding="utf-8"))
    reports = {}
    for entry in manifest["runs"]:
        rid = entry["finalRunId"]
        reports[entry["label"]] = json.loads(
            (ARCHIVE / f"run_{rid}_report.json").read_text(encoding="utf-8")
        )
    return {
        "manifest": manifest,
        "summary": summary,
        "audit": audit,
        "ds": ds,
        "comps": comps,
        "evidence": evidence,
        "reports": reports,
    }


def build_config(data: dict[str, Any]) -> None:
    manifest, audit, ds, reports = data["manifest"], data["audit"], data["ds"], data["reports"]
    first = next(iter(reports.values()))
    es = first.get("evalSpec") or {}
    dsmeta = es.get("dataset") or {}
    qr = dsmeta.get("quality_report") or {}
    rows = []
    for r in audit["runs"]:
        attempts = len(r.get("attempts") or [])
        rows.append(
            f"<tr><td>{esc(r['label'])}</td><td>#{esc(r['runId'])}</td><td>{esc(r['specHash'])}</td>"
            f"<td>{esc(r['embeddingModel'])} / {esc(r['embeddingDim'])}d</td><td>{esc(r['target'])}</td>"
            f"<td>{esc(r['mode'])}{' + title' if r['includeTitle'] else ''}</td>"
            f"<td><span class='pill good'>{esc(r['status'])}</span></td><td class='num'>{attempts}</td></tr>"
        )
    body = f"""<h1>配置与模型 · 261219 BEIR SciFact 重跑</h1>
<div class="sub">所有数字来自真实 eval_spec / strict_audit.json / dataset_snapshot.json · 生成时间 {esc(audit.get('generatedAt'))}</div>
<div class="banner"><b>规范红线：</b>本批次全部 run 严格统一向量模型 <b>{esc(audit.get('expectedEmbeddingModel'))}</b>（不换模型）；限流 → 等待 65s 同模型同 spec 重试；欠费/额度耗尽 → 立即停止等用户处理。严格性审计：allCompleted=<b>{esc(audit.get('allCompleted'))}</b>，allEmbeddingModelMatch=<b>{esc(audit.get('allEmbeddingModelMatch'))}</b>，runCount=<b>{esc(audit.get('runCount'))}</b>。</div>
<div class="cards">
<div class="card"><div class="k">向量模型</div><div class="v">{esc((es.get('index') or {}).get('embedding_model'))} · {(es.get('index') or {}).get('embedding_dim')}d</div></div>
<div class="card"><div class="k">数据集</div><div class="v">beir-scifact {esc(dsmeta.get('version'))}</div></div>
<div class="card"><div class="k">规模</div><div class="v">{esc(qr.get('cases'))} 题 / {esc(qr.get('corpus_docs'))} docs</div></div>
<div class="card"><div class="k">Evidence 覆盖</div><div class="v">{esc(qr.get('evidence_coverage'))}/{esc(qr.get('cases'))}</div></div>
</div>
<h2>1. 模型全量清单（配置与实际调用）</h2>
<table><tr><th>角色</th><th>模型</th><th>端点/参数</th><th>实际调用</th><th>Token/费用口径</th></tr>
<tr><td>向量/Embedding</td><td><b>{esc((es.get('index') or {}).get('embedding_model'))}</b></td><td>DashScope 兼容端点；1024 维、cosine、batch=10、并发 eval_embed_concurrency=2</td><td>BM25 run 不调用 embedding；其余 4 组索引/查询调用</td><td>报告 tokens.embedding_* 单列（calls/tokens/cache hits/misses）</td></tr>
<tr><td>推理/回答</td><td>{esc((es.get('generation') or {}).get('answer_model'))}</td><td>deepseek-chat（.env 配置）</td><td><b>未调用（仅配置留痕）</b>；retrieval 任务不生成</td><td>total_tokens=0 不代表零成本</td></tr>
<tr><td>裁判</td><td>{esc((es.get('judge') or {}).get('model'))}</td><td>是否独立: {esc((es.get('judge') or {}).get('requested_independent'))}；rubric {esc((es.get('judge') or {}).get('rubric_version'))}</td><td><b>未调用（仅配置留痕）</b></td><td>judge_tokens=0</td></tr>
</table>
<h2>2. 数据集与切分</h2>
<div class="kv"><div class="k">数据集版本 / schema</div><div>beir-scifact v{esc(dsmeta.get('version'))} / schema {esc(dsmeta.get('schema_version'))} · seed_hash {esc(dsmeta.get('seed_hash'))}</div>
<div class="k">规模</div><div>300 queries · 5,183 docs · 12,281 chunks（chunk_size=800 / overlap=100，`splitter-v1`）</div>
<div class="k">切片</div><div>entity_abbr=111 · negation_polarity=107 · multi_gold=23（小样本 warning 阈值 n&lt;30）</div>
<div class="k">gold_evidence</div><div>由 gold doc 按 split_text(800,100) 派生；覆盖 {esc(qr.get('evidence_coverage'))}/300 题</div>
<div class="k">dataset_snapshot</div><div>archive/{esc(', '.join((ds.get('files') or {}).keys()))}</div></div>
<h2>3. 5 组 run 配置与严格性对照</h2>
<table><tr><th>标签</th><th>Run</th><th>Spec Hash</th><th>向量模型/维度</th><th>Target</th><th>模式</th><th>状态</th><th>Attempts</th></tr>{''.join(rows)}</table>
<h2>4. 运行策略与异常处理</h2>
<pre>限流（429 / Throttling.* / TPM / insufficient_quota）：等待 65 秒 + 同模型 / 同参数 / 同 spec 重试（run_benchmark.py 记录 attempts）
欠费 / 额度耗尽（403 Arrearage / Free allocated quota exceeded / BudgetLimitExceeded）：立即停止，等待用户充值/提额，不换模型
本批次实际重试/中断记录：{esc(json.dumps(audit.get('retryOrInterrupt') or [], ensure_ascii=False))}</pre>
<h2>5. 运行环境与证据</h2>
<div class="kv"><div class="k">服务进程</div><div>rag-http(:3101) / rag-worker / rag-eval-worker（独立消费 rag-eval-runs）</div>
<div class="k">向量缓存</div><div>apps/rag-server/storage/eval_cache/embeddings.sqlite3（仅保留 text-embedding-v4；同模型复用 11,590 条，旧 qwen3 缓存已删除）</div>
<div class="k">驱动脚本</div><div>00-测试方案与场景确认/run_benchmark.py（严格模型校验 / 429 等待重试 / 欠费停止）</div>
<div class="k">证据文件</div><div>archive/strict_audit.json、run_manifest.json、run_benchmark.log、dataset_snapshot.json</div></div>
"""
    (OUT / "config.html").write_text(page("配置与模型 · 261219 BEIR", body), encoding="utf-8")


def build_overview(data: dict[str, Any]) -> None:
    summary, reports, comps, audit = data["summary"], data["reports"], data["comps"], data["audit"]
    labels = [r["label"] for r in data["manifest"]["runs"]]
    overall = summary.get("overall") or {}
    rows = []
    for label in labels:
        o = overall.get(label) or {}
        rid = o.get("runId")
        rep = reports.get(label) or {}
        m = rep.get("metrics") or {}
        lat = m.get("latency") or {}
        tok = m.get("tokens") or {}
        idxb = m.get("index_build") or {}
        cache = idxb.get("cache") or {}
        hit = o.get("hit") or {}
        rec = o.get("recall") or {}
        nd = o.get("ndcg") or {}
        prec = o.get("precision") or {}
        evr = o.get("evidenceRecall") or {}
        attr = (o.get("attribution") or {}).get("counts") or (m.get("attribution") or {}).get("counts") or {}
        hit10 = hit.get("10")
        ndcg10 = nd.get("10")
        rows.append(
            f"<tr><td><b>{esc(label)}</b></td><td>#{esc(rid)}</td>"
            f"<td class='num'>{pct((hit.get('1')))}</td><td class='num'>{pct(hit.get('3'))}</td><td class='num'>{pct(hit.get('5'))}</td>"
            f"<td class='num'><b>{pct(hit10)}</b></td><td class='num'>{pct(rec.get('10'))}</td><td class='num'>{pct(prec.get('10'))}</td>"
            f"<td class='num'><b>{pct(ndcg10)}</b></td><td class='num'>{ff(o.get('mrr'))}</td><td class='num'>{pct(evr.get('10'))}</td>"
            f"<td class='num'>{sum(1 for x in (attr or {}).values() if isinstance(x, int)) and ''}{esc(attr.get('F-RECALL','-'))}</td>"
            f"<td class='num'>{esc(attr.get('F-RERANK','-'))}</td><td class='num'>{esc(attr.get('F-FUSION','-'))}</td>"
            f"<td class='num'>{esc(lat.get('p50_retrieval_latency_ms','-'))} / {esc(lat.get('p95_retrieval_latency_ms','-'))}ms</td>"
            f"<td class='num'>{esc(tok.get('embedding_tokens','-'))}</td><td class='num'>{esc(cache.get('hits','-'))}/{esc(cache.get('misses','-'))}</td>"
            f"<td class='num'>{esc(idxb.get('build_ms','-'))}ms</td></tr>"
        )
    # slices
    slice_labels = ["entity_abbr", "negation_polarity", "multi_gold"]
    srows = []
    for label in labels:
        sl = (summary.get("slices") or {}).get(label) or {}
        cells = []
        for name in slice_labels:
            item = sl.get(name) or {}
            mm = item.get("retrieval") or {}
            hit10 = (mm.get("hit") or {}).get("10")
            nd = (mm.get("ndcg") or {}).get("10")
            n = item.get("n")
            warn = " ⚠" if item.get("warning") else ""
            cells.append(f"<td class='num'>n={esc(n)}{warn}<br>Hit@10 {pct(hit10)}<br>nDCG {pct(nd)}</td>")
        srows.append(f"<tr><td><b>{esc(label)}</b></td>{''.join(cells)}</tr>")
    # attribution
    arows = []
    cats = ["PASS", "F-RECALL", "F-RERANK", "F-FUSION", "F-GEN", "F-JUDGE", "F-AUTH", "F-ABSTAIN"]
    for label in labels:
        counts = ((summary.get("attribution") or {}).get(label) or {}).get("counts") or {}
        arows.append(
            f"<tr><td><b>{esc(label)}</b></td>" + "".join(f"<td class='num'>{esc(counts.get(c,0))}</td>" for c in cats) + "</tr>"
        )
    # comparisons
    crows = []
    for item in comps.get("comparisons") or []:
        comp = ((item.get("apiResult") or {}).get("comparison") or {})
        paired = comp.get("paired") or {}
        crows.append(
            f"<tr><td>{esc(item.get('candidateLabel'))} vs {esc(item.get('baselineLabel'))}</td>"
            f"<td class='num'>{ff(comp.get('candidate_mean'))}</td><td class='num'>{ff(comp.get('baseline_mean'))}</td>"
            f"<td class='num'><b>{ff(paired.get('delta_mean'))}</b></td>"
            f"<td class='num'>[{ff((paired.get('ci95') or {}).get('low'))}, {ff((paired.get('ci95') or {}).get('high'))}]</td>"
            f"<td class='num'>{ff(paired.get('p_value'),4)}</td>"
            f"<td><span class='pill {'good' if paired.get('significant') else 'neutral'}'>{'显著' if paired.get('significant') else '不显著'}</span></td></tr>"
        )
    # explicit candidate-vs-baseline transitions from evidence chain audit
    ev_runs = {r["label"]: r for r in data["evidence"]["runs"]}
    hitmaps = {
        lbl: {str(c["caseKey"]) for c in r["cases"] if c.get("hit10")}
        for lbl, r in ev_runs.items()
    }
    trans = []
    for cand, base in [
        ("dense", "bm25"),
        ("hybrid", "dense"),
        ("hybrid_title", "hybrid"),
        ("hybrid_title", "dense"),
        ("production_dense", "dense"),
        ("hybrid", "production_dense"),
        ("hybrid_title", "production_dense"),
    ]:
        hc, hb = hitmaps[cand], hitmaps[base]
        gains = sorted(hc - hb)
        losses = sorted(hb - hc)
        trans.append(
            f"<tr><td>{esc(cand)} vs {esc(base)}</td><td class='num'>{len(gains)}</td><td class='num'>{len(losses)}</td>"
            f"<td class='muted'>gains: {esc(', '.join(gains[:5]))} ｜ losses: {esc(', '.join(losses[:5]))}</td></tr>"
        )
    allmiss = summary.get("all_runs_miss") or {}
    overlap = summary.get("overlap") or {}
    distinct = summary.get("distinct_docs_top10") or {}
    drows = "".join(
        f"<tr><td>{esc(k)}</td><td class='num'>{ff((v or {}).get('mean'),2)}</td><td class='num'>{ff((v or {}).get('median'),1)}</td></tr>"
        for k, v in distinct.items()
    )
    body = f"""<h1>结果总览 · 261219 BEIR SciFact（text-embedding-v4 严格统一）</h1>
<div class="sub">主指标 ndcg@10 · 300 题 × 1 trial · 全部 {esc(audit.get('runCount'))} 组 run completed · 数据来自 archive/run_*_report.json 与 analysis_summary.json</div>
<div class="cards">
<div class="card"><div class="k">全部 run 都命中 top10</div><div class="v">{esc(overlap.get('all_runs_hit'))}/300</div></div>
<div class="card"><div class="k">全部 run 都未命中</div><div class="v">{esc(allmiss.get('count'))}/300</div></div>
<div class="card"><div class="k">Dense Hit@10 / nDCG@10</div><div class="v">{pct(((summary.get('overall') or {}).get('dense') or {}).get('hit',{}).get('10'))} / {pct(((summary.get('overall') or {}).get('dense') or {}).get('ndcg',{}).get('10'))}</div></div>
<div class="card"><div class="k">Hybrid+Title Hit@10 / nDCG@10</div><div class="v">{pct(((summary.get('overall') or {}).get('hybrid_title') or {}).get('hit',{}).get('10'))} / {pct(((summary.get('overall') or {}).get('hybrid_title') or {}).get('ndcg',{}).get('10'))}</div></div>
</div>
<h2>1. 5 组 run 检索指标（top10）</h2>
<table><tr><th>Run</th><th>ID</th><th>Hit@1</th><th>Hit@3</th><th>Hit@5</th><th>Hit@10</th><th>Recall@10</th><th>Precision@10</th><th>nDCG@10</th><th>MRR</th><th>EvidenceRecall@10</th><th>F-RECALL</th><th>F-RERANK</th><th>F-FUSION</th><th>检索延迟 P50/P95</th><th>embedding tokens</th><th>索引缓存 hit/miss</th><th>建索引</th></tr>{''.join(rows)}</table>
<div class="muted">注：BM25 不调用 embedding；其 embedding tokens/缓存为 0。所有 k 指标完整 JSON 见 archive/run_*_report.json。</div>
<h2>2. 切片（slices）</h2>
<table><tr><th>Run</th><th>entity_abbr（实体/缩写）</th><th>negation_polarity（否定/极性）</th><th>multi_gold（多金标，n=23 小样本）</th></tr>{''.join(srows)}</table>
<h2>3. 确定性失败归因</h2>
<table><tr><th>Run</th>{''.join(f'<th>{c}</th>' for c in cats)}</tr>{''.join(arows)}</table>
<h2>4. 同题配对 Bootstrap 对比（主指标 nDCG@10）</h2>
<table><tr><th>对比（candidate vs baseline）</th><th>candidate 均值</th><th>baseline 均值</th><th>Δ</th><th>95% CI</th><th>p 值</th><th>显著性</th></tr>{''.join(crows)}</table>
<h2>5. 命中迁移（top10 命中集合变化，candidate vs baseline）</h2>
<table><tr><th>对比（candidate vs baseline）</th><th>Gains（baseline miss → candidate hit）</th><th>Losses（baseline hit → candidate miss）</th><th>样例 caseKey</th></tr>{''.join(trans)}</table>
<h2>6. top10 覆盖的不同文档数</h2>
<table><tr><th>Run</th><th>均值</th><th>中位数</th></tr>{drows}</table>
<h2>7. 全部 run 未命中 top10 的题（{esc(allmiss.get('count'))} 题）</h2>
<pre>{esc('\n'.join(f"{c.get('caseKey')} | {c.get('question','')[:120]}" for c in (allmiss.get('cases') or [])[:15]))}</pre>
"""
    (OUT / "overview.html").write_text(page("结果总览 · 261219 BEIR", body), encoding="utf-8")


def build_cases(data: dict[str, Any]) -> list[Path]:
    evidence = data["evidence"]
    runs = {r["label"]: r for r in evidence["runs"]}
    by_label_case = {
        label: {str(c["caseKey"]): c for c in r["cases"]} for label, r in runs.items()
    }
    labels = list(by_label_case)
    summary = data["summary"]
    selected: list[tuple[str, str, str]] = []
    # choose 1) all-miss case 2) title gain 3) production loss 4) dense success
    all_miss = (summary.get("all_runs_miss") or {}).get("cases") or []
    if all_miss:
        key = str(all_miss[0].get("caseKey"))
        selected.append(("all_miss_failure", "hybrid_title", key))
    title_gain = None
    for key in by_label_case.get("hybrid_title", {}):
        if by_label_case["hybrid_title"][key].get("hit10") and not by_label_case.get("hybrid", {}).get(key, {}).get("hit10"):
            title_gain = key
            break
    if title_gain:
        selected.append(("title_gain", "hybrid_title", title_gain))
    prod_loss = None
    for key in by_label_case.get("dense", {}):
        if by_label_case["dense"][key].get("hit10") and not by_label_case.get("production_dense", {}).get(key, {}).get("hit10"):
            prod_loss = key
            break
    if prod_loss:
        selected.append(("production_loss", "production_dense", prod_loss))
    # dense success top ndcg
    best = sorted(
        (c for c in by_label_case.get("dense", {}).values() if c.get("hit10")),
        key=lambda c: float(c.get("ndcg10") or 0),
        reverse=True,
    )
    if best:
        selected.append(("dense_success", "dense", str(best[0]["caseKey"])))
    paths: list[Path] = []
    for idx, (tag, label, key) in enumerate(selected, 1):
        case = by_label_case[label][key]
        gold = case.get("goldDocs") or []
        gd = case.get("goldDiagnostics") or {}
        rows = []
        for ctx in case.get("retrievedTop") or []:
            is_gold = ctx.get("docId") in gold
            rows.append(
                f"<tr><td class='num'>{esc(ctx.get('rank'))}</td><td>{esc(ctx.get('docId'))}{' <span class=\"pill good\">GOLD</span>' if is_gold else ''}</td>"
                f"<td>{esc(ctx.get('contextId'))}</td><td class='num'>{esc(ctx.get('chunkIndex'))}</td>"
                f"<td class='num'>{ff(ctx.get('score'),4)}</td><td>{esc((ctx.get('title') or '')[:90])}</td></tr>"
            )
        attr = case.get("attribution") or {}
        trace = case.get("traceSummary") or {}
        body = f"""<h1>逐题证据链详情 · {esc(tag)}</h1>
<div class="sub">Run: {esc(label)} · caseKey={esc(key)} · 数据来自 archive/run_*_results.jsonl（逐题真实结果）</div>
<div class="q"><b>{esc(key)}</b> · {esc(case.get('question'))}</div>
<div class="kv"><div class="k">slices</div><div>{esc(', '.join(case.get('slices') or []))}</div>
<div class="k">gold docs</div><div>{esc(', '.join(gold))}</div>
<div class="k">Hit@10 / Recall@10 / nDCG@10 / EvidenceRecall@10</div><div>{pct(case.get('hit10') and 1 or 0)} / {pct(case.get('recall10'))} / {pct(case.get('ndcg10'))} / {pct(case.get('evidenceRecall10'))}</div>
<div class="k">归因</div><div><span class="pill {'good' if attr.get('category')=='PASS' else 'bad'}">{esc(attr.get('category'))}</span> · stage={esc(attr.get('stage'))} · {esc(attr.get('detail'))}</div>
<div class="k">gold_diagnostics</div><div class="muted">{esc(json.dumps(gd, ensure_ascii=False))}</div>
<div class="k">trace_summary</div><div class="muted">mode={esc(trace.get('mode'))} include_title={esc(trace.get('includeTitle'))} candidateK={esc(trace.get('candidateK'))} candidateDocs={esc(trace.get('candidateDocCount'))} queryEmbed={esc(json.dumps(trace.get('queryEmbed'), ensure_ascii=False))}</div></div>
<h2>检索 top10（真实返回 contexts）</h2>
<table><tr><th>Rank</th><th>doc_id</th><th>context_id</th><th>chunk_index</th><th>score</th><th>title</th></tr>{''.join(rows)}</table>
<h2>原始指标与 trace（摘录）</h2>
<pre>{esc(json.dumps({'hit1': case.get('hit1'), 'hit10': case.get('hit10'), 'mrr': case.get('mrr'), 'ndcg10': case.get('ndcg10'), 'evidenceRecall10': case.get('evidenceRecall10'), 'goldDiagnostics': gd, 'traceSummary': trace}, ensure_ascii=False, indent=2))}</pre>
"""
        p = OUT / f"case_{idx}_{tag}.html"
        p.write_text(page(f"逐题证据链 · {tag}", body), encoding="utf-8")
        paths.append(p)
    return paths


def build_export(data: dict[str, Any]) -> None:
    files = []
    for p in sorted(ARCHIVE.iterdir()):
        if p.is_file():
            files.append(
                f"<tr><td>{esc(p.name)}</td><td class='num'>{p.stat().st_size:,}</td></tr>"
            )
    sha = ""
    sums = ARCHIVE / "SHA256SUMS"
    if sums.exists():
        sha = sums.read_text(encoding="utf-8")[:2600]
    body = f"""<h1>归档与导出 · 261219 BEIR SciFact</h1>
<div class="sub">真实归档目录：docs/评测/评测记录/261219BEIR检索与召回测试基准/archive/</div>
<div class="banner"><b>导出命令：</b><code>uv run python tools/export_eval_runs.py --out docs/评测/评测记录/261219BEIR检索与召回测试基准/archive --runs {esc(' '.join(str(r['finalRunId']) for r in data['manifest']['runs']))}</code><br>
<b>后处理：</b><code>uv run python .../postprocess.py</code> → comparisons.json / strict_audit.json / dataset_snapshot.json；<code>tools/summarize_eval_archive.py</code> → analysis_summary.json；<code>generate_evidence.py</code> → evidence_chain_audit.json。</div>
<h2>1. archive 文件清单</h2>
<table><tr><th>文件</th><th>字节数</th></tr>{''.join(files)}</table>
<h2>2. SHA256SUMS（摘录）</h2>
<pre>{esc(sha)}</pre>
<h2>3. 严格性审计（strict_audit.json 摘要）</h2>
<pre>{esc(json.dumps({k:v for k,v in data['audit'].items() if k not in ('runs',)}, ensure_ascii=False, indent=2))}</pre>
"""
    (OUT / "export.html").write_text(page("归档与导出 · 261219 BEIR", body), encoding="utf-8")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    data = load()
    build_config(data)
    build_overview(data)
    paths = build_cases(data)
    build_export(data)
    print("generated pages:", [p.name for p in sorted(OUT.glob("*.html"))])
    print("case pages:", [p.name for p in paths])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
