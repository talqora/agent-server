"""召回后处理与预算打包(261219 优化方向 06/11)。

【RAG-360】对已完成授权过滤/精排的候选做去重、文档聚合、MMR 与预算打包,并只从保留块生成引用。
【执行流程】按入参顺序遍历候选 → 同 chunk_id/同文档重复正文去重 → 每文档最多保留
max_chunks_per_doc 个 → 可选 MMR 多样性选槽 → 按字符预算逐块装入(超预算丢弃并记原因) →
最后只为 kept 块生成 citations 并校验 citation_bounds_ok。
【潜在问题/优化方向】预算按字符估算而非真实 tokenizer,且单块超长时依赖上层格式化截断;
后续可在 3000 字预算上按 token 计并加入标题/章节开销的精确估算。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

_WS_RE = re.compile(r"\s+")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


@dataclass(frozen=True)
class PackerOptions:
    """后处理/打包参数(默认不改变旧行为:不去重限制、不预算)。"""

    dedup_enabled: bool = True
    max_chunks_per_doc: int = 0  # 0=不限制;1=每文档最多 1 个 chunk
    mmr_enabled: bool = False
    mmr_lambda: float = 0.7
    budget_max_chars: int = 0  # 0=不做字符预算
    per_doc_max_chars: int = 1200
    min_chunk_chars: int = 60
    citation_excerpt_chars: int = 240

    def to_spec(self) -> dict[str, Any]:
        return {
            "dedup_enabled": bool(self.dedup_enabled),
            "max_chunks_per_doc": int(self.max_chunks_per_doc),
            "mmr_enabled": bool(self.mmr_enabled),
            "mmr_lambda": float(self.mmr_lambda),
            "budget_max_chars": int(self.budget_max_chars),
            "per_doc_max_chars": int(self.per_doc_max_chars),
        }


@dataclass
class PackedResult:
    chunks: list[Any] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def citation_bounds_ok(self) -> bool:
        return bool(self.stats.get("citation_bounds_ok"))

    def to_trace(self) -> dict[str, Any]:
        return {
            **dict(self.stats),
            "kept_chunk_ids": [int(getattr(c, "chunk_id", 0) or 0) for c in self.chunks],
            "citation_ids": [int(c.get("chunk_id") or 0) for c in self.citations],
        }


def _tokens(text: str) -> set[str]:
    low = str(text or "").lower()
    out: set[str] = set()
    for m in _ASCII_TOKEN_RE.findall(low):
        if len(m) >= 2:
            out.add(m)
    for run in _CJK_RUN_RE.findall(low):
        if len(run) >= 2:
            out.update(run[i : i + 2] for i in range(len(run) - 1))
        else:
            out.add(run)
    return out


def _doc_key(chunk: Any) -> tuple[Any, ...]:
    doc_id = str(getattr(chunk, "doc_id", "") or "")
    kb_id = int(getattr(chunk, "kb_id", 0) or 0)
    source_type = str(getattr(chunk, "source_type", "") or "")
    source_id = int(getattr(chunk, "source_id", 0) or 0)
    if doc_id:
        return ("doc", doc_id)
    return ("source", kb_id, source_type, source_id)


def _content_hash(content: str) -> str:
    return hashlib.sha1(_WS_RE.sub(" ", content.strip()).encode("utf-8")).hexdigest()[:16]


def pack_chunks(chunks: Sequence[Any], options: PackerOptions | None = None) -> PackedResult:
    """执行去重/文档聚合/可选 MMR/预算打包,并产出仅对应保留块的 citations。"""
    opts = options or PackerOptions()
    input_count = len(chunks)
    dropped: list[dict[str, Any]] = []
    stats: dict[str, Any] = {
        "input_count": input_count,
        "dedup_dropped": 0,
        "duplicate_chunk_id_dropped": 0,
        "duplicate_content_dropped": 0,
        "doc_cap_dropped": 0,
        "budget_dropped": 0,
        "budget_max_chars_dropped": 0,
        "per_doc_budget_dropped": 0,
        "mmr_reordered": False,
        "kept_count": 0,
        "docs_covered": 0,
        "citation_bounds_ok": False,
        "dedup_enabled": bool(opts.dedup_enabled),
        "max_chunks_per_doc": int(opts.max_chunks_per_doc or 0),
        "mmr_enabled": bool(opts.mmr_enabled),
        "mmr_lambda": float(opts.mmr_lambda),
        "budget_max_chars": int(opts.budget_max_chars or 0),
        "per_doc_max_chars": int(opts.per_doc_max_chars or 0),
    }
    # 1) 去重:同 chunk_id 或同文档内相同正文只保留一次
    seen_ids: set[int] = set()
    seen_hashes: set[tuple[Any, ...]] = set()
    deduped: list[Any] = []
    for chunk in chunks:
        cid = int(getattr(chunk, "chunk_id", 0) or 0)
        dk = _doc_key(chunk)
        ch = _content_hash(str(getattr(chunk, "content", "") or ""))
        if cid and cid in seen_ids:
            stats["dedup_dropped"] += 1
            stats["duplicate_chunk_id_dropped"] += 1
            dropped.append({"chunk_id": cid, "reason": "duplicate_chunk_id"})
            continue
        if opts.dedup_enabled and (dk, ch) in seen_hashes:
            stats["dedup_dropped"] += 1
            stats["duplicate_content_dropped"] += 1
            dropped.append({"chunk_id": cid, "reason": "duplicate_content"})
            continue
        if cid:
            seen_ids.add(cid)
        seen_hashes.add((dk, ch))
        deduped.append(chunk)

    # 2) 每文档最多 N 个 chunk(保留原顺序中分数更高的靠前块,因输入已按相关性排序)
    cap = max(0, int(opts.max_chunks_per_doc or 0))
    per_doc: dict[tuple[Any, ...], int] = {}
    capped: list[Any] = []
    for chunk in deduped:
        dk = _doc_key(chunk)
        count = per_doc.get(dk, 0)
        if cap > 0 and count >= cap:
            stats["doc_cap_dropped"] += 1
            dropped.append(
                {"chunk_id": int(getattr(chunk, "chunk_id", 0) or 0), "reason": "max_chunks_per_doc"}
            )
            continue
        per_doc[dk] = count + 1
        capped.append(chunk)

    # 3) 可选 MMR 多样性重排(按 token Jaccard 去冗余;默认关闭)
    if opts.mmr_enabled and len(capped) > 1:
        stats["mmr_reordered"] = True
        remaining = list(capped)
        selected: list[Any] = []
        lam = float(opts.mmr_lambda)
        scores = [float(getattr(c, "score", 0.0) or 0.0) for c in remaining]
        max_score = max(scores) if scores else 1.0
        max_score = max_score if abs(max_score) > 1e-9 else 1.0
        token_sets = {id(c): _tokens(str(getattr(c, "content", "") or "")) for c in remaining}
        while remaining:
            if not selected:
                pick_idx = 0
            else:
                selected_tokens: set[str] = set()
                for c in selected:
                    selected_tokens |= token_sets.get(id(c), set())
                best_idx = 0
                best_val = float("-inf")
                for i, cand in enumerate(remaining):
                    rel = float(getattr(cand, "score", 0.0) or 0.0) / max_score
                    ct = token_sets.get(id(cand), set())
                    sim = (
                        len(ct & selected_tokens) / len(ct | selected_tokens)
                        if (ct | selected_tokens)
                        else 0.0
                    )
                    val = lam * rel - (1.0 - lam) * sim
                    if val > best_val:
                        best_val = val
                        best_idx = i
                pick_idx = best_idx
            selected.append(remaining.pop(pick_idx))
        capped = selected

    # 4) 字符预算打包:按顺序装入,超预算记 dropped_by_budget(第一块总会保留)
    kept: list[Any] = []
    if opts.budget_max_chars and opts.budget_max_chars > 0:
        used = 0
        doc_chars: dict[tuple[Any, ...], int] = {}
        for chunk in capped:
            content = str(getattr(chunk, "content", "") or "").strip()
            title = str(getattr(chunk, "title", "") or "").strip()[:60]
            piece_len = len(content) + len(title) + 40
            dk = _doc_key(chunk)
            if kept and used + piece_len > opts.budget_max_chars:
                stats["budget_dropped"] += 1
                stats["budget_max_chars_dropped"] += 1
                dropped.append(
                    {
                        "chunk_id": int(getattr(chunk, "chunk_id", 0) or 0),
                        "reason": "budget_max_chars",
                    }
                )
                continue
            if kept and opts.per_doc_max_chars > 0 and doc_chars.get(dk, 0) >= opts.per_doc_max_chars:
                stats["budget_dropped"] += 1
                stats["per_doc_budget_dropped"] += 1
                dropped.append(
                    {
                        "chunk_id": int(getattr(chunk, "chunk_id", 0) or 0),
                        "reason": "per_doc_budget",
                    }
                )
                continue
            kept.append(chunk)
            used += piece_len
            doc_chars[dk] = doc_chars.get(dk, 0) + len(content)
    else:
        kept = capped

    # 5) citations 仅来自 kept(稳定编号 1..N)
    citations: list[dict[str, Any]] = []
    for idx, chunk in enumerate(kept, start=1):
        content = str(getattr(chunk, "content", "") or "").strip()
        citations.append(
            {
                "index": idx,
                "chunk_id": int(getattr(chunk, "chunk_id", 0) or 0),
                "kb_id": int(getattr(chunk, "kb_id", 0) or 0),
                "kb_name": str(getattr(chunk, "kb_name", "") or ""),
                "title": str(getattr(chunk, "title", "") or ""),
                "score": float(getattr(chunk, "score", 0.0) or 0.0),
                "excerpt": content[: opts.citation_excerpt_chars],
            }
        )
    kept_ids = {int(getattr(c, "chunk_id", 0) or 0) for c in kept if getattr(c, "chunk_id", None)}
    citation_ids = {int(c["chunk_id"]) for c in citations if c.get("chunk_id")}
    bounds_ok = citation_ids <= kept_ids and len(citations) == len(kept)
    stats.update(
        {
            "kept_count": len(kept),
            "docs_covered": len({_doc_key(c) for c in kept}),
            "citation_bounds_ok": bounds_ok,
            "dropped_count": len(dropped),
        }
    )
    return PackedResult(chunks=kept, citations=citations, dropped=dropped, stats=stats)
