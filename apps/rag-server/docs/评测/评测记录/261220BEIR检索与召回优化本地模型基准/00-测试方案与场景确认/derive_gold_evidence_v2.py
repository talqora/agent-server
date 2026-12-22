#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""261220 BEIR 检索与召回优化本地模型基准 · splitter-v2 gold_evidence 重派生脚本。

为什么需要：
- 原 BEIR 数据集 cases.jsonl 的 gold_evidence 是由 splitter-v1 800/100 字符切分派生的
  （带 chunk_index/context_id=doc#v1_chunk_idx）；对 splitter-v2 的小块/多块切分，
  v1 chunk_index 会错误命中完全不同的块，不能直接用于 EvidenceRecall 等证据级指标。
- 本脚本用冻结参数（B0: parser=document-ir-v2, chunker=splitter-v2, target=500,
  max=800, overlap=50, include_title/include_section_path=true）重建语料 chunks，
  按 quote（whitespace/casefold 归一，同 retrieval_metrics.normalize_text）重新匹配到
  v2 chunks，产出与切分无关的 quote-only 证据金标（doc_id + quote）。

口径与边界：
- 未匹配的 evidence 条目不会当作 0 混入证据指标：输出文件显式记录
  source/matched/unmatched/coverage 与 unmatched 明细；运行器使用本文件覆盖
  gold_evidence 时，evidence 指标分母 = 已匹配证据条目数，未匹配数单独报告。
- 官方 BEIR 300 题、qrels、doc-level gold 不改；本文件是独立派生版本（version/hash 记录）。
- 脚本可复跑：uv run python 00-测试方案与场景确认/derive_gold_evidence_v2.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
from rag_server.modules.evals.retrieval_metrics import normalize_text  # noqa: E402
from rag_server.modules.knowledge.parser import parse_to_document  # noqa: E402
from rag_server.modules.knowledge.splitter import (  # noqa: E402
    StructuredSplitOptions,
    split_document,
)

DATASETS = Path("/Users/jaytu/agent-server/apps/rag-server/eval_datasets/beir-scifact")
SOLVE = Path(__file__).resolve().parent
OUT = SOLVE / "gold_evidence_v2.json"
VERSION = "v2-splitter-500-800-50-20261220"
B0_OPTS = StructuredSplitOptions(
    target_tokens=500,
    max_tokens=800,
    overlap_tokens=50,
    include_title=True,
    include_section_path=True,
)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    corpus: dict[str, dict[str, Any]] = {}
    with (DATASETS / "corpus.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            doc = json.loads(line)
            corpus[str(doc["id"])] = doc
    doc_chunks: dict[str, list[tuple[int, str, str]]] = {}
    for doc_id, doc in corpus.items():
        ir = parse_to_document(
            str(doc.get("text") or "").encode("utf-8"),
            f"{doc_id}.md",
            title=str(doc.get("title") or ""),
        )
        drafts = split_document(ir, B0_OPTS)
        doc_chunks[doc_id] = [
            (int(d.chunk_index), normalize_text(d.content), str(d.content_hash or ""))
            for d in drafts
        ]

    cases_out: dict[str, list[dict[str, Any]]] = {}
    matched_contexts: dict[str, list[dict[str, Any]]] = {}
    unmatched: list[dict[str, Any]] = []
    source_entries = 0
    matched_entries = 0
    cases: list[dict[str, Any]] = []
    with (DATASETS / "cases.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                cases.append(json.loads(line))
    for case in cases:
        key = str(case["case_key"])
        raw_evs = list((case.get("ground_truth") or {}).get("gold_evidence") or [])
        kept: list[dict[str, Any]] = []
        kept_ctx: list[dict[str, Any]] = []
        for ev in raw_evs:
            source_entries += 1
            doc_id = str(ev.get("doc_id") or "")
            quote_raw = str(ev.get("quote") or "")
            quote_norm = normalize_text(quote_raw)
            hit_chunks = [
                (idx, content_hash)
                for idx, content, content_hash in doc_chunks.get(doc_id, [])
                if quote_norm and quote_norm in content
            ]
            if hit_chunks:
                matched_entries += 1
                # 与切分无关的 quote-only 金标（跨 block size 配置稳定匹配）
                kept.append({"doc_id": doc_id, "quote": quote_raw})
                for idx, content_hash in hit_chunks:
                    kept_ctx.append(
                        {
                            "doc_id": doc_id,
                            "quote": quote_raw,
                            "context_id": f"{doc_id}#{idx}",
                            "chunk_index": idx,
                            "content_hash": content_hash,
                        }
                    )
            else:
                unmatched.append(
                    {
                        "case_key": key,
                        "doc_id": doc_id,
                        "quote": quote_raw,
                        "reason": "quote_not_found_in_any_v2_chunk",
                    }
                )
        if kept:
            cases_out[key] = kept
            matched_contexts[key] = kept_ctx

    payload = {
        "version": VERSION,
        "derived_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "source_dataset": {
            "slug": "beir-scifact",
            "version": "1.1",
            "cases_sha256": sha256(DATASETS / "cases.jsonl"),
            "corpus_sha256": sha256(DATASETS / "corpus.jsonl"),
            "qrels_sha256": sha256(DATASETS / "qrels.tsv"),
        },
        "chunk_params": {
            "parser_version": "document-ir-v2",
            "chunker_version": "splitter-v2",
            "chunk_target_tokens": 500,
            "chunk_max_tokens": 800,
            "chunk_overlap_tokens": 50,
            "include_title": True,
            "include_section_path": True,
            "chunk_count": sum(len(v) for v in doc_chunks.values()),
            "docs": len(doc_chunks),
        },
        "source_evidence_entries": source_entries,
        "matched_evidence_entries": matched_entries,
        "unmatched_evidence_entries": len(unmatched),
        "coverage": round(matched_entries / source_entries, 6) if source_entries else 0.0,
        "evidence_policy": (
            "v2 派生证据金标按 (doc_id, quote) 归一匹配 splitter-v2 B0 块；指标匹配用 quote-only，"
            "未匹配条目排除出证据指标分母并在此显式报告，不当作 0 混入"
        ),
        "unmatched": unmatched,
        "cases": cases_out,
        "b0_matched_contexts": matched_contexts,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {
        "version": VERSION,
        "path": str(OUT),
        "sha256": sha256(OUT),
        "source_evidence_entries": source_entries,
        "matched_evidence_entries": matched_entries,
        "unmatched_evidence_entries": len(unmatched),
        "coverage": payload["coverage"],
        "chunk_params": payload["chunk_params"],
    }
    (SOLVE / "gold_evidence_v2_meta.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
