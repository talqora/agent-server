#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""根据真实归档生成 261220 本地模型 BEIR 对比评测的静态报告页（用于截图/录屏）。

所有数字来自 ../archive/ 下本地 run 与 261219 API 对照归档；页面不手填指标。
输出：/tmp/rag261220opt/pages
"""
from __future__ import annotations

import html
import json
import shutil
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
SOLVE = RECORD / "00-测试方案与场景确认"
OUT = Path("/tmp/rag261220opt/pages")

CSS = """
*{box-sizing:border-box}body{margin:0;background:#0b1220;color:#dbeafe;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;padding:22px 30px;line-height:1.55}
h1{font-size:24px;margin:0 0 6px;color:#f8fafc}h2{font-size:17px;margin:22px 0 10px;color:#93c5fd;border-left:4px solid #3b82f6;padding-left:10px}
h3{font-size:14px;margin:16px 0 6px;color:#bfdbfe}.sub{color:#93a9c9;font-size:13px;margin-bottom:14px}a{color:#60a5fa;text-decoration:none}
.nav{display:flex;gap:10px;margin:12px 0 16px;flex-wrap:wrap}.nav a{background:#12233f;border:1px solid #1e40af;border-radius:8px;padding:6px 12px;font-size:13px;color:#dbeafe}
.banner{background:#12233f;border:1px solid #1e40af;border-radius:10px;padding:12px 16px;font-size:13px;margin-bottom:14px}
.banner.warn{background:#2a1a10;border-color:#b45309;color:#fde68a}.banner.ok{background:#10281c;border-color:#15803d;color:#bbf7d0}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin:12px 0}.card{background:#111d33;border:1px solid #1e3a5f;border-radius:10px;padding:10px 14px;min-width:165px}
.card .k{font-size:12px;color:#94a3b8}.card .v{font-size:18px;font-weight:600;color:#f8fafc;margin-top:2px}
table{width:100%;border-collapse:collapse;margin:8px 0 16px;font-size:12.5px}th,td{border:1px solid #1e3a5f;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#10203a;color:#93c5fd}tr:nth-child(even) td{background:#0e1a2e}.num{text-align:right;font-variant-numeric:tabular-nums}
.good{color:#4ade80;font-weight:600}.bad{color:#fb7185}.muted{color:#94a3b8}.mono{font-family:ui-monospace,Menlo,monospace;font-size:12px;color:#cbd5e1;word-break:break-all}
.progress{height:12px;background:#12233f;border-radius:8px;overflow:hidden;margin:10px 0}.progress>div{height:100%;background:linear-gradient(90deg,#2563eb,#22d3ee);transition:width .25s}
button{background:#1d4ed8;color:#fff;border:0;border-radius:8px;padding:9px 16px;font-size:14px;cursor:pointer}button:disabled{opacity:.5;cursor:default}
pre{background:#0f172a;border:1px solid #1e3a5f;border-radius:8px;padding:10px;overflow:auto;font-size:12px;color:#cbd5e1}
"""


def esc(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def pct(v: Any, digits: int = 2) -> str:
    try:
        return f"{float(v) * 100:.{digits}f}%"
    except Exception:
        return "—"


def ms(v: Any) -> str:
    try:
        return f"{float(v):.1f}ms"
    except Exception:
        return "—"


def pp(v: Any) -> str:
    try:
        x = float(v) * 100
        cls = "good" if x > 0 else ("bad" if x < 0 else "")
        return f"<span class='{cls}'>{x:+.2f}pp</span>"
    except Exception:
        return "—"


def page(title: str, body: str, nav: str = "") -> str:
    if not nav:
        nav = (
            "<div class='nav'>"
            "<a href='index.html'>总览</a><a href='comparisons.html'>配对对比明细</a>"
            "<a href='gap.html'>差距汇总</a><a href='models.html'>模型与配置</a>"
            "<a href='cases.html'>逐题证据链</a><a href='archive.html'>归档文件</a>"
            "</div>"
        )
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{esc(title)}</title><style>{CSS}</style></head>
<body><h1>{esc(title)}</h1>{nav}{body}</body></html>"""


def load_json(name: str) -> Any:
    return json.loads((ARCHIVE / name).read_text(encoding="utf-8"))


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    summary = load_json("analysis_summary.json")
    comparisons = load_json("comparisons.json")["comparisons"]
    gap = load_json("gap_overview.json")
    audit = load_json("strict_audit.json")
    dataset_snapshot = load_json("dataset_snapshot.json")
    evidence = load_json("evidence_chain_audit.json")
    selected = json.loads((SOLVE / "selected_runs.json").read_text(encoding="utf-8"))
    local_runs: dict[str, dict[str, Any]] = summary["local_runs"]
    api_runs: dict[str, dict[str, Any]] = summary["api_reference_runs"]

    best_local = max(local_runs.values(), key=lambda r: float(r.get("ndcg10") or 0))
    best_local_rerank = max(
        [r for r in local_runs.values() if r.get("rerankEnabled")], key=lambda r: float(r.get("ndcg10") or 0)
    )
    best_api = max(api_runs.values(), key=lambda r: float(r.get("ndcg10") or 0))

    # index
    cards = f"""
    <div class="cards">
      <div class="card"><div class="k">本地 Runs</div><div class="v">{len(local_runs)}</div></div>
      <div class="card"><div class="k">API 对照 Runs</div><div class="v">{len(api_runs)}</div></div>
      <div class="card"><div class="k">配对对比</div><div class="v">{len(comparisons)}</div></div>
      <div class="card"><div class="k">本地最佳 nDCG@10</div><div class="v">{pct(best_local.get('ndcg10'))}</div></div>
      <div class="card"><div class="k">本地 Rerank 最佳</div><div class="v">{pct(best_local_rerank.get('ndcg10'))}</div></div>
      <div class="card"><div class="k">API 对照最佳</div><div class="v">{pct(best_api.get('ndcg10'))}</div></div>
    </div>"""
    banner = f"""
    <div class="banner warn"><b>评测范围：</b>仅 BEIR SciFact 300 题（5,183 docs / 12,281 v1 chunks，splitter-v1 与 261219 完全一致）；retrieval-only，不生成答案、不调用裁判、不调用外部模型 API。<br>
    <b>本批模型：</b>Embedding = Ollama <code>qwen3-embedding:0.6b</code>（1024d，Q8_0，tokens 本地计算）；Rerank = llama.cpp <code>Qwen3-Reranker-0.6B</code>（Q8_0，/v1/rerank）；<b>API 对照：</b>261219 归档的 <code>text-embedding-v4</code> + <code>qwen3-rerank/gte-rerank-v2</code>（同配置同题，未重跑 API）。<br>
    <b>口径边界：</b>仅更换模型服务；BM25 对照应验证平台/流程一致；本地模型为 Q8_0 量化；不混入 splitter-v2/中文集/生成评测。</div>"""
    # pair summary table
    pair_rows = []
    for c in comparisons:
        nd = c["metrics"].get("ndcg@10") or {}
        hp = c["metrics"].get("hit@10") or {}
        mr = c["metrics"].get("mrr") or {}
        ev = c["metrics"].get("evidence_recall@10") or {}
        paired = nd.get("paired") or {}
        cls = "good" if (nd.get("local_mean") or 0) > (nd.get("api_mean") or 0) else ("bad" if (nd.get("local_mean") or 0) < (nd.get("api_mean") or 0) else "")
        pair_rows.append(
            f"<tr><td>{esc(c['pairId'])}</td><td>{esc(c['localLabel'])} / #{c['localRunId']}</td>"
            f"<td>{esc(c['apiLabel'])} / #{c['apiRunId']}</td>"
            f"<td class='num'>{pct(nd.get('local_mean'))}</td><td class='num'>{pct(nd.get('api_mean'))}</td>"
            f"<td class='num'>{pp((nd.get('local_mean') or 0)-(nd.get('api_mean') or 0))}</td>"
            f"<td class='num'>{esc(paired.get('p_value'))}</td>"
            f"<td class='num'>{pct(hp.get('local_mean'))} / {pct(hp.get('api_mean'))}</td>"
            f"<td class='num'>{pct(mr.get('local_mean'))} / {pct(mr.get('api_mean'))}</td>"
            f"<td class='num'>{pct(ev.get('local_mean'))} / {pct(ev.get('api_mean'))}</td></tr>"
        )
    pair_table = (
        "<h2>本地模型 vs API 模型（20 组同配置配对对照）</h2>"
        "<table><tr><th>pairId</th><th>本地 run</th><th>API 对照 run</th><th class='num'>本地 nDCG@10</th><th class='num'>API nDCG@10</th>"
        "<th class='num'>Δ(local−api)</th><th class='num'>p</th><th class='num'>Hit@10 L/A</th><th class='num'>MRR L/A</th><th class='num'>EvRecall@10 L/A</th></tr>"
        + "".join(pair_rows) + "</table>"
        "<div class='sub'>Δ 为同题逐题配对差值（local − API）；p 为 paired bootstrap 1000 次的 p 值；详细 CI/分量见 <a href='comparisons.html'>配对对比明细</a>。</div>"
    )

    # local runs table
    def config_text(r: dict[str, Any]) -> str:
        bits = [str(r.get("target")), str(r.get("mode"))]
        if r.get("includeTitle"):
            bits.append("title")
        if r.get("maxChunksPerDoc"):
            bits.append(f"doc{r['maxChunksPerDoc']}")
        if r.get("rerankEnabled"):
            bits.append(f"local rerank top{r.get('rerankTopN')}")
        if r.get("indexVersion") == "v2":
            bits.append("idx_v2")
        return " · ".join(bits)

    lrows = []
    for label, r in sorted(local_runs.items(), key=lambda kv: float((kv[1]).get("ndcg10") or 0), reverse=True):
        lat = r.get("latency") or {}
        tok = r.get("tokens") or {}
        opt = r.get("optimization") or {}
        lrows.append(
            f"<tr><td><a href='run_{r['runId']}.html'>{esc(label)}</a></td><td>#{r['runId']}</td><td>{esc(config_text(r))}</td>"
            f"<td class='num'>{pct(r.get('ndcg10'))}</td><td class='num'>{pct(r.get('hit1'))}/{pct(r.get('hit10'))}</td>"
            f"<td class='num'>{pct(r.get('recall10'))}</td><td class='num'>{pct(r.get('mrr'))}</td><td class='num'>{pct(r.get('evidenceRecall10'))}</td>"
            f"<td class='num'>{r.get('zeroHitCases')}</td>"
            f"<td class='num'>{lat.get('p50_retrieval_latency_ms')}/{lat.get('p95_retrieval_latency_ms')}ms</td>"
            f"<td class='num'>{opt.get('rerank_fallback_cases', 0)}</td>"
            f"<td class='num'>{tok.get('embedding_cache_misses', 0)} / {tok.get('rerank_tokens', 0)}</td></tr>"
        )
    local_table = (
        "<h2>本地模型 Runs 总表（本地模型服务，配置与 261219 对应场景一致）</h2>"
        "<table><tr><th>label</th><th>run</th><th>配置</th><th class='num'>nDCG@10</th><th class='num'>Hit@1/@10</th><th class='num'>Recall@10</th>"
        "<th class='num'>MRR</th><th class='num'>EvRecall@10</th><th class='num'>零命中</th><th class='num'>检索 P50/P95</th><th class='num'>rerank fallback</th>"
        "<th class='num'>embed miss / rerank tokens</th></tr>" + "".join(lrows) + "</table>"
    )
    # API refs
    arows = []
    for label, r in sorted(api_runs.items(), key=lambda kv: int(kv[0])):
        lat = r.get("latency") or {}
        tok = r.get("tokens") or {}
        arows.append(
            f"<tr><td>{esc(r.get('label'))}</td><td>#{r.get('runId')}</td><td>{esc(config_text(r))}</td>"
            f"<td class='num'>{pct(r.get('ndcg10'))}</td><td class='num'>{pct(r.get('hit10'))}</td><td class='num'>{pct(r.get('recall10'))}</td>"
            f"<td class='num'>{pct(r.get('mrr'))}</td><td class='num'>{pct(r.get('evidenceRecall10'))}</td>"
            f"<td class='num'>{r.get('zeroHitCases')}</td><td class='num'>{lat.get('p50_retrieval_latency_ms')}/{lat.get('p95_retrieval_latency_ms')}ms</td>"
            f"<td class='num'>{tok.get('rerank_tokens', 0)}</td></tr>"
        )
    api_table = (
        "<h2>261219 API 对照 Runs 总表（归档引用，未重跑）</h2>"
        "<table><tr><th>label</th><th>run</th><th>配置</th><th class='num'>nDCG@10</th><th class='num'>Hit@10</th><th class='num'>Recall@10</th>"
        "<th class='num'>MRR</th><th class='num'>EvRecall@10</th><th class='num'>零命中</th><th class='num'>检索 P50/P95</th><th class='num'>rerank tokens</th></tr>"
        + "".join(arows) + "</table>"
    )
    (OUT / "index.html").write_text(page("261220 · BEIR 本地模型 vs API 模型评测总览", banner + cards + pair_table + local_table + api_table), encoding="utf-8")

    # models page
    models = summary.get("models") or {}
    model_rows = f"""
    <table><tr><th>角色</th><th>模型/运行时</th><th>说明</th></tr>
    <tr><td>本地 Embedding</td><td>{esc(json.dumps(models.get('local_embedding'), ensure_ascii=False))}</td><td>Ollama qwen3-embedding:0.6b，Q8_0，1024 维；输入口径与 261219 相同（正文 / title+正文）</td></tr>
    <tr><td>本地 Rerank</td><td>{esc(json.dumps(models.get('local_rerank'), ensure_ascii=False))}</td><td>llama.cpp llama-server /v1/rerank；Qwen3-Reranker-0.6B Q8_0；权重 SHA256 见下</td></tr>
    <tr><td>API Embedding 对照</td><td>{esc(models.get('api_embedding_reference'))}</td><td>261219 归档；本批未调用</td></tr>
    <tr><td>API Rerank 对照</td><td>{esc(json.dumps(models.get('api_rerank_reference'), ensure_ascii=False))}</td><td>261219 归档；本批未调用</td></tr>
    </table>"""
    local_rr = (selected.get("local_models") or {}).get("rerank") or {}
    model_meta = f"""
    <h2>本地服务与权重</h2>
    <div class="mono">Embedding：Ollama http://127.0.0.1:11434/v1/embeddings（qwen3-embedding:0.6b，Q8_0，1024 dim）<br>
    Rerank：llama-server http://127.0.0.1:18081/v1/rerank（Qwen3-Reranker-0.6B，Q8_0）<br>
    权重：/Users/jaytu/models/Qwen3-Reranker-0.6B.Q8_0.gguf  sha256={esc(local_rr.get('weights_sha256'))}<br>
    服务重启配置（脱敏）：rag-http/worker/eval-worker 使用 LLM_EMBED_MODEL=qwen3-embedding:0.6b、LLM_EMBED_BASE_URL=http://127.0.0.1:11434/v1、KNOWLEDGE_RERANK_PROVIDER=local、KNOWLEDGE_RERANK_MODEL=Qwen3-Reranker-0.6B、KNOWLEDGE_RERANK_BASE_URL=http://127.0.0.1:18081/v1/rerank；不调用外部 API。</div>
    <h2>严格性审计摘要</h2>
    <div class="mono">{esc(json.dumps({k: audit.get(k) for k in ('localRunCount','allCompleted','allEmbeddingModelMatch','allEmbeddingDimMatch','allChunkerParserMatch','allRerankProviderLocalModelMatch','allRerankNoFallback')}, ensure_ascii=False))}</div>
    <h2>eval 场景（selected_runs.json 派生）</h2>
    <table><tr><th>local label</th><th>maps to API run</th><th>adapter</th><th>options 摘要</th></tr>
    {''.join(f"<tr><td>{esc(c['label'])}</td><td>#{esc(c.get('maps_to_api_run'))} {esc(c.get('maps_to_api_label'))}</td><td>{esc(c['adapter'])}</td><td class='mono'>{esc(json.dumps(c['options'], ensure_ascii=False))}</td></tr>" for c in selected['local_runs'])}
    </table>
    <h2>数据集快照</h2><div class="mono">{esc(json.dumps(dataset_snapshot, ensure_ascii=False)[:2000])}</div>
    """
    (OUT / "models.html").write_text(page("261220 · 模型服务、配置与严格性", model_rows + model_meta), encoding="utf-8")

    # comparisons page
    comp_rows = []
    metric_order = ["ndcg@10", "hit@10", "hit@1", "recall@10", "mrr", "map", "evidence_recall@10", "full_recall@10", "ndcg@5", "hit@5", "hit@3", "recall@1", "precision@10"]
    for c in comparisons:
        cells = []
        for m in metric_order:
            mm = c["metrics"].get(m) or {}
            p = mm.get("paired") or {}
            lm = mm.get("local_mean")
            am = mm.get("api_mean")
            cells.append(
                f"<td class='num'>{pct(lm) if m not in ('mrr','map') else (f'{lm:.4f}' if isinstance(lm,(int,float)) else '—')}"
                f" / {pct(am) if m not in ('mrr','map') else (f'{am:.4f}' if isinstance(am,(int,float)) else '—')}"
                f"<br><span class='muted'>{esc(p.get('p_value'))}</span></td>"
            )
        comp_rows.append(
            f"<tr><td>{esc(c['pairId'])}</td><td>{esc(c['localLabel'])} / #{c['localRunId']}</td><td>{esc(c['apiLabel'])} / #{c['apiRunId']}</td>"
            + "".join(cells) + f"<td>hit10 +{c['hit10Transitions']['gains']}/-{c['hit10Transitions']['losses']}</td></tr>"
        )
    comp_head = "<tr><th>pair</th><th>local</th><th>api</th>" + "".join(f"<th class='num'>{esc(m)}<br>L / A (p)</th>" for m in metric_order) + "<th>hit10翻转</th></tr>"
    comp_table = "<table>" + comp_head + "".join(comp_rows) + "</table>"
    (OUT / "comparisons.html").write_text(
        page("261220 · 本地 vs API 配对对比明细", "<div class='banner'>每格为 本地 / API（p 值来自同题逐题 paired bootstrap 1000 次）；配置一致性/模型差异见 archive/comparisons.json。</div>" + comp_table),
        encoding="utf-8",
    )

    # gap page
    gap_parts = ["<div class='banner ok'>各组检索配置不同（BM25/dense/hybrid+title/doc1/doc_rrf/不同 k/top_n/doc cap/production），不做跨配置分组均值；下表逐对列出 20 组（Δ=本地−API，p 为同题 300 题 paired bootstrap 1000 次）。</div>"]
    gap_metrics = ("ndcg@10", "hit@10", "recall@10", "mrr", "evidence_recall@10")
    pair_rows = []
    for c in comparisons:
        mm = c.get("metrics") or {}
        cells = []
        for mn in gap_metrics:
            info = mm.get(mn) or {}
            par = info.get("paired") or {}
            cells.append(
                f"<td class='num'>{pct(info.get('api_mean'))} → {pct(info.get('local_mean'))}"
                f"<br><span class='muted'>{pp(par.get('delta_mean'))} p={esc(par.get('p_value'))}</span></td>"
            )
        pair_rows.append(
            f"<tr><td>{esc(c['pairId'])}</td><td>{esc(c['localLabel'])} / #{c['localRunId']}</td>"
            f"<td>{esc(c['apiLabel'])} / #{c['apiRunId']}</td>{''.join(cells)}</tr>"
        )
    gap_parts.append(
        "<h2>逐对质量对照（20 组，不取均值）</h2>"
        "<table><tr><th>pair</th><th>local</th><th>api</th>"
        + "".join(f"<th class='num'>{esc(mn)}<br>API → 本地 (Δ, p)</th>" for mn in gap_metrics)
        + "</tr>"
        + "".join(pair_rows)
        + "</table>"
    )
    # latency/tokens table for pairs
    lat_rows = []
    for c in comparisons:
        lt = c.get("latencyAndTokens") or {}
        l, a = lt.get("local") or {}, lt.get("api") or {}
        ll, al = l.get("latency") or {}, a.get("latency") or {}
        ltok, atok = l.get("tokens") or {}, a.get("tokens") or {}
        lat_rows.append(
            f"<tr><td>{esc(c['pairId'])}</td><td class='num'>{ll.get('p50_retrieval_latency_ms')}/{ll.get('p95_retrieval_latency_ms')}ms</td>"
            f"<td class='num'>{al.get('p50_retrieval_latency_ms')}/{al.get('p95_retrieval_latency_ms')}ms</td>"
            f"<td class='num'>{ll.get('p50_rerank_latency_ms')}/{ll.get('p95_rerank_latency_ms')}ms</td>"
            f"<td class='num'>{al.get('p50_rerank_latency_ms')}/{al.get('p95_rerank_latency_ms')}ms</td>"
            f"<td class='num'>{ltok.get('embedding_tokens')} / {ltok.get('rerank_tokens')}</td>"
            f"<td class='num'>{atok.get('embedding_tokens')} / {atok.get('rerank_tokens')}</td></tr>"
        )
    gap_parts.append(
        "<h2>延迟与 token 对照（P50/P95 检索；本地 embedding tokens / rerank tokens vs API）</h2>"
        "<table><tr><th>pair</th><th class='num'>本地检索 P50/P95</th><th class='num'>API 检索 P50/P95</th><th class='num'>本地 rerank P50/P95</th>"
        "<th class='num'>API rerank P50/P95</th><th class='num'>本地 embed/rerank tokens</th><th class='num'>API embed/rerank tokens</th></tr>"
        + "".join(lat_rows) + "</table>"
    )
    gap_parts.append(
        "<h2>配置一致性校验</h2><div class='mono'>"
        f"configComparable={esc(gap.get('configComparable'))}; pairsWithUnexpectedConfigDiff={esc(gap.get('pairsWithUnexpectedConfigDiff'))};<br>"
        f"bm25ControlDelta={esc(json.dumps(gap.get('bm25ControlDelta'), ensure_ascii=False))}</div>"
    )
    (OUT / "gap.html").write_text(page("261220 · 本地模型与 API 模型差距汇总", "".join(gap_parts)), encoding="utf-8")

    # local run pages
    for label, r in local_runs.items():
        eslike = {
            "target": r.get("target"), "mode": r.get("mode"), "candidateK": r.get("candidateK"), "topK": r.get("topK"),
            "fusion": r.get("fusion"), "denseWeight": r.get("denseWeight"), "bm25Weight": r.get("bm25Weight"),
            "maxChunksPerDoc": r.get("maxChunksPerDoc"), "queryRewriteMode": r.get("queryRewriteMode"),
            "chunkerVersion": r.get("chunkerVersion"), "parserVersion": r.get("parserVersion"),
            "includeTitle": r.get("includeTitle"), "includeSectionPath": r.get("includeSectionPath"),
            "indexVersion": r.get("indexVersion"), "embeddingModel": r.get("embeddingModel"),
            "embeddingDim": r.get("embeddingDim"), "rerankEnabled": r.get("rerankEnabled"),
            "rerankProvider": r.get("rerankProvider"), "rerankModel": r.get("rerankModel"),
            "rerankTopN": r.get("rerankTopN"), "specHash": r.get("specHash"), "status": r.get("status"),
        }
        lats = r.get("latency") or {}
        toks = r.get("tokens") or {}
        ib = r.get("indexBuild") or {}
        slices = r.get("slices") or {}
        def slice_row(k: str, v: dict[str, Any]) -> str:
            rv = (v or {}).get("retrieval") or {}
            return (
                f"<tr><td>{esc(k)}</td><td class='num'>{esc((v or {}).get('n') or (v or {}).get('total'))}</td>"
                f"<td class='num'>{pct((rv.get('ndcg') or {}).get('10'))}</td>"
                f"<td class='num'>{pct((rv.get('hit') or {}).get('10'))}</td>"
                f"<td class='num'>{pct(rv.get('mrr'))}</td>"
                f"<td class='num'>{pct(rv.get('evidence_recall', {}).get('10') if isinstance(rv.get('evidence_recall'), dict) else None)}</td></tr>"
            )
        sl_rows = "".join(slice_row(k, v) for k, v in slices.items())
        body = (
            f"<div class='cards'><div class='card'><div class='k'>nDCG@10</div><div class='v'>{pct(r.get('ndcg10'))}</div></div>"
            f"<div class='card'><div class='k'>Hit@1 / Hit@10</div><div class='v'>{pct(r.get('hit1'))} / {pct(r.get('hit10'))}</div></div>"
            f"<div class='card'><div class='k'>Recall@10 / MRR</div><div class='v'>{pct(r.get('recall10'))} / {pct(r.get('mrr'))}</div></div>"
            f"<div class='card'><div class='k'>EvRecall@10</div><div class='v'>{pct(r.get('evidenceRecall10'))}</div></div>"
            f"<div class='card'><div class='k'>零命中</div><div class='v'>{r.get('zeroHitCases')}</div></div></div>"
            f"<h2>配置与索引</h2><pre>{esc(json.dumps(eslike, ensure_ascii=False, indent=2))}</pre>"
            f"<h2>延迟 / Token / 缓存</h2><div class='mono'>latency={esc(json.dumps(lats, ensure_ascii=False))}<br>tokens={esc(json.dumps(toks, ensure_ascii=False))}<br>indexBuild={esc(json.dumps(ib, ensure_ascii=False))}<br>optimization={esc(json.dumps(r.get('optimization'), ensure_ascii=False))}</div>"
            f"<h2>切片</h2><table><tr><th>slice</th><th class='num'>n</th><th class='num'>nDCG@10</th><th class='num'>Hit@10</th><th class='num'>MRR</th><th class='num'>EvRecall@10</th></tr>{sl_rows}</table>"
            f"<div class='module'>完整 300 题逐题结果见 archive/run_{r['runId']}_results.jsonl；逐题证据链见 archive/evidence_chain_audit.json。</div>"
        )
        (OUT / f"run_{r['runId']}.html").write_text(page(f"本地 Run #{r['runId']} · {label}", body), encoding="utf-8")

    # cases pages
    local_ev: dict[str, dict[str, Any]] = evidence["groups"]["local"]
    api_ev: dict[str, dict[str, Any]] = evidence["groups"]["api_reference"]

    def api_ev_for(api_id: int) -> dict[str, Any] | None:
        for v in api_ev.values():
            if int(v.get("runId") or 0) == api_id:
                return v
        return None

    case_pairs = []
    for c in comparisons:
        if c["pairId"] in (
            "local_local_rerank_k20_tn40_doc1_vs_api_89",
            "local_local_rerank_k20_tn50_doc1_vs_api_46",
            "local_local_dense_vs_api_73",
            "local_local_production_hybrid_title_doc1_vs_api_78",
            "local_local_rerank_k20_tn40_doc0_vs_api_94",
        ):
            case_pairs.append(c)
    case_rows = []
    case_pages = []
    for c in case_pairs:
        le = local_ev.get(c["localLabel"])
        ae = api_ev_for(int(c["apiRunId"]))
        if not le or not ae:
            continue
        lby = {str(x.get("caseKey")): x for x in le.get("cases") or []}
        aby = {str(x.get("caseKey")): x for x in ae.get("cases") or []}
        keys = sorted(set(lby) & set(aby))
        # pick worst regression and biggest improvement by ndcg10
        def delta(k: str) -> float:
            ln = (lby[k]["metrics"].get("ndcg10") or 0) - (aby[k]["metrics"].get("ndcg10") or 0)
            return float(ln)
        ordered = sorted(keys, key=delta)
        chosen = []
        if ordered:
            chosen = [("最差退化", ordered[0]), ("最大提升", ordered[-1])]
        for tag, key in chosen:
            lc, ac = lby[key], aby[key]
            def top10_html(case: dict[str, Any]) -> str:
                rows = []
                for t in case.get("top10") or []:
                    rows.append(
                        f"<tr><td class='num'>{t.get('rank')}</td><td>{esc(t.get('doc_id'))}</td><td>{esc(t.get('title'))}</td>"
                        f"<td class='num'>{t.get('chunk_index')}</td><td class='num'>{t.get('score')}</td></tr>"
                    )
                return ("<table><tr><th>rank</th><th>doc_id</th><th>title</th><th>chunk_idx</th><th>score</th></tr>" + "".join(rows) + "</table>")
            detail = (
                f"<div class='banner warn'>{esc(tag)} · 本地 {esc(c['localLabel'])} #{c['localRunId']} vs API {esc(c['apiLabel'])} #{c['apiRunId']} · caseKey={esc(key)}</div>"
                f"<div class='banner'>问题：{esc(lc.get('question'))}<br>goldDocs={esc(lc.get('goldDocs'))}；切片={esc(lc.get('slices'))}</div>"
                f"<h2>指标与归因</h2><table><tr><th>侧</th><th class='num'>nDCG@10</th><th class='num'>Hit@10</th><th class='num'>Recall@10</th><th>rerank</th><th>归因</th></tr>"
                f"<tr><td>本地</td><td class='num'>{pct(lc['metrics'].get('ndcg10'))}</td><td class='num'>{pct(lc['metrics'].get('hit10'))}</td><td class='num'>{pct(lc['metrics'].get('recall10'))}</td>"
                f"<td class='mono'>{esc(json.dumps(lc.get('rerank'), ensure_ascii=False))}</td><td class='mono'>{esc(json.dumps(lc.get('attribution'), ensure_ascii=False)[:800])}</td></tr>"
                f"<tr><td>API</td><td class='num'>{pct(ac['metrics'].get('ndcg10'))}</td><td class='num'>{pct(ac['metrics'].get('hit10'))}</td><td class='num'>{pct(ac['metrics'].get('recall10'))}</td>"
                f"<td class='mono'>{esc(json.dumps(ac.get('rerank'), ensure_ascii=False))}</td><td class='mono'>{esc(json.dumps(ac.get('attribution'), ensure_ascii=False)[:800])}</td></tr></table>"
                f"<h2>本地 Top10</h2>{top10_html(lc)}<h2>API Top10</h2>{top10_html(ac)}"
            )
            fname = f"case_{c['localLabel']}_vs_api{c['apiRunId']}_{key}.html"
            (OUT / fname).write_text(page(f"逐题证据链 · {c['pairId']} · case {key}", detail), encoding="utf-8")
            case_pages.append(fname)
            case_rows.append(
                f"<tr><td>{esc(c['pairId'])}</td><td>{esc(tag)}</td><td>{esc(key)}</td><td class='num'>{pct(lc['metrics'].get('ndcg10'))}</td>"
                f"<td class='num'>{pct(ac['metrics'].get('ndcg10'))}</td><td class='num'>{pp(delta(key))}</td><td><a href='{fname}'>打开证据页</a></td></tr>"
            )
    cases_index = (
        "<div class='banner'>代表案例按「问题/切片/gold → 本地 vs API top10 → 指标 → rerank trace/归因」展示；全量逐题证据链见 archive/evidence_chain_audit.json。</div>"
        "<table><tr><th>pair</th><th>类别</th><th>caseKey</th><th class='num'>本地 nDCG@10</th><th class='num'>API nDCG@10</th><th class='num'>Δ</th><th>详情</th></tr>"
        + "".join(case_rows) + "</table>"
    )
    (OUT / "cases.html").write_text(page("261220 · 逐题证据链（代表案例）", cases_index), encoding="utf-8")

    # archive page
    arch_rows = []
    for p in sorted(ARCHIVE.rglob("*")):
        if p.is_file():
            rel = p.relative_to(ARCHIVE).as_posix()
            arch_rows.append(f"<tr><td>{esc(rel)}</td><td class='num'>{p.stat().st_size}</td></tr>")
    arch_body = "<div class='banner'>archive/ 文件列表（SHA256 见 archive/SHA256SUMS；运行日志在 archive/logs/）。</div><table><tr><th>file</th><th class='num'>bytes</th></tr>" + "".join(arch_rows) + "</table>"
    (OUT / "archive.html").write_text(page("261220 · 归档文件", arch_body), encoding="utf-8")

    # monitor page for real demo run (local_hybrid_title_docagg; local model cache hits, no external API)
    monitor = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>261220 本地模型评测 · 实时监控</title><style>{CSS}</style></head>
<body><h1>261220 本地模型评测 · 实时监控</h1>
<div class="banner warn">真实调用本地评测 API 创建并轮询一个本地模型 BEIR run（配置同 <code>local_hybrid_title_docagg</code> / 261219 #75）；Embedding=<code>qwen3-embedding:0.6b</code>，无 rerank；执行后不计入官方 18 个本地 run 统计，仅用于过程验证与媒体记录。</div>
<button id="start">创建并轮询本地 run</button>
<div class="cards" style="margin-top:14px">
<div class="card"><div class="k">Run ID</div><div class="v" id="runId">-</div></div>
<div class="card"><div class="k">状态</div><div class="v" id="status">idle</div></div>
<div class="card"><div class="k">进度</div><div class="v" id="progress">-</div></div>
<div class="card"><div class="k">nDCG@10</div><div class="v" id="ndcg">-</div></div>
</div>
<div class="progress"><div id="bar" style="width:0%"></div></div>
<pre id="log">等待点击...</pre>
<script>
const payload = {{datasetId:3, adapter:'sandbox_baseline', trials:1, options:{{mode:'hybrid', include_title:true, max_chunks_per_doc:1, query_rewrite_mode:'off'}}}};
const logEl = document.getElementById('log');
function log(s){{ logEl.textContent += '\\n' + new Date().toLocaleTimeString() + ' ' + s; }}
document.getElementById('start').onclick = async () => {{
  const btn = document.getElementById('start'); btn.disabled = true;
  log('POST /api/create ' + JSON.stringify(payload));
  const r = await fetch('/api/create', {{method:'POST', headers:{{'Content-Type':'application/json'}}, body:JSON.stringify(payload)}});
  const created = await r.json();
  const run = (created.data && created.data.id) ? created.data : null;
  if (!run) {{ log('create failed: ' + JSON.stringify(created)); btn.disabled = false; return; }}
  const id = run.id;
  document.getElementById('runId').textContent = '#' + id;
  const es = run.evalSpec || {{}};
  log('created run #' + id + ' embed=' + ((es.index||{{}}).embedding_model) + ' chunker=' + ((es.index||{{}}).chunker_version) + ' target=' + ((es.target||{{}}).effective_adapter));
  let tries = 0;
  while (tries++ < 180) {{
    const rr = await fetch('/api/run/' + id); const j = await rr.json();
    const d = (j.data && j.data.run) ? j.data.run : null;
    if (!d) {{ log('poll no data'); await new Promise(z=>setTimeout(z,1000)); continue; }}
    const st = d.status || '';
    document.getElementById('status').textContent = st;
    const comp = d.completedCases != null ? d.completedCases : '-'; const tot = d.totalCases != null ? d.totalCases : '-';
    document.getElementById('progress').textContent = comp + '/' + tot;
    const p = (typeof comp === 'number' && typeof tot === 'number' && tot > 0) ? Math.round(comp/tot*100) : 0;
    document.getElementById('bar').style.width = p + '%';
    if (tries === 1 || tries % 3 === 0) log('poll #' + id + ' status=' + st + ' progress=' + comp + '/' + tot);
    if (st === 'completed') {{
      const m = d.metrics || {{}}; const v = m.primary_metric_value;
      document.getElementById('ndcg').textContent = (v != null) ? (v*100).toFixed(2) + '%' : '-';
      log('completed #' + id + ' nDCG@10=' + ((v!=null)?(v*100).toFixed(2)+'%':'-') + ' rerank_fallback=' + ((m.optimization||{{}}).rerank_fallback_cases ?? 0));
      break;
    }}
    if (st === 'failed') {{ log('FAILED: ' + (d.errorMsg||'')); break; }}
    await new Promise(z=>setTimeout(z,1000));
  }}
}};
</script></body></html>"""
    (OUT / "monitor.html").write_text(monitor, encoding="utf-8")

    meta = {
        "bestLocalLabel": best_local.get("label"),
        "bestLocalRunId": best_local.get("runId"),
        "bestLocalNdcg10": best_local.get("ndcg10"),
        "bestLocalRerankLabel": best_local_rerank.get("label"),
        "bestLocalRerankRunId": best_local_rerank.get("runId"),
        "bestLocalRerankNdcg10": best_local_rerank.get("ndcg10"),
        "bestApiRunId": best_api.get("runId"),
        "bestApiNdcg10": best_api.get("ndcg10"),
        "casePages": case_pages,
        "pairCount": len(comparisons),
    }
    (OUT / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"pages written to {OUT}: local_runs={len(local_runs)} comparisons={len(comparisons)} cases={len(case_pages)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
