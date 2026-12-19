# ruff: noqa: RUF002, RUF003
"""评测判分基础规则与纯函数（v3：只负责规则/关键词/单题分数，聚合在 report.py）。"""

from __future__ import annotations

import re
from typing import Any

JUDGE_DIMENSIONS: tuple[str, ...] = (
    "correctness",
    "faithfulness",
    "relevance",
    "instruction_following",
)


def _values(check: dict[str, Any]) -> list[str]:
    raw = check.get("values")
    if not isinstance(raw, list):
        return []
    return [str(v) for v in raw if str(v) != ""]


def _evaluate_one(check: dict[str, Any], answer: str) -> tuple[bool, str]:
    ctype = str(check.get("type") or "")
    ans = answer.strip()
    low = ans.casefold()
    if ctype == "contains_all":
        values = _values(check)
        missing = [v for v in values if v.casefold() not in low]
        return (not missing and bool(values)), f"缺少: {missing}" if missing else "全部命中"
    if ctype == "contains_any":
        values = _values(check)
        hit = [v for v in values if v.casefold() in low]
        return bool(hit), f"命中: {hit[:3]}" if hit else f"未命中任何: {values[:4]}"
    if ctype == "not_contains":
        values = _values(check)
        leaked = [v for v in values if v.casefold() in low]
        return not leaked, f"出现禁止内容: {leaked[:3]}" if leaked else "未出现禁止内容"
    if ctype == "regex":
        pattern = str(check.get("pattern") or "")
        if not pattern:
            return False, "regex 缺少 pattern"
        matched = re.search(pattern, ans, re.I | re.S) is not None
        return matched, "正则命中" if matched else f"正则未命中: {pattern[:80]}"
    if ctype == "regex_not":
        pattern = str(check.get("pattern") or "")
        if not pattern:
            return False, "regex_not 缺少 pattern"
        matched = re.search(pattern, ans, re.I | re.S) is not None
        return (not matched), "未命中禁止正则" if not matched else f"命中禁止正则: {pattern[:80]}"
    if ctype == "starts_with_any":
        values = _values(check)
        ok = any(low.startswith(v.casefold()) for v in values)
        return ok, "前缀符合" if ok else f"开头不符合: {values[:3]}"
    if ctype == "max_chars":
        limit = int(check.get("value") or 0)
        ok = len(ans) <= limit
        return ok, f"长度 {len(ans)}/{limit}"
    if ctype == "no_cjk":
        ok = re.search(r"[\u4e00-\u9fff]", ans) is None
        return ok, "无中文字符" if ok else "回答含中文字符"
    if ctype == "citation_in_bounds":
        # 新增确定性规则：回答中的 [资料N] 必须在提供的引用数量范围内（value=引用总数）
        limit = int(check.get("value") or 0)
        refs = [int(m) for m in re.findall(r"\[资料(\d+)\]", ans)]
        bad = [r for r in refs if r < 1 or (limit and r > limit)]
        if not refs:
            return False, "未找到 [资料N] 引用"
        return (not bad), "引用编号合法" if not bad else f"越界引用: {bad[:5]}"
    if ctype == "must_cite":
        # 新增确定性规则：答案必须包含至少一个 [资料N] 引用
        ok = re.search(r"\[资料\d+\]", ans) is not None
        return ok, "包含引用" if ok else "缺少 [资料N] 引用"
    return False, f"不支持的 check 类型: {ctype}"


def evaluate_checks(checks: list[dict[str, Any]], answer: str) -> tuple[list[dict[str, Any]], float]:
    """执行规则 checks:返回(逐条结果, 通过比例 0-1).无 checks 视为通过(1.0)."""
    results: list[dict[str, Any]] = []
    if not checks:
        return results, 1.0
    passed_count = 0
    for check in checks:
        passed, detail = _evaluate_one(check, answer)
        if passed:
            passed_count += 1
        results.append(
            {
                "type": str(check.get("type") or ""),
                "passed": passed,
                "detail": detail,
            }
        )
    return results, passed_count / len(checks)


def match_retrieval(retrieval_keywords: list[Any] | None, contexts_text: str) -> bool | None:
    """检索关键词诊断（legacy 口径，仅作辅助诊断，不作为主检索指标）."""
    groups = [g for g in (retrieval_keywords or []) if g]
    if not groups:
        return None
    low = contexts_text.casefold()
    for group in groups:
        terms = group if isinstance(group, list) else [group]
        if not any(str(term).casefold() in low for term in terms if str(term) != ""):
            return False
    return True


def compute_case_score(rule_rate: float, judge_avg: float | None, judge_enabled: bool) -> float:
    """RAG/行为题单题分数（规则与裁判分开报告；该 score 仅作该任务内部连续分）。"""
    if not judge_enabled:
        return round(rule_rate, 4)
    judge_part = judge_avg if judge_avg is not None else 0.0
    return round(0.5 * rule_rate + 0.5 * judge_part, 4)
