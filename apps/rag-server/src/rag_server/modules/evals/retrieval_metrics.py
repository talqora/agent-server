"""RAG 检索评测指标(纯函数,不碰 IO).

口径对齐主流检索/RAG 评测:
- Recall@k / Precision@k / Hit@k / MRR / nDCG@k (BEIR/MTEB 风格,依赖 gold doc IDs/qrels)
- context_precision / context_recall (retrieved contexts 与 reference_contexts/gold IDs 的覆盖情况)
- 关键词命中(match_retrieval)保留为兼容诊断,不再作为主检索指标.

稳定 ID 约定:
- retrieved/reference context 优先用 doc_id 做文档级相关性匹配; 还可用 context_id(如 doc#chunk) 或正文哈希;
- 同一 retrieved context 的多个别名( doc_id/context_id/text_hash )任一命中 gold 即视为相关;
- 无 gold/reference 时不产出伪造数字,返回 applicable=False.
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
    for item in reference_contexts or []:
        if not isinstance(item, dict):
            continue
        keys = context_keys(item)
        if keys:
            units.append(
                {
                    "keys": set(keys),
                    "primary": keys[0],
                    "text": normalize_text(str(item.get("content") or "")),
                }
            )
    return units


def _build_gold_map(
    relevant_doc_ids: list[str] | None,
    relevant_doc_scores: dict[str, float] | None,
    reference_contexts: list[Any] | None,
) -> dict[str, float]:
    gold: dict[str, float] = {}
    for doc_id, score in (relevant_doc_scores or {}).items():
        doc_key = str(doc_id).strip()
        if doc_key and float(score) > 0:
            gold[f"doc:{doc_key}"] = float(score)
    for doc_id in relevant_doc_ids or []:
        doc_key = str(doc_id).strip()
        if doc_key:
            gold.setdefault(f"doc:{doc_key}", 1.0)
    if not gold:
        # 无显式 doc 级 gold 时,从 reference_contexts 派生(每引用上下文取首选键去重)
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


def _context_matches_units(
    context: dict[str, Any],
    units: list[dict[str, Any]],
) -> set[int]:
    """返回该 retrieved context 命中的 reference unit 下标集合."""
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


def compute_retrieval_metrics(
    *,
    retrieved_contexts: list[Any] | None,
    relevant_doc_ids: list[str] | None = None,
    relevant_doc_scores: dict[str, float] | None = None,
    reference_contexts: list[Any] | None = None,
    k_values: list[int] | tuple[int, ...] = DEFAULT_K_VALUES,
) -> dict[str, Any]:
    """计算单题检索指标.

    返回结构(数值保留 4 位小数):
    {
      "applicable": bool, "k_values": [1,3,5,10], "gold_count": int, "retrieved_count": int,
      "recall": {"1": ..}, "precision": {"1": ..}, "hit": {"1": ..}, "ndcg": {"1": ..},
      "mrr": float|None, "context_precision": float|None, "context_recall": float|None
    }
    """
    ks = sorted({int(k) for k in k_values if int(k) > 0}) or list(DEFAULT_K_VALUES)
    contexts = [c for c in (retrieved_contexts or []) if isinstance(c, dict)]
    gold = _build_gold_map(relevant_doc_ids, relevant_doc_scores, reference_contexts)
    ref_units = _reference_units(reference_contexts)

    if not gold and not ref_units:
        return {
            "applicable": False,
            "k_values": ks,
            "gold_count": 0,
            "retrieved_count": len(contexts),
            "recall": {},
            "precision": {},
            "hit": {},
            "ndcg": {},
            "mrr": None,
            "context_precision": None,
            "context_recall": None,
        }

    # 按主键去重并保留排序; 相关性判断用所有别名命中 gold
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

    gold_grades = sorted(gold.values(), reverse=True)
    result: dict[str, Any] = {
        "applicable": True,
        "k_values": ks,
        "gold_count": len(gold),
        "retrieved_count": len(contexts),
        "recall": {},
        "precision": {},
        "hit": {},
        "ndcg": {},
        "mrr": None,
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
            result["ndcg"][str(k)] = round(_dcg(gains) / ideal, 4) if ideal > 0 else 0.0

    if ref_units:
        matched_retrieved = 0
        matched_refs: set[int] = set()
        for ctx in contexts:
            ctx_hits = _context_matches_units(ctx, ref_units)
            if ctx_hits:
                matched_retrieved += 1
                matched_refs.update(ctx_hits)
        result["context_precision"] = (
            round(matched_retrieved / len(contexts), 4) if contexts else 0.0
        )
        result["context_recall"] = round(len(matched_refs) / len(ref_units), 4)
    elif gold:
        # 没有 reference_contexts 时,用 gold doc 覆盖视作 context precision/recall
        hits = sum(1 for _, grade in ranked if grade > 0)
        result["context_precision"] = round(hits / len(contexts), 4) if contexts else 0.0
        result["context_recall"] = round(min(1.0, hits / len(gold)), 4) if gold else 0.0

    return result


def aggregate_retrieval_metrics(
    results: list[dict[str, Any]],
    *,
    k_values: list[int] | tuple[int, ...] | None = None,
    pass_k: int | None = None,
) -> dict[str, Any]:
    """聚合 run 内所有适用行的检索指标; 无适用行时返回 count=0 的结构."""
    applicable: list[dict[str, Any]] = []
    for row in results:
        metrics = row.get("metrics") or {}
        rm = metrics.get("retrieval_metrics")
        if isinstance(rm, dict) and rm.get("applicable"):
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
        "pass_k": int(pass_k) if pass_k else None,
        "recall": {},
        "precision": {},
        "hit": {},
        "ndcg": {},
        "mrr": None,
        "context_precision": None,
        "context_recall": None,
    }
    if not applicable:
        return base

    def _mean(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 4) if values else None

    for metric in ("recall", "precision", "hit", "ndcg"):
        for k in ks:
            if metric == "hit":
                # hit 存的是 bool, 转成 0/1 均值
                hit_vals = [
                    1.0 if rm.get("hit", {}).get(str(k)) else 0.0
                    for rm in applicable
                    if isinstance(rm.get("hit"), dict) and str(k) in rm.get("hit", {})
                ]
                base[metric][str(k)] = _mean(hit_vals)
            else:
                vals = [
                    float(rm.get(metric, {}).get(str(k)))
                    for rm in applicable
                    if isinstance(rm.get(metric), dict) and str(k) in rm.get(metric, {})
                ]
                base[metric][str(k)] = _mean(vals)
    base["mrr"] = _mean(
        [float(rm["mrr"]) for rm in applicable if isinstance(rm.get("mrr"), (int, float))]
    )
    base["context_precision"] = _mean(
        [
            float(rm["context_precision"])
            for rm in applicable
            if isinstance(rm.get("context_precision"), (int, float))
        ]
    )
    base["context_recall"] = _mean(
        [
            float(rm["context_recall"])
            for rm in applicable
            if isinstance(rm.get("context_recall"), (int, float))
        ]
    )
    return base
