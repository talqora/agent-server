#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""基于 chunk切分分析/archive/db_raw 的原始 DB 导出，复现/分析当前代码的 chunk 切分。

产物（写入 chunk切分分析/archive/derived/）：
- chunk_analysis_summary.json：所有配置的 chunk 统计、边界/重叠/开销分析、DB KB37/38 对照、中文 v1/v2 对照与检索回归分析
- chunks.zh_v1.jsonl.gz / chunks.zh_v2.jsonl.gz / chunks.beir_v2.jsonl.gz：当前代码按评测配置重建的完整 chunk（含 content/search_text）
- zh_retrieval_rank_changes_98_vs_99.json：38 题 #98(v1) vs #99(v2) 逐题文档排名与多 chunk 占比

说明：BEIR 官方 run 全部使用 splitter-v1（800/100 字符）；中文 v1/v2 都在 sandbox 内运行，chunks 未落 PG，
本脚本用 DB 导出的 corpus + 当前代码 + run evalSpec 参数精确重建（并对 #98/#99 检索上下文做内容一致性校验）。
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from rag_server.modules.knowledge.parser import text_to_blocks
from rag_server.modules.knowledge.splitter import (
    SplitOptions,
    StructuredSplitOptions,
    build_search_text,
    estimate_tokens_precise,
    split_document,
    split_text,
)

HERE = Path(__file__).resolve().parent
RAW = HERE / "archive" / "db_raw"
OUT = HERE / "archive" / "derived"
OUT.mkdir(parents=True, exist_ok=True)

SENT_END = tuple("。！？!?.;；:")
CJK_RE = __import__("re").compile(r"[\u4e00-\u9fff]")


def read_jsonl_gz(name: str) -> list[dict[str, Any]]:
    path = RAW / name
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl_gz(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=6, mtime=0) as gz:
            for row in rows:
                gz.write((json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))


def q(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    arr = sorted(vals)
    idx = max(0, min(len(arr) - 1, math.ceil(p * len(arr)) - 1))
    return float(arr[idx])


def dist(vals: list[float | int]) -> dict[str, float | int | None]:
    if not vals:
        return {"n": 0, "min": None, "p50": None, "p95": None, "max": None, "mean": None}
    arr = [float(v) for v in vals]
    return {
        "n": len(arr),
        "min": round(min(arr), 2),
        "p50": round(q(arr, 0.5), 2),
        "p95": round(q(arr, 0.95), 2),
        "max": round(max(arr), 2),
        "mean": round(statistics.mean(arr), 2),
    }


def overlap_len(a: str, b: str, max_len: int = 1200) -> int:
    """最长 a 后缀 == b 前缀的长度（KMP；限制 max_len 控制复杂度）。"""
    m = min(len(a), len(b), max_len)
    if m <= 0:
        return 0
    tail = a[-m:]
    head = b[:m]
    s = head + "\x00" + tail
    pi = [0] * len(s)
    for i in range(1, len(s)):
        j = pi[i - 1]
        c = s[i]
        while j and c != s[j]:
            j = pi[j - 1]
        if c == s[j]:
            j += 1
        pi[i] = j
    return min(pi[-1], m)


def make_chunk_id_map(chunks: list[dict[str, Any]]) -> dict[tuple[str, int], dict[str, Any]]:
    return {(str(c["doc_id"]), int(c["chunk_index"])): c for c in chunks}


def analyze_chunks(
    chunks: list[dict[str, Any]],
    *,
    label: str,
    chunker_version: str,
    include_title: bool,
    include_section_path: bool,
    max_tokens: int | None = None,
    target_tokens: int | None = None,
    overlap_tokens: int | None = None,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    max_len_for_overlap: int = 1200,
) -> dict[str, Any]:
    by_doc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in chunks:
        by_doc[str(c["doc_id"])].append(c)
    for lst in by_doc.values():
        lst.sort(key=lambda x: int(x["chunk_index"]))

    clens = [len(c["content"]) for c in chunks]
    slens = [len(c.get("search_text") or c["content"]) for c in chunks]
    toks = [int(c.get("token_count") or estimate_tokens_precise(c["content"])) for c in chunks]
    overhead = [len(c.get("search_text") or c["content"]) - len(c["content"]) for c in chunks]
    overhead_ratio = [
        (len(c.get("search_text") or c["content"]) - len(c["content"])) / max(1, len(c.get("search_text") or c["content"]))
        for c in chunks
    ]
    type_counts = Counter(str(c.get("chunk_type") or "legacy") for c in chunks)
    chunks_per_doc = [len(v) for v in by_doc.values()]
    section_ratio = sum(1 for c in chunks if c.get("section_path")) / max(1, len(chunks))
    section_anchor_ratio = sum(1 for c in chunks if "{#" in str(c.get("section_path") or "")) / max(1, len(chunks))
    title_prefix_ratio = sum(
        1
        for c in chunks
        if c.get("title") and (c.get("search_text") or "").startswith(str(c["title"]) + "\n")
    ) / max(1, len(chunks))
    title_in_content_ratio = sum(
        1 for c in chunks if c.get("title") and c["content"].startswith(str(c["title"]))
    ) / max(1, len(chunks))
    metadata_header_chunks = sum(
        1
        for c in chunks
        if c["content"].lstrip().startswith(("标题：", "来源：", "原文：", "许可证："))
        or "标题：" in c["content"][:40]
    )
    hashes = Counter(hashlib.sha256(c["content"].strip().encode("utf-8")).hexdigest() for c in chunks)
    dup_groups = sum(1 for v in hashes.values() if v > 1)
    dup_chunks = sum(v for v in hashes.values() if v > 1)

    # adjacent boundary + overlap statistics
    pairs = 0
    ov_chars: list[int] = []
    ov_tokens: list[int] = []
    overlap_pairs = 0
    non_last_end_sent = 0
    mid_sentence_pairs = 0
    for doc_id, lst in by_doc.items():
        for a, b in zip(lst, lst[1:]):
            pairs += 1
            if a["content"].rstrip().endswith(SENT_END):
                non_last_end_sent += 1
            ov = overlap_len(a["content"], b["content"], max_len_for_overlap)
            if ov > 0:
                overlap_pairs += 1
                ov_chars.append(ov)
                ov_tokens.append(estimate_tokens_precise(a["content"][-ov:]))
            # 没重叠且前块不是句末标点 / 后块像续写，记为疑似跨块断句
            if ov == 0 and not a["content"].rstrip().endswith(SENT_END):
                mid_sentence_pairs += 1
    all_chunk_end_sent = sum(1 for c in chunks if c["content"].rstrip().endswith(SENT_END))
    # per type stats
    by_type: dict[str, dict[str, Any]] = {}
    for t, cnt in type_counts.most_common():
        tc = [c for c in chunks if str(c.get("chunk_type") or "legacy") == t]
        by_type[t] = {
            "count": cnt,
            "content_chars": dist([len(c["content"]) for c in tc]),
            "token_est": dist([int(c.get("token_count") or estimate_tokens_precise(c["content"])) for c in tc]),
            "search_chars": dist([len(c.get("search_text") or c["content"]) for c in tc]),
            "overhead_chars": dist([len(c.get("search_text") or c["content"]) - len(c["content"]) for c in tc]),
            "content_lt50": sum(1 for c in tc if len(c["content"]) < 50),
        }
    top_docs = sorted(
        ({"doc_id": d, "chunks": len(v)} for d, v in by_doc.items()),
        key=lambda x: -x["chunks"],
    )[:8]
    return {
        "label": label,
        "config": {
            "chunker_version": chunker_version,
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
            "target_tokens": target_tokens,
            "max_tokens": max_tokens,
            "overlap_tokens": overlap_tokens,
            "include_title": include_title,
            "include_section_path": include_section_path,
        },
        "chunk_count": len(chunks),
        "doc_count": len(by_doc),
        "chunks_per_doc": dist(chunks_per_doc),
        "docs_ge_10_chunks": sum(1 for n in chunks_per_doc if n >= 10),
        "docs_ge_30_chunks": sum(1 for n in chunks_per_doc if n >= 30),
        "max_chunks_doc": max(top_docs, key=lambda x: x["chunks"]) if top_docs else None,
        "top_docs_by_chunks": top_docs,
        "content_chars": dist(clens),
        "token_est_precise": dist(toks),
        "search_chars": dist(slens),
        "search_overhead_chars": dist(overhead),
        "search_overhead_ratio": {
            "mean": round(statistics.mean(overhead_ratio), 4) if overhead_ratio else 0,
            "p50": round(q(overhead_ratio, 0.5), 4),
            "p95": round(q(overhead_ratio, 0.95), 4),
            "gt_50pct_chunks": sum(1 for x in overhead_ratio if x > 0.5),
        },
        "total_content_chars": sum(clens),
        "total_search_chars": sum(slens),
        "content_lt_20": sum(1 for n in clens if n < 20),
        "content_lt_50": sum(1 for n in clens if n < 50),
        "content_lt_100": sum(1 for n in clens if n < 100),
        "token_gt_500": sum(1 for n in toks if n > 500),
        "token_gt_800": sum(1 for n in toks if n > 800),
        "max_token_est": max(toks) if toks else 0,
        "type_counts": dict(type_counts),
        "by_type": by_type,
        "section_path_ratio": round(section_ratio, 4),
        "section_anchor_ratio": round(section_anchor_ratio, 4),
        "title_prefix_ratio": round(title_prefix_ratio, 4),
        "title_in_content_ratio": round(title_in_content_ratio, 4),
        "metadata_header_chunks": metadata_header_chunks,
        "duplicate_content_hash_groups": dup_groups,
        "duplicate_content_chunks": dup_chunks,
        "adjacent_pairs": pairs,
        "adjacent_overlap_pairs": overlap_pairs,
        "adjacent_overlap_ratio": round(overlap_pairs / max(1, pairs), 4),
        "adjacent_overlap_chars": dist(ov_chars),
        "adjacent_overlap_tokens_est": dist(ov_tokens),
        "adjacent_overlap_chars_mean_all_pairs": round(sum(ov_chars) / max(1, pairs), 2),
        "adjacent_overlap_tokens_mean_all_pairs": round(sum(ov_tokens) / max(1, pairs), 2),
        "adjacent_no_overlap_mid_sentence_pairs": mid_sentence_pairs,
        "chunk_end_sentence_punct_ratio": round(all_chunk_end_sent / max(1, len(chunks)), 4),
        "non_last_chunks_end_sentence_punct_ratio": round(non_last_end_sent / max(1, pairs), 4),
        "non_last_chunks_no_overlap_mid_sentence_ratio": round(mid_sentence_pairs / max(1, pairs), 4),
    }


def load_docs(dataset_id: int) -> list[dict[str, Any]]:
    docs = read_jsonl_gz(f"agent_eval_corpus.dataset_{dataset_id}.jsonl.gz")
    docs.sort(key=lambda x: int(x["id"]))
    return docs


def build_v1(docs: list[dict[str, Any]], *, include_title: bool, chunk_size: int = 800, overlap: int = 100) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cid = 0
    for d in docs:
        title = str(d.get("title") or "")
        content = str(d.get("content") or "").strip()
        for idx, piece in enumerate(split_text(content, SplitOptions(chunk_size, overlap))):
            cid += 1
            search_text = build_search_text(
                title, "", piece, include_title=include_title, include_section_path=False
            )
            rows.append(
                {
                    "chunk_id": cid,
                    "doc_id": str(d["doc_id"]),
                    "chunk_index": idx,
                    "title": title,
                    "content": piece,
                    "search_text": search_text if include_title else piece,
                    "token_count_est": estimate_tokens_precise(piece),
                    "token_count_v1": math.ceil(len(piece) / 3),
                    "chunk_type": "legacy",
                    "section_path": "",
                    "content_hash": hashlib.sha256(piece.strip().encode("utf-8")).hexdigest()[:16],
                }
            )
    return rows


def build_v2(
    docs: list[dict[str, Any]],
    *,
    include_title: bool,
    include_section_path: bool,
    target_tokens: int = 500,
    max_tokens: int = 800,
    overlap_tokens: int = 50,
) -> list[dict[str, Any]]:
    opts = StructuredSplitOptions(
        target_tokens=target_tokens,
        max_tokens=max_tokens,
        overlap_tokens=overlap_tokens,
        include_title=include_title,
        include_section_path=include_section_path,
    )
    rows: list[dict[str, Any]] = []
    cid = 0
    for d in docs:
        title = str(d.get("title") or "")
        content = str(d.get("content") or "").strip()

        class _Doc:
            pass

        doc = _Doc()
        doc.title = title  # type: ignore[attr-defined]
        doc.blocks = text_to_blocks(content)  # type: ignore[attr-defined]
        for idx, dr in enumerate(split_document(doc, opts)):
            cid += 1
            rows.append(
                {
                    "chunk_id": cid,
                    "doc_id": str(d["doc_id"]),
                    "chunk_index": idx,
                    "title": title,
                    "content": dr.content,
                    "search_text": dr.search_text,
                    "token_count_est": dr.token_count,
                    "chunk_type": dr.chunk_type,
                    "section_path": dr.section_path,
                    "content_hash": dr.content_hash,
                    "page_start": dr.page_start,
                    "page_end": dr.page_end,
                }
            )
    return rows


def main() -> int:
    summary: dict[str, Any] = {
        "about": "基于 chunk切分分析/archive/db_raw 原始导出与当前代码重建的 chunk 切分分析",
        "sources": {
            "corpus_dataset_3": "agent_eval_corpus.dataset_3.jsonl.gz",
            "corpus_dataset_9": "agent_eval_corpus.dataset_9.jsonl.gz",
            "kb37_chunks": "knowledge_base_chunks.kb_37.jsonl.gz",
            "kb38_chunks": "knowledge_base_chunks.kb_38.jsonl.gz",
            "cases_dataset_3": "agent_eval_cases.dataset_3.jsonl.gz",
            "cases_dataset_9": "agent_eval_cases.dataset_9.jsonl.gz",
            "runs": "agent_eval_runs.dataset_3_9.jsonl.gz",
            "results": "agent_eval_results.dataset_9.jsonl.gz",
        },
        "derived_files": {},
    }
    # ---------- 1. DB BEIR KB37 / KB38 ----------
    kb37 = read_jsonl_gz("knowledge_base_chunks.kb_37.jsonl.gz")
    kb38 = read_jsonl_gz("knowledge_base_chunks.kb_38.jsonl.gz")
    kb37_by = {(str(x["doc_id"]), int(x["chunk_index"])): x for x in kb37}
    kb38_by = {(str(x["doc_id"]), int(x["chunk_index"])): x for x in kb38}
    common = set(kb37_by) & set(kb38_by)
    content_equal = sum(1 for k in common if kb37_by[k]["content"] == kb38_by[k]["content"])
    search_prefix_equal = sum(
        1
        for x in kb38
        if x.get("search_text") == f"{x.get('title') or ''}\n{x['content']}"
    )
    kb_stats = analyze_chunks(
        [
            {
                "doc_id": str(x["doc_id"]),
                "chunk_index": int(x["chunk_index"]),
                "title": x.get("title") or "",
                "content": x["content"],
                "search_text": x.get("search_text") or x["content"],
                "token_count": estimate_tokens_precise(x["content"]),
                "chunk_type": x.get("chunk_type") or "legacy",
                "section_path": x.get("section_path") or "",
            }
            for x in kb38
        ],
        label="beir_prod_kb38_splitter_v1_title(v2 schema)",
        chunker_version="splitter-v1",
        include_title=True,
        include_section_path=False,
        chunk_size=800,
        chunk_overlap=100,
    )
    kb37_stats = analyze_chunks(
        [
            {
                "doc_id": str(x["doc_id"]),
                "chunk_index": int(x["chunk_index"]),
                "title": "",
                "content": x["content"],
                "search_text": x["content"],
                "token_count": estimate_tokens_precise(x["content"]),
                "chunk_type": "legacy",
                "section_path": "",
            }
            for x in kb37
        ],
        label="beir_prod_kb37_legacy_v1",
        chunker_version="splitter-v1",
        include_title=False,
        include_section_path=False,
        chunk_size=800,
        chunk_overlap=100,
    )
    summary["db_beir_chunks"] = {
        "kb37": kb37_stats,
        "kb38": kb_stats,
        "kb37_vs_kb38": {
            "chunks_37": len(kb37),
            "chunks_38": len(kb38),
            "key_intersection": len(common),
            "content_equal": content_equal,
            "content_equal_ratio": round(content_equal / max(1, len(common)), 6),
            "kb38_search_text_equals_title_newline_content": search_prefix_equal,
            "kb38_search_text_equals_title_newline_content_ratio": round(search_prefix_equal / max(1, len(kb38)), 6),
        },
    }

    # ---------- 2. BEIR corpus rebuild v1 / v2 ----------
    beir_docs = load_docs(3)
    beir_v1 = build_v1(beir_docs, include_title=True)
    v1_key_eq = sum(
        1
        for c in beir_v1
        if (str(c["doc_id"]), int(c["chunk_index"])) in kb37_by
        and kb37_by[(str(c["doc_id"]), int(c["chunk_index"]))]["content"] == c["content"]
    )
    beir_v1_stats = analyze_chunks(
        beir_v1, label="beir_v1_800_100_title", chunker_version="splitter-v1", include_title=True,
        include_section_path=False, chunk_size=800, chunk_overlap=100, max_len_for_overlap=900,
    )
    beir_v2 = build_v2(beir_docs, include_title=True, include_section_path=True, target_tokens=500, max_tokens=800, overlap_tokens=50)
    beir_v2_stats = analyze_chunks(
        beir_v2, label="beir_v2_current_default_500_800_50_title_section", chunker_version="splitter-v2",
        include_title=True, include_section_path=True, target_tokens=500, max_tokens=800, overlap_tokens=50,
    )
    beir_v2_300 = build_v2(beir_docs, include_title=True, include_section_path=True, target_tokens=300, max_tokens=500, overlap_tokens=40)
    beir_v2_300_stats = analyze_chunks(
        beir_v2_300, label="beir_v2_sensitivity_target300_max500", chunker_version="splitter-v2",
        include_title=True, include_section_path=True, target_tokens=300, max_tokens=500, overlap_tokens=40,
    )
    # gold_evidence quotes vs v1/v2 chunks
    beir_cases = read_jsonl_gz("agent_eval_cases.dataset_3.jsonl.gz")
    v1_by_doc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in beir_v1:
        v1_by_doc[str(c["doc_id"])].append(c)
    v2_by_doc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in beir_v2:
        v2_by_doc[str(c["doc_id"])].append(c)
    ev_total = 0
    ev_v1_single = 0
    ev_v2_single = 0
    ev_examples_outside = []
    for case in beir_cases:
        for ev in (case.get("meta") or {}).get("gold_evidence") or []:
            quote = str(ev.get("quote") or "").strip()
            if not quote:
                continue
            ev_total += 1
            doc_id = str(ev.get("doc_id") or "")
            if any(quote in c["content"] for c in v1_by_doc.get(doc_id, [])):
                ev_v1_single += 1
            if any(quote in c["content"] for c in v2_by_doc.get(doc_id, [])):
                ev_v2_single += 1
            elif len(ev_examples_outside) < 5:
                ev_examples_outside.append({"case": case["case_key"], "doc_id": doc_id, "quote": quote[:80], "doc_len": len(next((d["content"] for d in beir_docs if str(d["doc_id"]) == doc_id), ""))})
    summary["beir_corpus_rebuild"] = {
        "docs": len(beir_docs),
        "v1_rebuild": beir_v1_stats,
        "v1_rebuild_matches_kb37_content": v1_key_eq,
        "v1_rebuild_matches_kb37_ratio": round(v1_key_eq / max(1, len(kb37)), 6),
        "v2_rebuild": beir_v2_stats,
        "v2_sensitivity_target300_max500": beir_v2_300_stats,
        "gold_evidence": {
            "total_quotes": ev_total,
            "found_whole_in_single_v1_chunk": ev_v1_single,
            "found_whole_in_single_v1_chunk_ratio": round(ev_v1_single / max(1, ev_total), 4),
            "found_whole_in_single_v2_chunk": ev_v2_single,
            "found_whole_in_single_v2_chunk_ratio": round(ev_v2_single / max(1, ev_total), 4),
            "v2_outside_examples": ev_examples_outside,
        },
    }
    write_jsonl_gz(OUT / "chunks.beir_v2.jsonl.gz", beir_v2)
    summary["derived_files"]["chunks.beir_v2.jsonl.gz"] = len(beir_v2)

    # ---------- 3. Chinese v1/v2 rebuild ----------
    zh_docs = load_docs(9)
    zh_v1 = build_v1(zh_docs, include_title=False)
    zh_v1_stats = analyze_chunks(
        zh_v1, label="zh_v1_800_100_off_title", chunker_version="splitter-v1", include_title=False,
        include_section_path=False, chunk_size=800, chunk_overlap=100, max_len_for_overlap=900,
    )
    zh_v2 = build_v2(zh_docs, include_title=True, include_section_path=True, target_tokens=500, max_tokens=800, overlap_tokens=50)
    zh_v2_stats = analyze_chunks(
        zh_v2, label="zh_v2_current_default_500_800_50_title_section", chunker_version="splitter-v2",
        include_title=True, include_section_path=True, target_tokens=500, max_tokens=800, overlap_tokens=50,
    )
    # 同样 chunk 切分，只改 search_text 富化：无标题/仅标题（用于拆标题/章节开销假设）
    zh_v2_content_only = []
    for c in zh_v2:
        d = dict(c)
        d["search_text"] = c["content"]
        d["chunk_type"] = c["chunk_type"]
        d["section_path"] = ""
        zh_v2_content_only.append(d)
    zh_v2_content_stats = analyze_chunks(
        zh_v2_content_only, label="zh_v2_same_chunks_search_text_content_only", chunker_version="splitter-v2",
        include_title=False, include_section_path=False, target_tokens=500, max_tokens=800, overlap_tokens=50,
    )
    zh_v2_title_only = []
    for c in zh_v2:
        d = dict(c)
        d["search_text"] = build_search_text(c["title"], "", c["content"], include_title=True, include_section_path=False)
        zh_v2_title_only.append(d)
    zh_v2_title_stats = analyze_chunks(
        zh_v2_title_only, label="zh_v2_same_chunks_search_text_title_only", chunker_version="splitter-v2",
        include_title=True, include_section_path=False, target_tokens=500, max_tokens=800, overlap_tokens=50,
    )
    zh_v2_large = build_v2(zh_docs, include_title=True, include_section_path=True, target_tokens=1000, max_tokens=1600, overlap_tokens=100)
    zh_v2_large_stats = analyze_chunks(
        zh_v2_large, label="zh_v2_sensitivity_target1000_max1600", chunker_version="splitter-v2",
        include_title=True, include_section_path=True, target_tokens=1000, max_tokens=1600, overlap_tokens=100,
    )
    write_jsonl_gz(OUT / "chunks.zh_v1.jsonl.gz", zh_v1)
    write_jsonl_gz(OUT / "chunks.zh_v2.jsonl.gz", zh_v2)
    summary["derived_files"]["chunks.zh_v1.jsonl.gz"] = len(zh_v1)
    summary["derived_files"]["chunks.zh_v2.jsonl.gz"] = len(zh_v2)

    # validate against run_98 / run_99 index_build chunks from runs export
    runs = read_jsonl_gz("agent_eval_runs.dataset_3_9.jsonl.gz")
    run_meta = {int(r["id"]): r for r in runs}
    zh98_expected = int(((run_meta[98].get("metrics") or {}).get("index_build") or {}).get("chunks") or 0)
    zh99_expected = int(((run_meta[99].get("metrics") or {}).get("index_build") or {}).get("chunks") or 0)
    zh98_index_embed = ((run_meta[98].get("metrics") or {}).get("index_build") or {}).get("cache")
    zh99_index_embed = ((run_meta[99].get("metrics") or {}).get("index_build") or {}).get("cache")

    # results for run 98/99 validation + regression analysis
    res_rows = read_jsonl_gz("agent_eval_results.dataset_9.jsonl.gz")
    res98 = {str(r["case_key"]): r for r in res_rows if int(r["run_id"]) == 98}
    res99 = {str(r["case_key"]): r for r in res_rows if int(r["run_id"]) == 99}
    zh_cases = {str(r["case_key"]): r for r in read_jsonl_gz("agent_eval_cases.dataset_9.jsonl.gz")}
    v1_map = make_chunk_id_map(zh_v1)
    v2_map = make_chunk_id_map(zh_v2)

    def context_match_stats(res: dict[str, dict[str, Any]], cmap: dict[tuple[str, int], dict[str, Any]]) -> dict[str, Any]:
        total = match = 0
        for row in res.values():
            for ctx in row.get("retrieved_contexts") or []:
                total += 1
                key = (str(ctx.get("doc_id")), int(ctx.get("chunk_index") if ctx.get("chunk_index") is not None else -1))
                c = cmap.get(key)
                if c is not None and c["content"] == str(ctx.get("content") or ""):
                    match += 1
        return {"retrieved_contexts": total, "content_exact_matches_derived": match, "ratio": round(match / max(1, total), 4)}

    summary["zh_corpus_rebuild"] = {
        "docs": len(zh_docs),
        "run98_expected_chunks": zh98_expected,
        "rebuilt_v1_chunks": len(zh_v1),
        "v1_count_matches_run98": len(zh_v1) == zh98_expected,
        "run99_expected_chunks": zh99_expected,
        "rebuilt_v2_chunks": len(zh_v2),
        "v2_count_matches_run99": len(zh_v2) == zh99_expected,
        "run98_index_embed_cache": zh98_index_embed,
        "run99_index_embed_cache": zh99_index_embed,
        "context_match_v1_run98": context_match_stats(res98, v1_map),
        "context_match_v2_run99": context_match_stats(res99, v2_map),
        "v1": zh_v1_stats,
        "v2": zh_v2_stats,
        "v2_search_text_content_only": zh_v2_content_stats,
        "v2_search_text_title_only": zh_v2_title_stats,
        "v2_sensitivity_target1000_max1600": zh_v2_large_stats,
    }

    # ---------- 4. Chinese #98 vs #99 retrieval regression analysis ----------
    def doc_rank(rows: list[dict[str, Any]], gold: list[str]) -> tuple[int | None, int]:
        seen: list[str] = []
        for ctx in rows:
            d = str(ctx.get("doc_id"))
            if d not in seen:
                seen.append(d)
        ranks = [seen.index(g) + 1 for g in gold if g in seen]
        return (min(ranks) if ranks else None), len(seen)

    case_changes = []
    rank98_dist: Counter[int] = Counter()
    rank99_dist: Counter[int] = Counter()
    agg = {
        "docs98": [], "docs99": [],
        "maxdup98": [], "maxdup99": [],
        "top10_len98": [], "top10_len99": [],
        "top10_lt50_98": [], "top10_lt50_99": [],
    }
    for key in sorted(res98, key=lambda k: int(zh_cases[k]["order_index"])):
        a, b = res98[key], res99[key]
        gold = [str(x) for x in (zh_cases[key].get("relevant_doc_ids") or [])]
        ra, da = doc_rank(a.get("retrieved_contexts") or [], gold)
        rb, db = doc_rank(b.get("retrieved_contexts") or [], gold)
        if ra:
            rank98_dist[ra] += 1
        if rb:
            rank99_dist[rb] += 1
        ca = Counter(str(c.get("doc_id")) for c in (a.get("retrieved_contexts") or []))
        cb = Counter(str(c.get("doc_id")) for c in (b.get("retrieved_contexts") or []))
        agg["docs98"].append(da); agg["docs99"].append(db)
        agg["maxdup98"].append(max(ca.values()) if ca else 0)
        agg["maxdup99"].append(max(cb.values()) if cb else 0)
        len98 = [len(str(c.get("content") or "")) for c in a.get("retrieved_contexts") or []]
        len99 = [len(str(c.get("content") or "")) for c in b.get("retrieved_contexts") or []]
        if len98:
            agg["top10_len98"].append(statistics.mean(len98))
            agg["top10_lt50_98"].append(sum(1 for n in len98 if n < 50) / len(len98))
        if len99:
            agg["top10_len99"].append(statistics.mean(len99))
            agg["top10_lt50_99"].append(sum(1 for n in len99 if n < 50) / len(len99))
        case_changes.append(
            {
                "case_key": key,
                "question": a.get("question"),
                "gold_docs": gold,
                "rank_v1_run98": ra,
                "rank_v2_run99": rb,
                "distinct_docs_top10_v1": da,
                "distinct_docs_top10_v2": db,
                "max_chunks_same_doc_v1": max(ca.values()) if ca else 0,
                "max_chunks_same_doc_v2": max(cb.values()) if cb else 0,
                "top10_docs_v1": [str(c.get("doc_id")) for c in (a.get("retrieved_contexts") or [])],
                "top10_docs_v2": [str(c.get("doc_id")) for c in (b.get("retrieved_contexts") or [])],
                "top10_chunk_chars_mean_v1": round(statistics.mean(len98), 1) if len98 else None,
                "top10_chunk_chars_mean_v2": round(statistics.mean(len99), 1) if len99 else None,
                "top10_lt50_share_v1": round(agg["top10_lt50_98"][-1], 3) if len98 else None,
                "top10_lt50_share_v2": round(agg["top10_lt50_99"][-1], 3) if len99 else None,
                "metrics_v1": a.get("metrics", {}).get("retrieval_metrics"),
                "metrics_v2": b.get("metrics", {}).get("retrieval_metrics"),
            }
        )
    summary["zh_retrieval_v1_vs_v2_run98_99"] = {
        "n_cases": len(case_changes),
        "rank_dist_v1": {str(k): v for k, v in sorted(rank98_dist.items())},
        "rank_dist_v2": {str(k): v for k, v in sorted(rank99_dist.items())},
        "top1_changed_cases": [c["case_key"] for c in case_changes if c["rank_v1_run98"] == 1 and c["rank_v2_run99"] != 1],
        "top1_improved_cases": [c["case_key"] for c in case_changes if c["rank_v1_run98"] != 1 and c["rank_v2_run99"] == 1],
        "avg_distinct_docs_top10_v1": round(statistics.mean(agg["docs98"]), 2),
        "avg_distinct_docs_top10_v2": round(statistics.mean(agg["docs99"]), 2),
        "avg_max_chunks_same_doc_v1": round(statistics.mean(agg["maxdup98"]), 2),
        "avg_max_chunks_same_doc_v2": round(statistics.mean(agg["maxdup99"]), 2),
        "avg_top10_chunk_chars_v1": round(statistics.mean(agg["top10_len98"]), 1),
        "avg_top10_chunk_chars_v2": round(statistics.mean(agg["top10_len99"]), 1),
        "avg_top10_lt50_share_v1": round(statistics.mean(agg["top10_lt50_98"]), 3),
        "avg_top10_lt50_share_v2": round(statistics.mean(agg["top10_lt50_99"]), 3),
        "run98_metrics": (run_meta[98].get("metrics") or {}).get("retrieval"),
        "run99_metrics": (run_meta[99].get("metrics") or {}).get("retrieval"),
        "cases": case_changes,
    }
    (OUT / "zh_retrieval_rank_changes_98_vs_99.json").write_text(
        json.dumps(summary["zh_retrieval_v1_vs_v2_run98_99"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    summary["derived_files"]["zh_retrieval_rank_changes_98_vs_99.json"] = len(case_changes)

    # global summary
    summary["key_findings"] = {
        "zh_v1_chunks": len(zh_v1),
        "zh_v2_chunks": len(zh_v2),
        "zh_v2_vs_v1_ratio": round(len(zh_v2) / max(1, len(zh_v1)), 2),
        "zh_v1_avg_chars": zh_v1_stats["content_chars"]["mean"],
        "zh_v2_avg_chars": zh_v2_stats["content_chars"]["mean"],
        "zh_v1_avg_token_est": zh_v1_stats["token_est_precise"]["mean"],
        "zh_v2_avg_token_est": zh_v2_stats["token_est_precise"]["mean"],
        "zh_v2_search_overhead_ratio_mean": zh_v2_stats["search_overhead_ratio"]["mean"],
        "zh_v2_content_lt50": zh_v2_stats["content_lt_50"],
        "zh_v2_chunks_per_doc_mean": zh_v2_stats["chunks_per_doc"]["mean"],
        "zh_v1_index_embed_tokens": (zh98_index_embed or {}).get("tokens"),
        "zh_v2_index_embed_tokens": (zh99_index_embed or {}).get("tokens"),
        "zh_v1_actual_tokens_per_chunk": round(((zh98_index_embed or {}).get("tokens") or 0) / max(1, len(zh_v1)), 2),
        "zh_v2_actual_tokens_per_chunk": round(((zh99_index_embed or {}).get("tokens") or 0) / max(1, len(zh_v2)), 2),
        "zh_v2_search_total_chars_ratio_vs_v1": round(zh_v2_stats["total_search_chars"] / max(1, zh_v1_stats["total_search_chars"]), 4),
        "zh_v2_content_total_chars_ratio_vs_v1": round(zh_v2_stats["total_content_chars"] / max(1, zh_v1_stats["total_content_chars"]), 4),
        "beir_kb38_chunks": len(kb38),
        "beir_kb38_avg_chars": kb_stats["content_chars"]["mean"],
        "beir_kb38_search_overhead_chars_mean": kb_stats["search_overhead_chars"]["mean"],
        "beir_v2_rebuild_chunks": len(beir_v2),
        "beir_v2_rebuild_avg_chars": beir_v2_stats["content_chars"]["mean"],
        "zh_rank98_vs_99_top1_changed": summary["zh_retrieval_v1_vs_v2_run98_99"]["top1_changed_cases"],
    }
    (OUT / "chunk_analysis_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("wrote", OUT / "chunk_analysis_summary.json")
    print(json.dumps(summary["key_findings"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
