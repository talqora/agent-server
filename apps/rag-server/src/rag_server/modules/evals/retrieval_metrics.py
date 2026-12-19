# ruff: noqa: RUF002, RUF003
"""评测 v3 检索/证据/上下文指标（纯函数，不碰 IO）。

口径约定（与 docs/design/evaluation/检索与召回链路评测架构目标设计.md §5.1 对齐）：
- 仅当 retrieval_applicable=true 且 context_source == "retrieved" 时产出检索指标；
  fixed/harness 上下文一律返回 applicable=false，不伪造数字；
- doc 级指标：按 doc_id（缺失时回落 context_id / 正文 hash）去重后计算 Recall/Hit/Precision/nDCG/MRR/MAP/full_recall；
- evidence 级指标：依赖数据集提供 gold_evidence（doc_id + 可选 chunk_index/context_id/quote）；
  无 gold_evidence 时 evidence_applicable=false；
- context 级指标：只在有 reference_contexts 时计算（context_precision/recall），不再用 gold doc 覆盖冒充；
- Precision@k 分母固定为 k；context_precision 分母为去重后的 returned contexts 数。
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any

DEFAULT_K_VALUES: tuple[int, ...] = (1, 3, 5, 10)
_SPACE_RE = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    return _SPACE_RE.sub(" ", (text or "").strip().casefold())


def text_hash(text: str) -> str:
    normalized = normalize_text(text)
    if not normalized:
        return ""
    return "text:" + hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:16]


def context_keys(context: dict[str, Any]) -> list[str]:
    """返回一条 context 可用于匹配的别名列表(按优先级)."""
    keys: list[str] = []
    doc_id = str(context.get("doc_id") or "").strip()
    context_id = str(context.get("context_id") or "").strip()
    if doc_id:
        keys.append(f"doc:{doc_id}")
    if context_id:
        keys.append(f"ctx:{context_id}")
    content = str(context.get("content") or "").strip()
    if content:
        keys.append(text_hash(content))
    return keys


def _primary_key(context: dict[str, Any]) -> str:
    keys = context_keys(context)
    return keys[0] if keys else ""


def _reference_units(reference_contexts: list[Any] | None) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in reference_contexts or []:
        if not isinstance(item, dict):
            continue
        keys = context_keys(item)
        if not keys:
            continue
        primary = keys[0]
        if primary in seen:
            continue
        seen.add(primary)
        units.append(
            {
                "keys": set(keys),
                "primary": primary,
                "text": normalize_text(str(item.get("content") or "")),
            }
        )
    return units


def _build_gold_map(
    relevant_doc_ids: list[str] | None,
    relevant_doc_scores: dict[str, float] | None,
    reference_contexts: list[Any] | None,
    gold_docs: list[dict[str, Any]] | None = None,
) -> dict[str, float]:
    gold: dict[str, float] = {}
    for entry in gold_docs or []:
        doc_id = str(entry.get("doc_id") or "").strip()
        if doc_id:
            gold[f"doc:{doc_id}"] = max(gold.get(f"doc:{doc_id}", 0.0), float(entry.get("grade", 1.0)))
    for doc_id, score in (relevant_doc_scores or {}).items():
        doc_key = str(doc_id).strip()
        if doc_key and float(score) > 0:
            gold[f"doc:{doc_key}"] = max(gold.get(f"doc:{doc_key}", 0.0), float(score))
    for doc_id in relevant_doc_ids or []:
        doc_key = str(doc_id).strip()
        if doc_key:
            gold.setdefault(f"doc:{doc_key}", 1.0)
    if not gold:
        # 无显式 doc 级 gold 时从 reference_contexts 派生（仅用于无 gold 但有 reference 的数据集）
        for unit in _reference_units(reference_contexts):
            primary = str(unit["primary"])
            if primary:
                gold.setdefault(primary, 1.0)
    return gold


def _dcg(gains: list[float]) -> float:
    total = 0.0
    for idx, rel in enumerate(gains, start=1):
        if rel <= 0:
            continue
        total += (2.0**rel - 1.0) / math.log2(idx + 1)
    return total


def _context_matches_units(context: dict[str, Any], units: list[dict[str, Any]]) -> set[int]:
    keys = set(context_keys(context))
    norm = normalize_text(str(context.get("content") or ""))
    matched: set[int] = set()
    for idx, unit in enumerate(units):
        if keys & unit["keys"]:
            matched.add(idx)
            continue
        ref_text = unit["text"]
        if norm and ref_text and (norm == ref_text or (len(ref_text) >= 12 and ref_text in norm)):
            matched.add(idx)
    return matched


def _match_evidence(context: dict[str, Any], gold_evidence: list[dict[str, Any]]) -> set[int]:
    """返回该 retrieved context 命中的 gold evidence 下标集合。"""
    doc_id = str(context.get("doc_id") or "").strip()
    chunk_index = context.get("chunk_index")
    context_id = str(context.get("context_id") or "").strip()
    content = str(context.get("content") or "")
    norm_content = normalize_text(content)
    matched: set[int] = set()
    for idx, ev in enumerate(gold_evidence):
        ev_doc = str(ev.get("doc_id") or "").strip()
        if not ev_doc or ev_doc != doc_id:
            continue
        matched_any_key = False
        has_specific = False
        if ev.get("context_id"):
            has_specific = True
            if str(ev["context_id"]) == context_id:
                matched_any_key = True
        if ev.get("chunk_index") is not None:
            has_specific = True
            try:
                if chunk_index is not None and int(ev["chunk_index"]) == int(chunk_index):
                    matched_any_key = True
            except (TypeError, ValueError):
                pass
        if ev.get("chunk_id") is not None:
            has_specific = True
            if context.get("chunk_id") is not None and str(ev["chunk_id"]) == str(context.get("chunk_id")):
                matched_any_key = True
        if ev.get("quote"):
            has_specific = True
            quote = normalize_text(str(ev["quote"]))
            if quote and quote in norm_content:
                matched_any_key = True
        if not has_specific:
            matched_any_key = True
        if matched_any_key:
            matched.add(idx)
    return matched


def compute_retrieval_metrics(
    *,
    retrieved_contexts: list[Any] | None,
    relevant_doc_ids: list[str] | None = None,
    relevant_doc_scores: dict[str, float] | None = None,
    reference_contexts: list[Any] | None = None,
    gold_docs: list[dict[str, Any]] | None = None,
    gold_evidence: list[dict[str, Any]] | None = None,
    k_values: list[int] | tuple[int, ...] = DEFAULT_K_VALUES,
    retrieval_applicable: bool = True,
    context_source: str = "retrieved",
) -> dict[str, Any]:
    """计算单题检索指标；固定/ harness 上下文返回 applicable=False。"""
    ks = sorted({int(k) for k in k_values if int(k) > 0}) or list(DEFAULT_K_VALUES)
    contexts = [c for c in (retrieved_contexts or []) if isinstance(c, dict)]
    if not retrieval_applicable or context_source != "retrieved":
        return {
            "applicable": False,
            "reason": "not_retrieval_context" if retrieval_applicable is False else "context_not_retrieved",
            "context_source": context_source,
            "k_values": ks,
            "doc_metrics_applicable": False,
            "evidence_metrics_applicable": False,
            "gold_count": 0,
            "evidence_gold_count": len(gold_evidence or []),
            "retrieved_count": len(contexts),
            "recall": {},
            "precision": {},
            "hit": {},
            "ndcg": {},
            "full_recall": {},
            "mrr": None,
            "map": None,
            "evidence_recall": {},
            "evidence_precision": {},
            "context_precision": None,
            "context_recall": None,
        }

    gold = _build_gold_map(relevant_doc_ids, relevant_doc_scores, reference_contexts, gold_docs)
    ref_units = _reference_units(reference_contexts)
    evidence_gold = [e for e in (gold_evidence or []) if isinstance(e, dict) and e.get("doc_id")]
    evidence_applicable = bool(evidence_gold)

    if not gold and not evidence_applicable and not ref_units:
        return {
            "applicable": False,
            "reason": "no_gold",
            "context_source": context_source,
            "k_values": ks,
            "doc_metrics_applicable": False,
            "evidence_metrics_applicable": False,
            "gold_count": 0,
            "evidence_gold_count": 0,
            "retrieved_count": len(contexts),
            "recall": {},
            "precision": {},
            "hit": {},
            "ndcg": {},
            "full_recall": {},
            "mrr": None,
            "map": None,
            "evidence_recall": {},
            "evidence_precision": {},
            "context_precision": None,
            "context_recall": None,
        }

    # 去重保序（用于 doc 级指标与 context precision/recall）
    seen: set[str] = set()
    ranked: list[tuple[dict[str, Any], float]] = []
    for ctx in contexts:
        primary = _primary_key(ctx)
        if not primary or primary in seen:
            continue
        seen.add(primary)
        aliases = set(context_keys(ctx))
        matched_grades = [gold[k] for k in aliases if k in gold]
        grade = max(matched_grades) if matched_grades else 0.0
        ranked.append((ctx, grade))

    result: dict[str, Any] = {
        "applicable": bool(gold or evidence_applicable or ref_units),
        "context_source": context_source,
        "k_values": ks,
        "doc_metrics_applicable": bool(gold),
        "evidence_metrics_applicable": evidence_applicable,
        "gold_count": len(gold),
        "evidence_gold_count": len(evidence_gold),
        "retrieved_count": len(contexts),
        "unique_retrieved_count": len(ranked),
        "recall": {},
        "precision": {},
        "hit": {},
        "ndcg": {},
        "full_recall": {},
        "mrr": None,
        "map": None,
        "evidence_recall": {},
        "evidence_precision": {},
        "context_precision": None,
        "context_recall": None,
    }

    if gold:
        first_relevant_rank: int | None = None
        for rank, (_, grade) in enumerate(ranked, start=1):
            if grade > 0:
                first_relevant_rank = rank
                break
        result["mrr"] = (
            round(1.0 / first_relevant_rank, 4) if first_relevant_rank is not None else 0.0
        )
        # MAP@len(ranked)（截断到 max k，常规 MAP 用全部返回；此处固定用 max(ks) 避免随 k 变化）
        max_k = max(ks)
        ap_sum = 0.0
        rel_so_far = 0
        for rank, (_, grade) in enumerate(ranked[:max_k], start=1):
            if grade > 0:
                rel_so_far += 1
                ap_sum += rel_so_far / rank
        denom_map = min(len(gold), max_k)
        result["map"] = round(ap_sum / denom_map, 4) if denom_map else 0.0

        gold_grades = sorted(gold.values(), reverse=True)
        for k in ks:
            top = ranked[:k]
            hits = sum(1 for _, grade in top if grade > 0)
            gains = [grade for _, grade in top]
            ideal = _dcg(gold_grades[:k])
            result["recall"][str(k)] = (
                round(min(1.0, hits / len(gold)), 4) if gold else 0.0
            )
            result["precision"][str(k)] = round(hits / k, 4)
            result["hit"][str(k)] = hits > 0
            result["full_recall"][str(k)] = hits >= len(gold) if gold else False
            result["ndcg"][str(k)] = round(_dcg(gains) / ideal, 4) if ideal > 0 else 0.0

    if evidence_applicable:
        max_k = max(ks)
        raw_top = contexts[:max_k]
        for k in ks:
            top_ctx = raw_top[:k]
            matched_evidence_ids: set[int] = set()
            matched_ctx_count = 0
            for ctx in top_ctx:
                hit_ids = _match_evidence(ctx, evidence_gold)
                if hit_ids:
                    matched_ctx_count += 1
                    matched_evidence_ids.update(hit_ids)
            result["evidence_recall"][str(k)] = round(
                len(matched_evidence_ids) / len(evidence_gold), 4
            )
            result["evidence_precision"][str(k)] = round(matched_ctx_count / k, 4)

    if ref_units:
        retrieved_unique = [ctx for ctx, _ in ranked]
        matched_retrieved = 0
        matched_refs: set[int] = set()
        for ctx in retrieved_unique:
            ctx_hits = _context_matches_units(ctx, ref_units)
            if ctx_hits:
                matched_retrieved += 1
                matched_refs.update(ctx_hits)
        result["context_precision"] = (
            round(matched_retrieved / len(retrieved_unique), 4) if retrieved_unique else 0.0
        )
        result["context_recall"] = round(len(matched_refs) / len(ref_units), 4)

    return result


def metric_value(metrics: dict[str, Any], metric_name: str) -> float | None:
    """按名字读取指标值，如 hit@10 / ndcg@10 / recall@10 / mrr / map / evidence_recall@10。"""
    if not metrics or not metrics.get("applicable"):
        return None
    name = str(metric_name or "").strip()
    if not name:
        return None
    if "@" in name:
        base, _, k = name.partition("@")
        bucket = metrics.get(base)
        if isinstance(bucket, dict):
            value = bucket.get(str(k))
            return float(value) if isinstance(value, (int, float)) else None
        return None
    value = metrics.get(name)
    return float(value) if isinstance(value, (int, float)) else None


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def aggregate_retrieval_metrics(
    results: list[dict[str, Any]],
    *,
    k_values: list[int] | tuple[int, ...] | None = None,
    retrieval_cutoff: int | None = None,
) -> dict[str, Any]:
    """聚合检索指标；只统计 applicable=true 且 context_source=retrieved 的行。"""
    applicable: list[dict[str, Any]] = []
    for row in results:
        metrics = row.get("metrics") or {}
        rm = metrics.get("retrieval_metrics")
        if not isinstance(rm, dict) or not rm.get("applicable"):
            continue
        if rm.get("context_source", "retrieved") != "retrieved":
            continue
        applicable.append(rm)

    ks = sorted(
        {int(k) for k in (k_values or []) if int(k) > 0}
        or {
            int(k)
            for rm in applicable
            for k in (rm.get("k_values") or [])
            if int(k) > 0
        }
        or list(DEFAULT_K_VALUES)
    )
    base: dict[str, Any] = {
        "count": len(applicable),
        "total_trials": len(results),
        "k_values": ks,
        "retrieval_cutoff": int(retrieval_cutoff) if retrieval_cutoff else None,
        "recall": {},
        "precision": {},
        "hit": {},
        "ndcg": {},
        "full_recall": {},
        "mrr": None,
        "map": None,
        "evidence_recall": {},
        "evidence_precision": {},
        "context_precision": None,
        "context_recall": None,
        "doc_metrics_count": sum(1 for rm in applicable if rm.get("doc_metrics_applicable")),
        "evidence_metrics_count": sum(
            1 for rm in applicable if rm.get("evidence_metrics_applicable")
        ),
    }
    if not applicable:
        return base
    for metric in ("recall", "precision", "hit", "ndcg", "full_recall", "evidence_recall", "evidence_precision"):
        for k in ks:
            vals: list[float] = []
            for rm in applicable:
                bucket = rm.get(metric)
                if not isinstance(bucket, dict) or str(k) not in bucket:
                    continue
                raw = bucket.get(str(k))
                if raw is True:
                    vals.append(1.0)
                elif raw is False:
                    vals.append(0.0)
                else:
                    vals.append(float(raw or 0.0))
            if vals:
                base[metric][str(k)] = _mean(vals)
    for metric in ("mrr", "map", "context_precision", "context_recall"):
        vals = [float(rm[metric]) for rm in applicable if isinstance(rm.get(metric), (int, float))]
        base[metric] = _mean(vals)
    return base
