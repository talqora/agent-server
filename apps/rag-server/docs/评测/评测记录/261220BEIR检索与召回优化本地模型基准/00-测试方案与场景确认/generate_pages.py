#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""根据真实 archive 数据生成静态报告页（供截图/录屏），不手填指标。
输出：/tmp/rag261220bench/pages
"""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
SOLVE = RECORD / "00-测试方案与场景确认"
OUT = Path("/tmp/rag261220bench/pages")

CSS = """
*{box-sizing:border-box}body{margin:0;background:#0b1220;color:#dbeafe;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;padding:22px 30px;line-height:1.55}
h1{font-size:24px;margin:0 0 6px;color:#f8fafc}h2{font-size:17px;margin:22px 0 10px;color:#93c5fd;border-left:4px solid #3b82f6;padding-left:10px}
h3{font-size:14px;margin:16px 0 6px;color:#bfdbfe}.sub{color:#93a9c9;font-size:13px;margin-bottom:14px}a{color:#60a5fa;text-decoration:none}
.nav{display:flex;gap:10px;margin:12px 0 16px;flex-wrap:wrap}.nav a{background:#12233f;border:1px solid #1e40af;border-radius:8px;padding:6px 12px;font-size:13px;color:#dbeafe}
.banner{background:#12233f;border:1px solid #1e40af;border-radius:10px;padding:12px 16px;font-size:13px;margin-bottom:14px}
.banner.warn{background:#2a1a10;border-color:#b45309;color:#fde68a}.banner.ok{background:#10281c;border-color:#15803d;color:#bbf7d0}
.banner.bad{background:#2a1014;border-color:#be123c;color:#fecdd3}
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


def pp(v: Any) -> str:
    try:
        x = float(v) * 100
        cls = "good" if x > 0 else ("bad" if x < 0 else "")
        return f"<span class='{cls}'>{x:+.2f}pp</span>"
    except Exception:
        return "—"


def page(title: str, body: str) -> str:
    nav = (
        "<div class='nav'>"
        "<a href='index.html'>总览</a><a href='funnel.html'>漏斗与多样/打包</a>"
        "<a href='chunks.html'>切分质量</a><a href='rewrite.html'>Query改写与诊断</a>"
        "<a href='ingest.html'>真实摄取门禁</a><a href='models.html'>模型与严格性</a>"
        "<a href='cases.html'>逐题证据链</a><a href='archive.html'>归档文件</a>"
        "</div>"
    )
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{esc(title)}</title><style>{CSS}</style></head>
<body><h1>{esc(title)}</h1>{nav}{body}</body></html>"""


def load_optional(name: str) -> Any | None:
    p = ARCHIVE / name
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return None


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    summary = json.loads((ARCHIVE / "analysis_summary.json").read_text(encoding="utf-8"))
    comparisons = json.loads((ARCHIVE / "comparisons.json").read_text(encoding="utf-8"))["comparisons"]
    audit = json.loads((ARCHIVE / "strict_audit.json").read_text(encoding="utf-8"))
    chunk_q = json.loads((ARCHIVE / "chunk_quality.json").read_text(encoding="utf-8"))
    evidence = json.loads((ARCHIVE / "evidence_chain_audit.json").read_text(encoding="utf-8"))
    failure = json.loads((ARCHIVE / "failure_attribution.json").read_text(encoding="utf-8"))
    ingest = load_optional("ingest_parity.json")
    rewrite = load_optional("rewrite_diagnostic.json")
    latency = load_optional("model_latency_benchmark.json")
    rep_full = load_optional("representative_cases_full.json") or {}
    selected = json.loads((SOLVE / "selected_groups.json").read_text(encoding="utf-8"))
    runs: dict[str, dict[str, Any]] = summary["runs"]
    ordered = sorted(runs, key=lambda k: runs[k].get("runId") or 0)
    b0 = runs.get("B0") or {}
    best = max(runs.values(), key=lambda r: float(r.get("ndcg10") or 0))

    cards = f"""
    <div class="cards">
      <div class="card"><div class="k">正式 Runs</div><div class="v">{len(runs)}</div></div>
      <div class="card"><div class="k">B0 nDCG@10</div><div class="v">{pct(b0.get('ndcg10'))}</div></div>
      <div class="card"><div class="k">最佳组 ({esc(best.get('label'))})</div><div class="v">{pct(best.get('ndcg10'))}</div></div>
      <div class="card"><div class="k">B0 EvRecall@10(v2)</div><div class="v">{pct(b0.get('evidenceRecall10'))}</div></div>
      <div class="card"><div class="k">B0 零命中</div><div class="v">{b0.get('zeroHitCases')} / 300</div></div>
      <div class="card"><div class="k">rerank fallback</div><div class="v">{sum(int((r.get('optimization') or {}).get('rerank_fallback_cases') or 0) for r in runs.values())}</div></div>
      <div class="card"><div class="k">P0-INGEST</div><div class="v">{'PASS' if ingest and ingest.get('passed') else ('FAIL' if ingest else '—')}</div></div>
      <div class="card"><div class="k">gold v2 覆盖</div><div class="v">{pct((summary.get('goldEvidence') or {}).get('coverage'))}</div></div>
    </div>"""
    banner = f"""
    <div class="banner warn"><b>评测范围：</b>BEIR SciFact 300 题 / 5,183 docs；最新业务检索链路（production_knowledge + parser document-ir-v2 + splitter-v2 + title/section search_text + hybrid dense+BM25 + rule/llm 改写 + 本地 rerank + doc cap/packing）；retrieval-only，不生成答案、不调用裁判、外部 API 0 调用。<br>
    <b>模型：</b>Embedding=<code>qwen3-embedding:0.6b</code>（Ollama Q8_0 1024d）；Rerank=<code>Qwen3-Reranker-0.6B</code>（llama.cpp Q8_0）；Query 改写=<code>qwen3.5:4b</code>（仅 Q2/Q3 调用）；答案=<code>qwen3.5:9b</code>（未调用，仅配置留痕）。<br>
    <b>边界：</b>B0 全量 300 题索引由 ProductionKnowledgeTarget 直建；P0-INGEST 已在 40 篇/20 查询样本上用真实 upload→COS→Pulsar→rag-worker 摄取验证一致性；未做 5,183 篇全量真实上传；不外推中文/生成/生产 SLA。</div>"""
    run_rows = []
    for label in ordered:
        r = runs[label]
        m = r.get("metrics") or {}
        lat = r.get("latency") or {}
        tr = lat.get("total_retrieval_ms") or {}
        funnel = r.get("funnel") or {}
        div = r.get("diversity") or {}
        opt = r.get("optimization") or {}
        cfg = f"chunk {r.get('chunkTargetTokens')}/{r.get('chunkMaxTokens')}/{r.get('chunkOverlapTokens')} · k{r.get('candidateK')} · tn{r.get('rerankTopN')} · doc{r.get('maxChunksPerDoc')} · {r.get('queryRewriteMode')} · pack={'on' if r.get('packingEnabled') else 'off'} · mmr={'on' if r.get('mmrEnabled') else 'off'}"
        run_rows.append(
            f"<tr><td><a href='run_{r['runId']}.html'><b>{esc(label)}</b></a></td><td>#{r['runId']}</td><td class='mono'>{esc(cfg)}</td>"
            f"<td class='num'>{pct(r.get('ndcg10'))}</td><td class='num'>{pct(r.get('hit10'))}</td><td class='num'>{pct(r.get('recall10'))}</td>"
            f"<td class='num'>{pct(r.get('mrr'))}</td><td class='num'>{pct(r.get('evidenceRecall10'))}</td><td class='num'>{r.get('zeroHitCases')}</td>"
            f"<td class='num'>{funnel.get('candidate_gold_hit_rate')}</td><td class='num'>{div.get('distinct_docs_top10_avg')}</td>"
            f"<td class='num'>{tr.get('p50')}/{tr.get('p95')}ms</td><td class='num'>{opt.get('rerank_fallback_cases', 0)}</td></tr>"
        )
    run_table = (
        "<h2>正式 Runs 总表（全部 production_knowledge；与 B0 单变量对比）</h2>"
        "<table><tr><th>组</th><th>run</th><th>配置</th><th class='num'>nDCG@10</th><th class='num'>Hit@10</th><th class='num'>Recall@10</th>"
        "<th class='num'>MRR</th><th class='num'>EvRecall@10(v2)</th><th class='num'>零命中</th><th class='num'>候选gold命中</th>"
        "<th class='num'>top10不同文档</th><th class='num'>检索 P50/P95</th><th class='num'>rerank fb</th></tr>" + "".join(run_rows) + "</table>"
    )
    comp_rows = []
    for c in comparisons:
        nd = (c.get("metrics") or {}).get("ndcg@10") or {}
        p = nd.get("paired") or {}
        ci = p.get("ci95") or {}
        ev = (c.get("metrics") or {}).get("evidence_recall@10") or {}
        pe = ev.get("paired") or {}
        sig_cls = "good" if p.get("significant") and (p.get("delta_mean") or 0) > 0 else ("bad" if p.get("significant") and (p.get("delta_mean") or 0) < 0 else "muted")
        comp_rows.append(
            f"<tr><td>{esc(c['pairId'])}</td><td>{esc(c.get('type'))}</td>"
            f"<td class='num'>{pct(nd.get('candidate_mean'))}</td><td class='num'>{pct(nd.get('baseline_mean'))}</td>"
            f"<td class='num'>{pp(p.get('delta_mean'))}</td><td class='num'>[{pct(ci.get('low'))}, {pct(ci.get('high'))}]</td>"
            f"<td class='num'>{p.get('p_value')}</td><td class='num'><span class='{sig_cls}'>{p.get('significant')}</span></td>"
            f"<td class='num'>{c.get('ndcg10_fdr_q')}</td><td class='num'>{pct(ev.get('candidate_mean'))} / {pct(ev.get('baseline_mean'))}</td>"
            f"<td>{c.get('hit10Transitions', {}).get('gains', 0)}/{c.get('hit10Transitions', {}).get('losses', 0)}</td></tr>"
        )
    comp_table = (
        "<h2>相对 B0 同题配对对比（paired Bootstrap 1000 次；BH-FDR 校正 nDCG@10）</h2>"
        "<table><tr><th>pair</th><th>类型</th><th class='num'>候选 nDCG@10</th><th class='num'>B0 nDCG@10</th><th class='num'>Δ</th>"
        "<th class='num'>95% CI</th><th class='num'>p</th><th class='num'>显著</th><th class='num'>FDR q</th>"
        "<th class='num'>EvRecall 候选/B0</th><th>Hit@10 翻转 +/−</th></tr>" + "".join(comp_rows) + "</table>"
        "<div class='sub'>每行均为同配置配对（同 300 题）；不跨配置取分组均值；Δ=候选−B0；Q2_vs_Q1 为辅助对照。</div>"
    )
    (OUT / "index.html").write_text(page("261220 · BEIR 检索与召回优化本地模型基准总览", banner + cards + comp_table + run_table), encoding="utf-8")

    # run detail pages
    for label in ordered:
        r = runs[label]
        m = r.get("metrics") or {}
        mrows = "".join(
            f"<tr><td>{esc(k)}</td><td class='num'>{v.get('mean')}</td><td class='num'>{esc((v.get('ci95') or {}).get('low'))} ~ {esc((v.get('ci95') or {}).get('high'))}</td></tr>"
            for k, v in m.items()
        )
        sl_rows = "".join(
            f"<tr><td>{esc(k)}</td><td class='num'>{v.get('n')}</td><td class='num'>{pct(v.get('ndcg10_mean'))}</td><td class='num'>{pct(v.get('hit10_mean'))}</td><td class='num'>{pct(v.get('evidence_recall10_mean'))}</td><td>{esc(v.get('warning') or '')}</td></tr>"
            for k, v in (r.get("slices") or {}).items()
        )
        body = (
            f"<div class='cards'><div class='card'><div class='k'>nDCG@10</div><div class='v'>{pct(r.get('ndcg10'))}</div></div>"
            f"<div class='card'><div class='k'>Hit@10</div><div class='v'>{pct(r.get('hit10'))}</div></div>"
            f"<div class='card'><div class='k'>EvRecall@10</div><div class='v'>{pct(r.get('evidenceRecall10'))}</div></div>"
            f"<div class='card'><div class='k'>零命中</div><div class='v'>{r.get('zeroHitCases')}</div></div>"
            f"<div class='card'><div class='k'>rerank fallback</div><div class='v'>{(r.get('optimization') or {}).get('rerank_fallback_cases', 0)}</div></div></div>"
            f"<div class='banner'><b>目的：</b>{esc(r.get('purpose'))}<br><b>config_diffs：</b>{esc(r.get('configDiffs'))}<br>"
            f"<b>核心配置：</b>chunk={r.get('chunkTargetTokens')}/{r.get('chunkMaxTokens')}/{r.get('chunkOverlapTokens')} · title={r.get('includeTitle')} · section={r.get('includeSectionPath')} · index={r.get('indexVersion')}"
            f" · candidate_k={r.get('candidateK')} · rerank_top_n={r.get('rerankTopN')} · max_chunks_per_doc={r.get('maxChunksPerDoc')} · rewrite={r.get('queryRewriteMode')} · packing={r.get('packingEnabled')}/{r.get('packingMaxChars')} · mmr={r.get('mmrEnabled')}<br>"
            f"<b>spec_hash：</b><span class='mono'>{esc(r.get('specHash'))}</span></div>"
            f"<h2>指标（均值 + 95% Bootstrap CI）</h2><table><tr><th>metric</th><th class='num'>mean</th><th class='num'>95% CI</th></tr>{mrows}</table>"
            f"<h2>切片</h2><table><tr><th>slice</th><th class='num'>n</th><th class='num'>nDCG@10</th><th class='num'>Hit@10</th><th class='num'>EvRecall@10</th><th>warning</th></tr>{sl_rows}</table>"
            f"<h2>延迟/Token/索引/归因</h2><pre>{esc(json.dumps({'latency': r.get('latency'), 'tokens': r.get('tokens'), 'indexBuild': r.get('indexBuild'), 'failureAttribution': r.get('failureAttribution')}, ensure_ascii=False, indent=2))}</pre>"
            f"<div class='sub'>完整逐题结果见 archive/run_{r['runId']}_results.jsonl；证据链见 archive/evidence_chain_audit.json。</div>"
        )
        (OUT / f"run_{r['runId']}.html").write_text(page(f"Run #{r['runId']} · {label} · {r.get('groupType')}", body), encoding="utf-8")

    # funnel page
    frows = []
    for label in ordered:
        r = runs[label]
        fu = r.get("funnel") or {}
        ru = r.get("rerankUplift") or {}
        dv = r.get("diversity") or {}
        pk = r.get("packing") or {}
        lat = ((r.get("latency") or {}).get("stages_ms") or {})
        frows.append(
            f"<tr><td><b>{esc(label)}</b></td><td class='num'>{fu.get('candidate_gold_hit_rate')}</td><td class='num'>{fu.get('candidate_doc_recall_mean')}</td>"
            f"<td class='num'>{fu.get('candidate_evidence_hit_rate')}</td><td class='num'>{fu.get('rerank_input_count_avg')}</td><td class='num'>{fu.get('rerank_scored_count_avg')}</td>"
            f"<td class='num'>{pct(ru.get('pre_rerank_ndcg10'))} → {pct(ru.get('post_rerank_ndcg10'))}</td>"
            f"<td class='num'>{pct(ru.get('pre_rerank_evidence_recall10'))} → {pct(ru.get('post_rerank_evidence_recall10'))}</td>"
            f"<td class='num'>{pct(dv.get('distinct_docs_top10_avg')/10)}</td><td class='num'>{dv.get('distinct_docs_top10_avg')}</td><td class='num'>{dv.get('max_chunks_per_doc_top10_avg')}</td>"
            f"<td class='num'>{dv.get('duplicate_chunk_rate_top10_mean')}</td><td class='num'>{pk.get('kept_count_avg')}</td><td class='num'>{pk.get('doc_cap_dropped_total')}</td>"
            f"<td class='num'>{pk.get('budget_max_chars_dropped_total')}/{pk.get('per_doc_budget_dropped_total')}</td><td class='num'>{pk.get('citation_bounds_ok_rate')}</td>"
            f"<td class='num'>{pk.get('mmr_reordered_cases')}</td></tr>"
        )
    funnel_body = (
        "<div class='banner'>候选/阶段漏斗、rerank 前后同候选集 nDCG/EvRecall（前 rerank top10 由 trace pre_rerank_top10 重算，gold evidence 按配置 chunk 匹配）、多样性与 packing 统计。</div>"
        "<table><tr><th>组</th><th class='num'>候选gold命中</th><th class='num'>候选doc recall</th><th class='num'>候选证据命中</th><th class='num'>rerank输入</th><th class='num'>rerank打分</th>"
        "<th class='num'>前→后 nDCG@10</th><th class='num'>前→后 EvRecall@10</th><th class='num'>top10不同文档占比</th><th class='num'>top10不同文档数</th>"
        "<th class='num'>单文档最多块</th><th class='num'>重复块率</th><th class='num'>packed块</th><th class='num'>doc cap丢</th><th class='num'>预算/单文档丢</th>"
        "<th class='num'>citation ok</th><th class='num'>MMR重排题</th></tr>" + "".join(frows) + "</table>"
        "<h2>失败归因（确定性阶段分类）</h2><table><tr><th>组</th><th>counts</th></tr>"
        + "".join(f"<tr><td>{esc(lb)}</td><td class='mono'>{esc(json.dumps((failure.get('runs') or {}).get(lb, {}).get('counts'), ensure_ascii=False))}</td></tr>" for lb in ordered)
        + "</table>"
    )
    (OUT / "funnel.html").write_text(page("261220 · 漏斗/rerank收益/多样性/打包/归因", funnel_body), encoding="utf-8")

    # chunks page
    crows = []
    for key, c in (chunk_q.get("configs") or {}).items():
        st = c.get("chunkStats") or {}
        ge = c.get("goldEvidenceCoverage") or {}
        crows.append(
            f"<tr><td class='mono'>{esc(key)}</td><td>{esc(','.join(c.get('labels') or []))}</td><td class='num'>{c.get('chunks')}</td><td class='num'>{st.get('content_tokens_avg')}</td>"
            f"<td class='num'>{st.get('content_tokens_p95')}</td><td class='num'>{st.get('content_tokens_max')}</td><td class='num'>{st.get('small_chunk_lt50_tokens_ratio')}</td>"
            f"<td class='num'>{st.get('over_max_tokens_ratio')}</td><td class='num'>{st.get('search_text_overhead_ratio_mean')}</td><td class='num'>{st.get('overlap_pair_ratio')}</td>"
            f"<td class='num'>{st.get('overlap_mean_chars')}</td><td class='num'>{st.get('sentence_end_ratio_non_last')}</td><td class='num'>{st.get('duplicate_content_ratio')}</td>"
            f"<td class='num'>{st.get('section_path_present_ratio')}</td><td class='num'>{ge.get('matched_entries')}/{ge.get('source_evidence_entries')}</td>"
            f"<td class='num'>{c.get('buildMs')}</td><td class='num'>{c.get('indexFingerprint')}</td></tr>"
        )
    chunks_body = (
        "<div class='banner warn'>当前 splitter-v2 实现（未含 H1 修复版的跨类型小块合并/ token 级 overlap / metadata 清洗）；S 网格仅代表当前实现下相对最优。</div>"
        "<table><tr><th>配置 (target/max/overlap/section)</th><th>组</th><th class='num'>chunks</th><th class='num'>avg tokens</th><th class='num'>p95 tokens</th><th class='num'>max tokens</th>"
        "<th class='num'>&lt;50token率</th><th class='num'>超max率</th><th class='num'>search额外占比</th><th class='num'>相邻overlap率</th><th class='num'>overlap均chars</th>"
        "<th class='num'>句末标点率</th><th class='num'>重复块率</th><th class='num'>section占比</th><th class='num'>v2证据覆盖</th><th class='num'>建索引ms</th><th class='num'>fingerprint</th></tr>"
        + "".join(crows) + "</table>"
        + f"<div class='sub'>原始 chunk_stats 见 archive/chunk_quality.json 与各 run report metrics.index_build.chunk_stats；冻结阈值：小块 &lt;50 tokens（同时报告 &lt;50 chars）、overlap 相邻对最长后缀-前缀重叠 ≥20 chars。</div>"
    )
    (OUT / "chunks.html").write_text(page("261220 · 切分/索引质量（splitter-v2）", chunks_body), encoding="utf-8")

    # rewrite page
    rb = ["<div class='banner'>Q1=off / B0=rule / Q2=llm（300 题主集）；Q3 为独立冻结诊断切片（60 题，4 类扰动各 15）。</div>"]
    rw_rows = []
    for label in ("Q1", "B0", "Q2"):
        if label not in runs:
            continue
        rw = runs[label].get("rewrite") or {}
        rw_rows.append(
            f"<tr><td>{label}</td><td>{esc(rw.get('mode'))}</td><td>{esc(rw.get('llm_model'))}</td><td class='num'>{rw.get('rewrite_calls_total')}</td><td class='num'>{rw.get('rewrite_tokens_total')}</td>"
            f"<td class='num'>{rw.get('llm_used_cases')}</td><td class='num'>{rw.get('changed_cases')} ({pct(rw.get('changed_rate'))})</td>"
            f"<td class='num'>{rw.get('fallback_cases')} ({pct(rw.get('fallback_rate'))})</td><td class='num'>{pct(rw.get('guard_pass_rate'))}</td>"
            f"<td class='num'>{esc(json.dumps((rw.get('latency_ms') or {}), ensure_ascii=False))}</td><td class='mono'>{esc(json.dumps(rw.get('fallback_reasons') or {}, ensure_ascii=False))}</td></tr>"
        )
    rb.append("<h2>主集（BEIR 300）改写统计</h2><table><tr><th>组</th><th>mode</th><th>llm_model</th><th class='num'>calls</th><th class='num'>tokens</th><th class='num'>llm_used题</th><th class='num'>changed</th><th class='num'>fallback</th><th class='num'>guard pass</th><th class='num'>latency</th><th>fallback reasons</th></tr>" + "".join(rw_rows) + "</table>")
    if rewrite:
        ms = rewrite.get("summary") or {}
        rb.append("<h2>Q3 诊断切片（独立，不与 300 主集混算）</h2><table><tr><th>mode</th><th class='num'>n</th><th class='num'>nDCG@10</th><th class='num'>Hit@10</th><th class='num'>Recall@10</th><th class='num'>EvRecall@10</th><th class='num'>changed_rate</th><th class='num'>llm_used</th><th class='num'>fallback_rate</th><th class='num'>tokens</th><th class='num'>P50/P95 lat</th></tr>")
        for mode in ("off", "rule", "llm"):
            v = ms.get(mode) or {}
            rb.append(f"<tr><td>{mode}</td><td class='num'>{v.get('n')}</td><td class='num'>{pct((v.get('ndcg@10') or {}).get('mean'))}</td><td class='num'>{pct((v.get('hit@10') or {}).get('mean'))}</td><td class='num'>{pct((v.get('recall@10') or {}).get('mean'))}</td><td class='num'>{pct((v.get('evidence_recall@10') or {}).get('mean'))}</td><td class='num'>{pct(v.get('rewrite_changed_rate'))}</td><td class='num'>{v.get('llm_used_cases')}</td><td class='num'>{pct(v.get('fallback_rate'))}</td><td class='num'>{v.get('rewrite_tokens')}</td><td class='num'>{(v.get('latency_ms') or {}).get('p50')}/{(v.get('latency_ms') or {}).get('p95')}ms</td></tr>")
        rb.append("</table><h3>按扰动分组（每类 15 题 &lt;30 仅趋势）</h3><table><tr><th>transform</th><th>mode</th><th class='num'>n</th><th class='num'>nDCG@10</th><th class='num'>Hit@10</th><th class='num'>EvRecall@10</th><th class='num'>changed</th><th class='num'>fallback</th></tr>")
        for tr, modes in (rewrite.get("byTransform") or {}).items():
            for mode in ("off", "rule", "llm"):
                v = modes.get(mode) or {}
                rb.append(f"<tr><td>{esc(tr)}</td><td>{mode}</td><td class='num'>{v.get('n')}</td><td class='num'>{pct((v.get('ndcg@10') or {}).get('mean'))}</td><td class='num'>{pct((v.get('hit@10') or {}).get('mean'))}</td><td class='num'>{pct((v.get('evidence_recall@10') or {}).get('mean'))}</td><td class='num'>{pct(v.get('rewrite_changed_rate'))}</td><td class='num'>{pct(v.get('fallback_rate'))}</td></tr>")
        rb.append("</table>")
        rb.append(f"<pre>{esc(json.dumps({'comparisons': rewrite.get('comparisons'), 'boundary': rewrite.get('boundary'), 'datasetSha256': rewrite.get('datasetSha256')}, ensure_ascii=False, indent=2))}</pre>")
    smoke = load_optional("rewrite_llm_smoke.json")
    if smoke:
        rb.append(f"<h2>llm 改写冒烟</h2><pre>{esc(json.dumps(smoke.get('summary'), ensure_ascii=False, indent=2))}</pre>")
    (OUT / "rewrite.html").write_text(page("261220 · Query 改写（off/rule/llm）与 Q3 诊断", "".join(rb)), encoding="utf-8")

    # ingest page
    ib = []
    if ingest:
        checks = ingest.get("checks") or {}
        cls = "ok" if ingest.get("passed") else "bad"
        ib.append(f"<div class='banner {cls}'><b>P0-INGEST passed={esc(ingest.get('passed'))}</b> · 样本 docs={(ingest.get('sample') or {}).get('docs')} / queries={(ingest.get('sample') or {}).get('queries')}；真实路径 upload→COS→Pulsar→rag-worker→parser→splitter-v2→embedding→PG/Milvus；直建=ProductionKnowledgeTarget。</div>")
        ib.append(f"<pre>{esc(json.dumps({'checks': checks, 'directKbId': ingest.get('directKbId'), 'realKbId': ingest.get('realKbId'), 'realPath': ingest.get('realPath'), 'directPrepareStats': ingest.get('directPrepareStats'), 'settings_snapshot': ingest.get('settings_snapshot')}, ensure_ascii=False, indent=2))}</pre>")
        ib.append("<h2>逐文档 chunk 对比</h2><table><tr><th>doc_id</th><th>filename</th><th class='num'>direct chunks</th><th class='num'>real chunks</th><th>签名一致</th><th>direct doc_id字段</th><th>real doc_id字段</th></tr>")
        for row in ingest.get("perDoc") or []:
            ib.append(f"<tr><td>{esc(row.get('doc_id'))}</td><td class='mono'>{esc(row.get('filename'))}</td><td class='num'>{row.get('direct_chunks')}</td><td class='num'>{row.get('real_chunks')}</td><td>{row.get('chunk_signatures_equal')}</td><td class='mono'>{esc(str(row.get('direct_doc_id_field'))[:60])}</td><td class='mono'>{esc(str(row.get('real_doc_id_field'))[:60])}</td></tr>")
        ib.append("</table><h2>查询 top10 对比</h2><table><tr><th>queryKey</th><th>top10一致</th><th>指标一致</th><th class='num'>direct ms</th><th class='num'>real ms</th><th>direct docIds</th><th>real docIds</th></tr>")
        for row in ingest.get("queryResults") or []:
            ib.append(f"<tr><td>{esc(row.get('queryKey'))}</td><td>{row.get('top10Equal')}</td><td>{row.get('metricsEqual')}</td><td class='num'>{row.get('directLatencyMs')}</td><td class='num'>{row.get('realLatencyMs')}</td><td class='mono'>{esc(row.get('directDocIds'))}</td><td class='mono'>{esc(row.get('realDocIds'))}</td></tr>")
        ib.append("</table>")
    else:
        ib.append("<div class='banner bad'>P0-INGEST 结果缺失</div>")
    (OUT / "ingest.html").write_text(page("261220 · 真实摄取一致性门禁（P0-INGEST）", "".join(ib)), encoding="utf-8")

    # models page
    models = summary.get("models") or {}
    model_rows = f"""
    <table><tr><th>角色</th><th>模型/运行时</th><th>实际调用范围</th></tr>
    <tr><td>Embedding</td><td>{esc(json.dumps(models.get('embedding'), ensure_ascii=False))}</td><td>所有索引构建与查询 embedding；Ollama 本地，1024d</td></tr>
    <tr><td>Rerank</td><td>{esc(json.dumps(models.get('rerank'), ensure_ascii=False))}</td><td>所有正式组（B0 冻结 enabled=true）局部 rerank；llama.cpp /v1/rerank；fallback=0</td></tr>
    <tr><td>Query 改写 LLM</td><td>{esc(json.dumps(models.get('query_rewrite'), ensure_ascii=False))}</td><td>仅 Q2 + Q3 的 llm 模式实际调用（本地 qwen3.5:4b，关思考/温度0/max_tokens512/timeout2000ms）</td></tr>
    <tr><td>答案生成</td><td>{esc(json.dumps(models.get('answer'), ensure_ascii=False))}</td><td>未调用（retrieval-only，仅配置留痕）</td></tr>
    <tr><td>裁判</td><td>无</td><td>未调用</td></tr>
    </table>"""
    audit_meta = {k: audit.get(k) for k in ("runCount", "allCompleted", "allModelsUnified", "allRerankNoFallback", "allGoldEvidenceOverrideApplied", "allRuntimeConcurrency1", "allRuns300Rows")}
    body = model_rows + f"<h2>严格性审计</h2><pre>{esc(json.dumps(audit_meta, ensure_ascii=False, indent=2))}</pre>"
    body += f"<h2>数据集与重派生 gold</h2><pre>{esc(json.dumps(summary.get('goldEvidence'), ensure_ascii=False, indent=2))}</pre>"
    body += f"<h2>模型单组件延迟基准</h2><pre>{esc(json.dumps(latency, ensure_ascii=False, indent=2)[:7000])}</pre>"
    body += f"<h2>运行环境（脱敏）</h2><pre>{esc(json.dumps(selected.get('models'), ensure_ascii=False, indent=2))}</pre>"
    (OUT / "models.html").write_text(page("261220 · 模型、严格性审计与延迟基准", body), encoding="utf-8")

    # cases page: derive representative worst/best deltas from evidence + comparisons
    ev_groups = evidence.get("groups") or {}
    case_rows = []
    case_pages = []
    for pair in comparisons:
        if pair.get("pairId") not in ("Q2_vs_B0", "S1_vs_B0", "R1_vs_B0", "C1_vs_B0", "R4_vs_B0"):
            continue
        label = pair["label"]
        cand = ev_groups.get(label)
        base = ev_groups.get("B0")
        if not cand or not base:
            continue
        cmap = {str(c["caseKey"]): c for c in cand.get("cases") or []}
        bmap = {str(c["caseKey"]): c for c in base.get("cases") or []}
        keys = sorted(set(cmap) & set(bmap))
        if not keys:
            continue
        ranked = sorted(
            keys,
            key=lambda k: ((cmap[k]["metrics"].get("ndcg10") or 0) - (bmap[k]["metrics"].get("ndcg10") or 0)),
        )
        for tag, key in (("最差退化", ranked[0]), ("最大提升", ranked[-1])):
            cc, bc = cmap[key], bmap[key]
            rep_case = ((rep_full.get("cases") or {}).get(pair["pairId"]) or {}).get(f"{tag}:{key}") or {}
            cand_full = {int(c.get("rank") or i + 1): c for i, c in enumerate(((rep_case.get("candidate") or {}).get("retrievedContextsFull") or []))}
            base_full = {int(c.get("rank") or i + 1): c for i, c in enumerate(((rep_case.get("baseline") or {}).get("retrievedContextsFull") or []))}
            def top_rows(case: dict[str, Any], full_map: dict[int, dict[str, Any]]) -> str:
                out = []
                for t in case.get("top10") or []:
                    f = full_map.get(int(t.get("rank") or 0), {})
                    excerpt = str(f.get("content") or "")[:360].replace("\n", " ")
                    out.append(
                        f"<tr><td class='num'>{t.get('rank')}</td><td>{esc(t.get('doc_id'))}</td><td>{esc(t.get('title'))}</td><td>{esc(t.get('context_id'))}</td><td class='num'>{t.get('chunk_index')}</td><td class='num'>{t.get('score')}</td><td class='mono'>{esc(excerpt)}</td></tr>"
                    )
                return "".join(out)
            body = (
                f"<div class='banner warn'>{esc(tag)} · {esc(pair['pairId'])} · case {esc(key)} · 仅单题证据链展示</div>"
                f"<div class='banner'><b>问题：</b>{esc(cc.get('question'))}<br><b>goldDocs：</b>{esc(cc.get('goldDocs'))}；<b>切片：</b>{esc(cc.get('slices'))}<br>"
                f"<b>goldEvidence(v2 quote)：</b><span class='mono'>{esc(json.dumps(cc.get('goldEvidence'), ensure_ascii=False))}</span></div>"
                f"<h2>改写与候选/精排/打包</h2><pre>{esc(json.dumps({'candidateRewrite': cc.get('rewrite'), 'candidateRetrieval': cc.get('retrieval'), 'candidatePreRerankMetrics': cc.get('preRerankMetrics'), 'candidateMetrics': cc.get('metrics'), 'candidateAttribution': cc.get('attribution'), 'baselineRewrite': bc.get('rewrite'), 'baselineAttribution': bc.get('attribution')}, ensure_ascii=False, indent=2)[:7000])}</pre>"
                f"<h2>候选 Top10（{esc(label)}，含正文摘录）</h2><table><tr><th>rank</th><th>doc_id</th><th>title</th><th>context_id</th><th>chunk_index</th><th>score</th><th>content 摘录</th></tr>{top_rows(cc, cand_full)}</table>"
                f"<h2>B0 Top10（含正文摘录）</h2><table><tr><th>rank</th><th>doc_id</th><th>title</th><th>context_id</th><th>chunk_index</th><th>score</th><th>content 摘录</th></tr>{top_rows(bc, base_full)}</table>"
            )
            fname = f"case_{pair['pairId']}_{key}.html"
            (OUT / fname).write_text(page(f"逐题证据链 · {pair['pairId']} · case {key}", body), encoding="utf-8")
            case_pages.append(fname)
            case_rows.append(
                f"<tr><td>{esc(pair['pairId'])}</td><td>{esc(tag)}</td><td>{esc(key)}</td>"
                f"<td class='num'>{pct(cc['metrics'].get('ndcg10'))}</td><td class='num'>{pct(bc['metrics'].get('ndcg10'))}</td>"
                f"<td>{esc(cc['attribution'].get('category'))}</td><td><a href='{fname}'>打开证据页</a></td></tr>"
            )
    cases_body = (
        "<div class='banner'>代表案例按「问题/gold(v2 quote) → 改写 trace → 候选/前rerank/rerank/packing → 最终 top10 → 指标与归因」展示；全量逐题见 archive/evidence_chain_audit.json。</div>"
        "<table><tr><th>pair</th><th>类别</th><th>caseKey</th><th class='num'>候选 nDCG@10</th><th class='num'>B0 nDCG@10</th><th>候选归因</th><th>详情</th></tr>"
        + "".join(case_rows) + "</table>"
    )
    (OUT / "cases.html").write_text(page("261220 · 逐题证据链（代表案例）", cases_body), encoding="utf-8")

    # archive page
    arch_rows = []
    for p in sorted(ARCHIVE.rglob("*")):
        if p.is_file():
            rel = p.relative_to(ARCHIVE).as_posix()
            arch_rows.append(f"<tr><td>{esc(rel)}</td><td class='num'>{p.stat().st_size}</td></tr>")
    arch_body = "<div class='banner'>archive/ 文件列表（SHA256 见 archive/SHA256SUMS；日志在 archive/logs/）。</div><table><tr><th>file</th><th class='num'>bytes</th></tr>" + "".join(arch_rows) + "</table>"
    (OUT / "archive.html").write_text(page("261220 · 归档文件", arch_body), encoding="utf-8")

    # monitor page (real demo run via local API proxy; B0 config, reuses KB/rerank cache -> fast, not official)
    b0_options = {g["label"]: g["options"] for g in selected["groups"]}["B0"]
    b0_options = dict(b0_options)
    b0_options["rerank"] = {**dict(b0_options.get("rerank") or {}), "enabled": False}
    payload_json = json.dumps({"datasetId": 3, "adapter": "production_knowledge", "trials": 1, "options": b0_options}, ensure_ascii=False)
    monitor = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>261220 BEIR 基准 · 实时监控</title><style>{CSS}</style></head>
<body><h1>261220 BEIR 基准 · 实时监控（演示 run，不计入正式统计）</h1>
<div class="banner warn">通过本地评测 API 真实创建并轮询一个 B0 配置演示 run（复用 B0 隔离 KB、关闭 rerank 以缩短录制时间；非正式配置）；仅用于过程验证与连续录屏，不计入正式 14 个 run。</div>
<button id="start">创建并轮询本地演示 run</button>
<div class="cards" style="margin-top:14px">
<div class="card"><div class="k">Run ID</div><div class="v" id="runId">-</div></div>
<div class="card"><div class="k">状态</div><div class="v" id="status">idle</div></div>
<div class="card"><div class="k">进度</div><div class="v" id="progress">-</div></div>
<div class="card"><div class="k">nDCG@10</div><div class="v" id="ndcg">-</div></div>
</div>
<div class="progress"><div id="bar" style="width:0%"></div></div>
<pre id="log">等待点击...</pre>
<script>
const payload = {payload_json};
const logEl = document.getElementById('log');
function log(s){{ logEl.textContent += '\\n' + new Date().toLocaleTimeString() + ' ' + s; }}
document.getElementById('start').onclick = async () => {{
  const btn = document.getElementById('start'); btn.disabled = true;
  log('POST /api/create');
  const r = await fetch('/api/create', {{method:'POST', headers:{{'Content-Type':'application/json'}}, body:JSON.stringify(payload)}});
  const created = await r.json();
  const run = (created.data && created.data.id) ? created.data : null;
  if (!run) {{ log('create failed: ' + JSON.stringify(created).slice(0,500)); btn.disabled = false; return; }}
  const id = run.id;
  document.getElementById('runId').textContent = '#' + id;
  const es = run.evalSpec || {{}};
  log('created run #' + id + ' target=' + ((es.target||{{}}).effective_adapter) + ' chunker=' + ((es.index||{{}}).chunker_version) + ' rerank_top_n=' + ((es.rerank||{{}}).top_n));
  let tries = 0;
  while (tries++ < 300) {{
    const rr = await fetch('/api/run/' + id); const j = await rr.json();
    const d = (j.data && j.data.run) ? j.data.run : null;
    if (!d) {{ log('poll no data'); await new Promise(z=>setTimeout(z,1000)); continue; }}
    const st = d.status || '';
    document.getElementById('status').textContent = st;
    const comp = d.completedCases != null ? d.completedCases : '-'; const tot = d.totalCases != null ? d.totalCases : '-';
    document.getElementById('progress').textContent = comp + '/' + tot;
    const p = (typeof comp === 'number' && typeof tot === 'number' && tot > 0) ? Math.round(comp/tot*100) : 0;
    document.getElementById('bar').style.width = p + '%';
    if (tries === 1 || tries % 4 === 0) log('poll #' + id + ' status=' + st + ' progress=' + comp + '/' + tot);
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
        "bestLabel": best.get("label"),
        "bestRunId": best.get("runId"),
        "bestNdcg10": best.get("ndcg10"),
        "b0RunId": b0.get("runId"),
        "casePages": case_pages,
        "runIds": [runs[x].get("runId") for x in ordered],
    }
    (OUT / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"pages written to {OUT}: runs={len(ordered)} comparisons={len(comparisons)} cases={len(case_pages)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
