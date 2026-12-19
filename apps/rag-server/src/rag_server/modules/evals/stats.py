# ruff: noqa: RUF002, RUF003
"""评测统计工具（纯函数）：Wilson 区间、Bootstrap CI、配对比较、分位数。"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from typing import Any


def wilson_interval(successes: int, n: int, *, z: float = 1.96) -> dict[str, float] | None:
    """二项比例的 Wilson 95% 置信区间（不依赖 scipy）。"""
    if n <= 0:
        return None
    p = successes / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    margin = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n) / denom
    return {
        "low": round(max(0.0, center - margin), 4),
        "high": round(min(1.0, center + margin), 4),
    }


def percentile(sorted_values: Sequence[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    rank = max(1, math.ceil(pct / 100.0 * len(sorted_values)))
    return float(sorted_values[min(len(sorted_values), rank) - 1])


def mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def bootstrap_ci(
    values: Sequence[float],
    *,
    stat: Callable[[Sequence[float]], float] = lambda xs: sum(xs) / len(xs),
    confidence: float = 0.95,
    n_boot: int = 1000,
    seed: int = 42,
) -> dict[str, float] | None:
    """Bootstrap 置信区间（固定 seed 可复现；小样本也能给出不确定度）。"""
    vals = [float(v) for v in values if v is not None]
    n = len(vals)
    if n == 0:
        return None
    if n == 1:
        v = round(stat(vals), 4)
        return {"low": v, "high": v}
    rng = random.Random(seed)
    estimates: list[float] = []
    for _ in range(max(100, int(n_boot))):
        sample = [vals[rng.randrange(n)] for _ in range(n)]
        estimates.append(float(stat(sample)))
    estimates.sort()
    alpha = (1.0 - confidence) / 2.0
    lo_idx = max(0, math.floor(alpha * len(estimates)) - 1)
    hi_idx = min(len(estimates) - 1, math.ceil((1.0 - alpha) * len(estimates)) - 1)
    return {
        "low": round(estimates[lo_idx], 4),
        "high": round(estimates[hi_idx], 4),
    }


def paired_bootstrap_delta(
    candidate: Sequence[float],
    baseline: Sequence[float],
    *,
    confidence: float = 0.95,
    n_boot: int = 1000,
    seed: int = 42,
) -> dict[str, Any] | None:
    """同题配对 Bootstrap：返回 candidate-baseline 的 Δ 均值、CI 与双侧置换 p 值近似。"""
    if len(candidate) != len(baseline) or not candidate:
        return None
    diffs = [float(a) - float(b) for a, b in zip(candidate, baseline, strict=True)]
    n = len(diffs)
    rng = random.Random(seed + n)
    boots: list[float] = []
    for _ in range(max(100, int(n_boot))):
        sample = [diffs[rng.randrange(n)] for _ in range(n)]
        boots.append(sum(sample) / n)
    boots.sort()
    alpha = (1.0 - confidence) / 2.0
    lo = boots[max(0, math.floor(alpha * len(boots)) - 1)]
    hi = boots[min(len(boots) - 1, math.ceil((1.0 - alpha) * len(boots)) - 1)]
    observed = sum(diffs) / n
    # 置换检验：随机翻转差值符号统计 |mean| >= |observed|
    extreme = 0
    for _ in range(max(200, int(n_boot))):
        s = sum(d if rng.random() < 0.5 else -d for d in diffs) / n
        if abs(s) >= abs(observed) - 1e-12:
            extreme += 1
    p_value = (extreme + 1) / (max(200, int(n_boot)) + 1)
    return {
        "delta_mean": round(observed, 4),
        "ci95": {"low": round(lo, 4), "high": round(hi, 4)},
        "p_value": round(p_value, 4),
        "significant": bool(p_value < 0.05),
        "n": n,
    }


def pass_at_k_estimate(n: int, c: int, k: int) -> float:
    """n 次独立 trial 中 c 次通过时 pass@k 的无偏估计: 1 - C(n-c,k)/C(n,k)."""
    if n <= 0 or k <= 0 or k > n:
        return 0.0
    if n - c < k:
        return 1.0
    return 1.0 - math.comb(n - c, k) / math.comb(n, k)
