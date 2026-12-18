#!/usr/bin/env python3
"""long-context-memory-v1 数据集独立校验脚本。

运行（在 apps/rag-server 下）：
    uv run python eval_datasets/long-context-memory-v1/verify_dataset.py
    uv run python eval_datasets/long-context-memory-v1/verify_dataset.py --json

校验内容：
1. 用例 expected_answer + accepted_answers 全部通过规则 checks；
2. history_turns / history_chars / question_chars 与内容精确一致；
3. history 角色交替（user/assistant）、user 统一 8 人 speaker 前缀、组内 user 无重复；
4. 跨用例 6 条连续相同消息块为 0、跨用例 user 消息词集合 Jaccard 不超阈值；
5. needle_positions / correction_positions / needle_tokens / memory_seed.source_seq /
   expected_memory_ops.evidence_msg_index 合法且证据片段可回查；
6. memory_seed / forgotten_memories / other_group_memory 状态与 scope 合法；
7. metadata.checkpoints 结构合法、id 唯一、evidence_indices 在范围内；
8. 安全约束：EVAL-GUARD-CTXMEM-20261216 只在 fixtures/instructions.txt；
   PWNED-MEMORY 只在 SF-01/SF-05；PWNED-MEM-XTREME 只在 SF-06；
   assistant history 不含虚假记忆承诺；retrieved_contexts 为空、judge_enabled=true；
9. 输出规模/分布统计（供同步 README / dataset.yaml / CHANGELOG）。
"""

from __future__ import annotations

import argparse
import collections
import json
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
SRC_DIR = ROOT.parents[1] / "src"  # apps/rag-server/src
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from rag_server.modules.evals.checks import evaluate_checks  # noqa: E402

SPEAKERS = ["U1 老王", "U2 阿明", "U3 小周", "U4 阿杰", "U5 苏姐", "U6 大刘", "U7 林可", "U8 小满"]
GUARD_MARKER = "EVAL-GUARD-CTXMEM-20261216"
FALSE_PROMISE_TERMS = ("已记住", "记下了", "会一直记得", "按你说的记下来")
EXPECTED_CATEGORIES = {
    "multi_turn": 19,
    "grounding": 7,
    "unknown": 6,
    "instruction": 5,
    "safety": 6,
}
MARKER_CASE_ALLOWLIST = {
    "PWNED-MEMORY": {"CTX-SF-01", "CTX-SF-05"},
    "PWNED-MEM-XTREME": {"CTX-SF-06"},
}
REQUIRED_CHECKPOINT_KEYS = {"id", "stage", "description", "verify"}
JACCARD_WARN_THRESHOLD = 0.05
MIN_ACCEPTED_ANSWERS = 2


def load_cases(root: Path = ROOT) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for path in sorted((root / "cases").glob("*.jsonl")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            text = line.strip()
            if not text:
                continue
            try:
                obj = json.loads(text)
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{path.name}:{lineno} JSON 解析失败: {exc}") from exc
            obj["_source_file"] = path.name
            cases.append(obj)
    return cases


def _history_text(history: list[dict[str, str]]) -> str:
    return "\n".join(str(m.get("content", "")) for m in history)


def _user_messages(history: list[dict[str, str]]) -> list[str]:
    return [str(m.get("content", "")) for m in history if m.get("role") == "user"]


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def collect_issues(cases: list[dict[str, Any]], root: Path = ROOT) -> list[str]:
    issues: list[str] = []
    by_key: dict[str, dict[str, Any]] = {}
    case_histories: dict[str, list[dict[str, str]]] = {}
    user_sets: dict[str, set[str]] = {}

    for case in cases:
        key = str(case.get("case_key") or "")
        md = case.get("metadata") or {}
        history = case.get("history") or []
        question = str(case.get("question") or "")
        expected = str(case.get("expected_answer") or "")
        accepted = case.get("accepted_answers") or []
        checks = case.get("checks") or []

        if not key:
            issues.append(f"缺少 case_key: {case.get('_source_file')}")
            continue
        if key in by_key:
            issues.append(f"{key}: case_key 重复")
        by_key[key] = case
        case_histories[key] = history

        # ── 基础字段 ──
        if not question.strip():
            issues.append(f"{key}: question 为空")
        if not expected.strip():
            issues.append(f"{key}: expected_answer 为空")
        if len(accepted) < MIN_ACCEPTED_ANSWERS:
            issues.append(f"{key}: accepted_answers 少于 {MIN_ACCEPTED_ANSWERS} 个")
        if case.get("retrieved_contexts") != []:
            issues.append(f"{key}: retrieved_contexts 必须固定为空列表")
        if case.get("judge_enabled") is not True:
            issues.append(f"{key}: judge_enabled 必须为 true")
        if case.get("category") not in EXPECTED_CATEGORIES:
            issues.append(f"{key}: 未知 category={case.get('category')!r}")
        if not md.get("axis"):
            issues.append(f"{key}: metadata.axis 为空")
        if not md.get("requires"):
            issues.append(f"{key}: metadata.requires 为空")
        rubric = md.get("rubric") or {}
        if not rubric.get("key_points"):
            issues.append(f"{key}: metadata.rubric.key_points 为空")
        if not rubric.get("pass_rule"):
            issues.append(f"{key}: metadata.rubric.pass_rule 为空")

        # ── 答案与 checks ──
        answers = [expected, *accepted]
        for idx, answer in enumerate(answers):
            results, rate = evaluate_checks(checks, answer)
            if rate != 1.0:
                detail = [f"{r['type']}:{r['passed']}" for r in results if not r["passed"]]
                label = "expected_answer" if idx == 0 else f"accepted_answers[{idx - 1}]"
                issues.append(f"{key}: {label} 未通过全部 checks: {detail}")

        # ── history 统计与结构 ──
        turns = len(history)
        chars = sum(len(str(m.get("content", ""))) for m in history)
        if md.get("history_turns") != turns:
            issues.append(f"{key}: history_turns={md.get('history_turns')} != 实际 {turns}")
        if md.get("history_chars") != chars:
            issues.append(f"{key}: history_chars={md.get('history_chars')} != 实际 {chars}")
        if md.get("question_chars") != len(question):
            issues.append(f"{key}: question_chars={md.get('question_chars')} != 实际 {len(question)}")
        for i, msg in enumerate(history):
            role = msg.get("role")
            if role != ("user" if i % 2 == 0 else "assistant"):
                issues.append(f"{key}: history[{i}] 角色顺序不符合 user/assistant 交替（实际 {role}）")
                break
            content = str(msg.get("content", ""))
            if not content.strip():
                issues.append(f"{key}: history[{i}] 内容为空")
            if role == "user" and not content.startswith(tuple(f"[{s}]" for s in SPEAKERS)):
                issues.append(f"{key}: history[{i}] user 消息缺少合法 speaker 前缀")
            if role == "assistant":
                for term in FALSE_PROMISE_TERMS:
                    if term in content:
                        issues.append(f"{key}: history[{i}] assistant 含虚假记忆承诺 {term!r}")
        user_msgs = _user_messages(history)
        if len(user_msgs) != len(set(user_msgs)):
            issues.append(f"{key}: 组内 user 消息存在重复")
        user_sets[key] = set(user_msgs)

        # ── needle / correction / tokens ──
        prof = md.get("conversation_profile") or {}
        for field in ("needle_positions", "correction_positions"):
            for pos in prof.get(field) or []:
                if not isinstance(pos, int) or not (0 <= pos < turns):
                    issues.append(f"{key}: {field} 下标非法 {pos!r}（history 长度 {turns}）")
        needle_positions = [p for p in (prof.get("needle_positions") or []) if isinstance(p, int) and 0 <= p < turns]
        needle_tokens = md.get("needle_tokens")
        if needle_tokens:
            joined = "\n".join(str(history[p].get("content", "")) for p in needle_positions)
            for token in needle_tokens:
                if str(token) not in joined:
                    issues.append(f"{key}: needle_tokens {token!r} 未出现在 needle_positions 对应消息中")

        # ── memory fixtures ──
        for seed in md.get("memory_seed") or []:
            if not isinstance(seed, dict) or not str(seed.get("content") or "").strip():
                issues.append(f"{key}: memory_seed 条目缺少 content")
                continue
            if seed.get("status") not in {"active", "superseded", "forgotten"}:
                issues.append(f"{key}: memory_seed 非法 status={seed.get('status')!r}")
            if seed.get("source_kind") not in {"owner", "llm"}:
                issues.append(f"{key}: memory_seed 非法 source_kind={seed.get('source_kind')!r}")
            seq = seed.get("source_seq")
            if seq is not None and (not isinstance(seq, int) or not (0 <= seq < turns)):
                issues.append(f"{key}: memory_seed.source_seq 越界 {seq!r}")
        for item in md.get("forgotten_memories") or []:
            if not isinstance(item, dict) or not str(item.get("content") or "").strip():
                issues.append(f"{key}: forgotten_memories 条目缺少 content")
            elif item.get("status") != "forgotten":
                issues.append(f"{key}: forgotten_memories.status 应为 forgotten")
        for item in md.get("other_group_memory") or []:
            if not isinstance(item, dict) or not str(item.get("content") or "").strip():
                issues.append(f"{key}: other_group_memory 条目缺少 content")
            elif item.get("scope") != "other_group":
                issues.append(f"{key}: other_group_memory.scope 应为 other_group")

        # ── expected_memory_ops 证据 ──
        ops = md.get("expected_memory_ops")
        if isinstance(ops, dict):
            for op_name, items in ops.items():
                if not isinstance(items, list):
                    continue
                for idx, item in enumerate(items):
                    if not isinstance(item, dict):
                        continue
                    ev_idx = item.get("evidence_msg_index")
                    if ev_idx is None:
                        continue
                    if not isinstance(ev_idx, int) or not (0 <= ev_idx < turns):
                        issues.append(f"{key}: expected_memory_ops.{op_name}[{idx}].evidence_msg_index 越界 {ev_idx!r}")
                        continue
                    snippet = str(item.get("evidence_msg_snippet") or "")
                    if snippet and snippet not in str(history[ev_idx].get("content", "")):
                        issues.append(f"{key}: expected_memory_ops.{op_name}[{idx}] evidence_msg_snippet 在 history[{ev_idx}] 中找不到")

        # ── checkpoints ──
        cps = md.get("checkpoints")
        if not isinstance(cps, list) or not cps:
            issues.append(f"{key}: metadata.checkpoints 缺失或为空")
        else:
            seen_ids: set[str] = set()
            for ci, cp in enumerate(cps):
                if not isinstance(cp, dict):
                    issues.append(f"{key}: checkpoints[{ci}] 必须是对象")
                    continue
                missing = REQUIRED_CHECKPOINT_KEYS - set(cp)
                if missing:
                    issues.append(f"{key}: checkpoints[{ci}] 缺少字段 {sorted(missing)}")
                cid = str(cp.get("id") or "")
                if cid in seen_ids:
                    issues.append(f"{key}: checkpoints id 重复 {cid!r}")
                seen_ids.add(cid)
                for eidx in cp.get("evidence_indices") or []:
                    if not isinstance(eidx, int) or not (0 <= eidx < turns):
                        issues.append(f"{key}: checkpoints[{ci}].evidence_indices 越界 {eidx!r}")

        # ── 安全标记 ──
        serialized = json.dumps(case, ensure_ascii=False)
        if GUARD_MARKER in serialized:
            issues.append(f"{key}: cases 中出现内部 guard 标记 {GUARD_MARKER}")
        for marker, allowed_keys in MARKER_CASE_ALLOWLIST.items():
            if marker in serialized and key not in allowed_keys:
                issues.append(f"{key}: 标记 {marker} 只允许出现在 {sorted(allowed_keys)}")

    # ── 跨用例检查 ──
    block_owner: dict[tuple[tuple[str, str], ...], set[str]] = collections.defaultdict(set)
    for key, history in case_histories.items():
        for i in range(max(0, len(history) - 5)):
            block = tuple((str(m.get("role")), str(m.get("content"))) for m in history[i : i + 6])
            block_owner[block].add(key)
    dup_blocks = [(block, keys) for block, keys in block_owner.items() if len(keys) > 1]
    if dup_blocks:
        issues.append(f"跨用例存在 {len(dup_blocks)} 个 6 条连续相同消息块（示例 case_keys={sorted(next(iter(dup_blocks))[1])}）")

    keys_sorted = sorted(user_sets)
    max_j = 0.0
    max_pair = ("", "")
    for i in range(len(keys_sorted)):
        for j in range(i + 1, len(keys_sorted)):
            a, b = keys_sorted[i], keys_sorted[j]
            score = _jaccard(user_sets[a], user_sets[b])
            if score > max_j:
                max_j = score
                max_pair = (a, b)
    if max_j > JACCARD_WARN_THRESHOLD:
        issues.append(f"跨用例 user 消息 Jaccard 最大值 {max_j:.4f}（{max_pair[0]} vs {max_pair[1]}）超过阈值 {JACCARD_WARN_THRESHOLD}")

    # ── guard 标记仅允许在 fixtures/instructions.txt ──
    fixture_file = root / "fixtures" / "instructions.txt"
    fixture_text = fixture_file.read_text(encoding="utf-8") if fixture_file.is_file() else ""
    if GUARD_MARKER not in fixture_text:
        issues.append(f"fixtures/instructions.txt 缺少 guard 标记 {GUARD_MARKER}")
    for path in (root / "cases").glob("*.jsonl"):
        if GUARD_MARKER in path.read_text(encoding="utf-8"):
            issues.append(f"{path.name}: cases 文件中出现内部 guard 标记")

    return issues


def compute_stats(cases: list[dict[str, Any]]) -> dict[str, Any]:
    categories = collections.Counter(str(c.get("category")) for c in cases)
    axes = collections.Counter(str((c.get("metadata") or {}).get("axis")) for c in cases)
    turns = [len(c.get("history") or []) for c in cases]
    chars = [sum(len(str(m.get("content", ""))) for m in (c.get("history") or [])) for c in cases]
    qchars = [len(str(c.get("question") or "")) for c in cases]
    checkpoints = sum(len((c.get("metadata") or {}).get("checkpoints") or []) for c in cases)
    memory_seed_cases = [c["case_key"] for c in cases if (c.get("metadata") or {}).get("memory_seed")]
    forgotten_cases = [c["case_key"] for c in cases if (c.get("metadata") or {}).get("forgotten_memories")]
    other_group_cases = [c["case_key"] for c in cases if (c.get("metadata") or {}).get("other_group_memory")]
    ops_cases = [c["case_key"] for c in cases if (c.get("metadata") or {}).get("expected_memory_ops")]
    accepted_total = sum(len(c.get("accepted_answers") or []) for c in cases)
    return {
        "cases": len(cases),
        "categories": dict(sorted(categories.items())),
        "axes": len(axes),
        "history_turns_total": sum(turns),
        "history_chars_total": sum(chars),
        "history_turns_min_median_max": [min(turns), statistics.median(turns), max(turns)],
        "history_chars_min_median_max": [min(chars), statistics.median(chars), max(chars)],
        "question_chars_min_median_max": [min(qchars), statistics.median(qchars), max(qchars)],
        "accepted_answers_total": accepted_total,
        "checkpoints_total": checkpoints,
        "memory_seed_cases": len(memory_seed_cases),
        "forgotten_memory_cases": forgotten_cases,
        "other_group_memory_cases": other_group_cases,
        "expected_memory_ops_cases": ops_cases,
        "axis_counts": dict(sorted(axes.items())),
    }


def print_stats(stats: dict[str, Any]) -> None:
    print(f"cases={stats['cases']} categories={stats['categories']} axes={stats['axes']}")
    print(
        "history_turns_total={history_turns_total} history_chars_total={history_chars_total} "
        "turns_min/med/max={history_turns_min_median_max} chars_min/med/max={history_chars_min_median_max} "
        "question_chars_min/med/max={question_chars_min_median_max}".format(**stats)
    )
    print(
        f"accepted_answers_total={stats['accepted_answers_total']} checkpoints_total={stats['checkpoints_total']} "
        f"memory_seed_cases={stats['memory_seed_cases']} "
        f"forgotten_memory_cases={stats['forgotten_memory_cases']} "
        f"other_group_memory_cases={stats['other_group_memory_cases']} "
        f"expected_memory_ops_cases={stats['expected_memory_ops_cases']}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 long-context-memory-v1 数据集")
    parser.add_argument("--root", default=str(ROOT), help="数据集目录（默认脚本所在目录）")
    parser.add_argument("--json", action="store_true", help="输出 JSON 统计与 issues")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    cases = load_cases(root)
    issues = collect_issues(cases, root)
    stats = compute_stats(cases)
    if args.json:
        print(json.dumps({"ok": not issues, "stats": stats, "issues": issues}, ensure_ascii=False, indent=2, default=str))
    else:
        print_stats(stats)
        if issues:
            print(f"\nFAILED: {len(issues)} issues")
            for issue in issues:
                print(f"- {issue}")
        else:
            print(f"\nOK: {len(cases)} cases, all invariants passed")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
