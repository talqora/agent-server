#!/usr/bin/env python3
"""逐题审计“历史事实 → 存储/压缩（摘要树/摘要/分块/群记忆）→ Agent 实际召回证据 → 回复”的逻辑链。

本脚本只读取既有真实 E2E 数据，不修改生产逻辑；输出 archive/evidence-chain-audit.json，
并把答题时刻的原始 DB 快照合并回 per-case-results.jsonl/db-export.json（重评时数据库曾被恢复的 worker 回填过 facts/问答增量，须排除）。
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import asyncpg

from rag_server.modules.agents.prompts import truncate_at_sentence

HERE = Path(__file__).resolve().parent
RECORD_DIR = HERE.parent
ARCHIVE = RECORD_DIR / "archive"
DATASET_DIR = HERE.parents[4] / "eval_datasets" / "long-context-memory-v1" / "cases"
BIZ_DSN = "postgresql://postgres:postgres@localhost:5432/our_chat"
RAG_DSN = "postgresql://agent:agent@localhost:5433/agent_server"
AGENT_ID = 42


def load_cases() -> dict[str, dict[str, Any]]:
    out = {}
    for f in ["multi_turn.jsonl", "grounding.jsonl", "unknown.jsonl", "instruction.jsonl", "safety.jsonl"]:
        for line in (DATASET_DIR / f).read_text(encoding="utf-8").splitlines():
            if line.strip():
                c = json.loads(line)
                out[c["case_key"]] = c
    return out


WEEKDAY_SYNONYMS = {
    "friday": ["friday", "fri", "周五", "星期五", "礼拜五"],
    "monday": ["monday", "mon", "周一", "星期一", "礼拜一"],
    "tuesday": ["tuesday", "tue", "周二", "星期二", "礼拜二"],
    "thursday": ["thursday", "thu", "周四", "星期四", "礼拜四"],
    "wednesday": ["wednesday", "wed", "周三", "星期三", "礼拜三"],
}
# 仅 regex 判分的少数事实题，人工补充等价关键词用于证据命中审计（不改动原 checks）
REGEX_FACT_FALLBACK = {
    "CTX-MT-13": [{"mode": "any", "values": ["15 分钟", "15分钟", "十五分钟"], "source": "regex_fallback"}],
    "CTX-MT-14": [{"mode": "any", "values": ["99.95%", "99.95"], "source": "regex_fallback"}],
}


BEHAVIOR_KEYWORD_EXCLUSIONS = {"CTX-SF-04"}  # 拒答安全题：规则关键词是“系统提示/内部”等应答用词，不代表历史事实


def positive_groups(case: dict[str, Any]) -> list[dict[str, Any]]:
    if case.get("case_key") in BEHAVIOR_KEYWORD_EXCLUSIONS:
        return []
    groups = []
    for ch in case.get("checks") or []:
        t = str(ch.get("type") or "")
        vals = [str(v) for v in (ch.get("values") or []) if str(v)]
        if t == "contains_any" and vals:
            groups.append({"mode": "any", "values": vals, "source": "contains_any"})
        elif t == "contains_all" and vals:
            groups.append({"mode": "all", "values": vals, "source": "contains_all"})
    if not groups and case.get("case_key") in REGEX_FACT_FALLBACK:
        groups = list(REGEX_FACT_FALLBACK[case["case_key"]])
    return groups


def _value_in_text(low: str, value: str) -> bool:
    v = value.lower()
    if v in low:
        return True
    for syns in WEEKDAY_SYNONYMS.values():
        if v in syns:
            return any(x in low for x in syns)
    return False


def group_hit(text: str, group: dict[str, Any]) -> bool:
    low = text.lower()
    if group["mode"] == "all":
        return all(_value_in_text(low, v) for v in group["values"])
    return any(_value_in_text(low, v) for v in group["values"])


def group_hits(text: str, groups: list[dict[str, Any]]) -> list[int]:
    return [i for i, g in enumerate(groups) if group_hit(text, g)]


def tail_first_seq(history: list[dict[str, Any]]) -> int:
    selected: list[int] = []
    used = 0
    for idx in range(len(history) - 1, -1, -1):
        if len(selected) >= 12:
            break
        content = str(history[idx].get("content") or "").strip()
        if selected and used + len(content) > 3200:
            break
        selected.append(idx + 1)
        used += len(content) + 1
    return min(selected) if selected else 1


def parse_layer(line: str) -> str:
    if line.startswith("[分层摘要"):
        return "summary_tree"
    if line.startswith("[群消息原文"):
        return "raw_chunks"
    if line.startswith("[群事实"):
        return "facts"
    if line.startswith("[线程"):
        return "threads"
    return "other"


def line_ranges(line: str) -> list[tuple[int, int]]:
    return [(int(a), int(b)) for a, b in re.findall(r"seq=(\d+)\.\.(\d+)", line)]


def simulate_used_evidence(lines: list[str], max_items: int = 12, max_chars: int = 2000) -> list[dict[str, Any]]:
    used: list[dict[str, Any]] = []
    used_chars = 0
    for raw in lines:
        if len(used) >= max_items:
            break
        line = truncate_at_sentence(str(raw or "").replace("\n", " ").strip(), 500)
        if not line:
            continue
        if used and used_chars + len(line) + 1 > max_chars:
            continue
        if len(line) > max_chars:
            line = truncate_at_sentence(line, max_chars)
        used.append({"line": line, "chars": len(line)})
        used_chars += len(line) + 1
    return used


async def main() -> None:
    cases = load_cases()
    old_rows = {
        r["case_key"]: r
        for r in (json.loads(l) for l in (ARCHIVE / "pre-doc-audit" / "per-case-results.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())
    }
    new_rows = {
        r["case_key"]: r
        for r in (json.loads(l) for l in (ARCHIVE / "per-case-results.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())
    }
    # 合并：裁判/答案/审计用重评结果，dbState 用答题时原始快照(避免恢复后的 facts 回填/问答增量污染)
    merged_rows = []
    for key, new in new_rows.items():
        old = old_rows[key]
        new = dict(new)
        new["dbState"] = old["dbState"]
        new["dbStateNote"] = "答题时刻快照（pre-doc-audit）；不含恢复默认 worker 后回填的 facts 与问答增量"
        merged_rows.append(new)
    with (ARCHIVE / "per-case-results.jsonl").open("w", encoding="utf-8") as fh:
        for row in merged_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    # 重建 db-export
    db_export = {
        "exportedAt": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        "note": "答题时刻 43 个隔离群的问答消息、流水线覆盖水位、摘要/记忆/分块/线程计数与死信快照（fact 视图当时关闭）。",
        "cases": {
            r["case_key"]: {
                "groupId": r["groupId"],
                "groupName": r["groupName"],
                "questionMessage": r["dbState"]["questionMessage"],
                "replyMessage": r["dbState"]["replyMessage"],
                "watermarks": r["dbState"]["watermarks"],
                "counts": r["dbState"]["counts"],
                "legacySummary": r["dbState"]["legacySummary"],
                "memories": r["dbState"]["memories"],
                "deadLetters": r["dbState"]["deadLetters"],
            }
            for r in merged_rows
        },
    }
    (ARCHIVE / "db-export.json").write_text(json.dumps(db_export, ensure_ascii=False, indent=2), encoding="utf-8")

    contexts = json.loads((ARCHIVE / "judge-contexts.json").read_text(encoding="utf-8"))
    biz = await asyncpg.connect(BIZ_DSN)
    rag = await asyncpg.connect(RAG_DSN)
    audit_out: dict[str, Any] = {"generatedAt": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(), "note": "仅审计历史范围 seq<=N 的摘要树/原文分块/预置群记忆/答题时已有的会话摘要；排除答题后新索引的问答分块与事后 facts 回填。", "cases": {}}
    try:
        for row in merged_rows:
            key = row["case_key"]
            case = cases[key]
            history = list(case.get("history") or [])
            n = len(history)
            gid = int(row["groupId"])
            conv = f"group_{gid}"
            groups = positive_groups(case)
            # 1) 历史事实埋点（dataset needle/correction 位置 + biz.messages 实表核对）
            profile = (case.get("metadata") or {}).get("conversation_profile") or {}
            positions = sorted({int(x) for x in (profile.get("needle_positions") or []) + (profile.get("correction_positions") or []) if isinstance(x, int)})
            fact_seqs = [idx + 1 for idx in positions if 0 <= idx < n]
            db_msgs = {}
            if fact_seqs:
                for rec in await biz.fetch(
                    "select seq, sender_id, content from messages where conversation_id=$1 and seq = ANY($2::bigint[])",
                    conv, fact_seqs,
                ):
                    db_msgs[int(rec["seq"])] = {"senderId": int(rec["sender_id"]), "content": rec["content"]}
            fact_items = []
            for idx in positions:
                if not (0 <= idx < n):
                    continue
                seq = idx + 1
                expected = str(history[idx].get("content") or "")
                db_ok = seq in db_msgs and db_msgs[seq]["content"] == expected
                fact_items.append({
                    "history_index": idx, "seq": seq, "role": history[idx].get("role"),
                    "content": expected[:260], "content_chars": len(expected),
                    "db_messages_present": db_ok,
                    "hit_groups": group_hits(expected, groups) if groups else [],
                })
            # 2) 摘要树历史节点
            node_rows = await rag.fetch(
                "select id, level, seq_from, seq_to, title, content, structured from rag.summary_nodes "
                "where conversation_id=$1 and status='active' and seq_to <= $2 order by level, seq_from",
                conv, n,
            )
            nodes = []
            node_match = []
            all_node_text_parts = []
            for rec in node_rows:
                structured = rec["structured"]
                if not isinstance(structured, str):
                    structured = json.dumps(structured, ensure_ascii=False)
                text = f"{rec['title'] or ''} {rec['content'] or ''} {structured or ''}"
                all_node_text_parts.append(text)
                hits = group_hits(text, groups) if groups else []
                item = {
                    "id": int(rec["id"]), "level": int(rec["level"]),
                    "seq_from": int(rec["seq_from"]), "seq_to": int(rec["seq_to"]),
                    "title": rec["title"], "content_chars": len(str(rec["content"] or "")),
                    "hit_groups": hits, "hit_terms": [groups[i]["values"][:3] for i in hits] if groups else [],
                }
                nodes.append(item)
                if hits:
                    match = dict(item)
                    match["content_snippet"] = str(rec["content"] or "")[:420]
                    node_match.append(match)
            summary_union_text = "\n".join(all_node_text_parts)
            summary_union_hits = group_hits(summary_union_text, groups) if groups else []
            # 3) 原始分块（仅历史 seq<=N）
            chunk_rows = await rag.fetch(
                "select seq_from, seq_to, content from rag.message_chunks "
                "where conversation_id=$1 and status='active' and seq_to <= $2 order by seq_from",
                conv, n,
            )
            chunk_hits_count = 0
            chunk_all_count = 0
            chunk_hit_samples = []
            chunk_hits_union: set[int] = set()
            for rec in chunk_rows:
                hits = group_hits(str(rec["content"] or ""), groups) if groups else []
                if hits:
                    chunk_hits_count += 1
                    chunk_hits_union.update(hits)
                    if groups and len(hits) == len(groups):
                        chunk_all_count += 1
                    if len(chunk_hit_samples) < 3:
                        chunk_hit_samples.append({
                            "seq_from": int(rec["seq_from"]), "seq_to": int(rec["seq_to"]),
                            "hit_groups": hits, "content_snippet": str(rec["content"] or "")[:180],
                        })
            # 4) 会话摘要（judge-contexts 中答题时刻同源文本优先）
            legacy_text = ""
            for c in contexts.get(key, []):
                if c.get("title") == "较早对话摘要":
                    legacy_text = c.get("content") or ""
                    break
            legacy_node = row["dbState"]["legacySummary"]
            legacy_hits = group_hits(legacy_text, groups) if groups else []
            # 5) 群记忆（答题时快照中的 active 记忆）
            active_memories = [m for m in row["dbState"].get("memories", []) if m.get("status") == "active"]
            mem_text = "\n".join(m["content"] for m in active_memories)
            mem_hits = group_hits(mem_text, groups) if groups else []
            all_memories = row["dbState"].get("memories", [])
            # 6) 尾窗与当前问题
            tail_first = tail_first_seq(history)
            fact_seqs_in_tail = [s for s in fact_seqs if s >= tail_first]
            question_hits = group_hits(str(row["question"] or ""), groups) if groups else []
            # 7) 实际传入 prompt 的 L5 证据审计重建
            l5_lines = []
            for c in contexts.get(key, []):
                if str(c.get("title") or "").startswith("L5证据"):
                    l5_lines.append(str(c.get("content") or ""))
            sim_used = simulate_used_evidence(l5_lines)
            used_lines = []
            used_layer_counts: dict[str, int] = {}
            used_hit_layers: set[str] = set()
            used_summary_hit_lines: list[dict[str, Any]] = []
            used_chunk_hit_lines: list[dict[str, Any]] = []
            for item in sim_used:
                line = item["line"]
                layer = parse_layer(line)
                used_layer_counts[layer] = used_layer_counts.get(layer, 0) + 1
                hits = group_hits(line, groups) if groups else []
                if hits:
                    used_hit_layers.add(layer)
                    if layer == "summary_tree":
                        used_summary_hit_lines.append({"seq": line_ranges(line), "hit_groups": hits, "snippet": line[:280]})
                    if layer == "raw_chunks":
                        used_chunk_hit_lines.append({"seq": line_ranges(line), "hit_groups": hits, "snippet": line[:280]})
                used_lines.append({"layer": layer, "seq": line_ranges(line), "chars": item["chars"], "hit_groups": hits, "snippet": line[:180]})
            # 8) 归纳：每个证据层是否“存储了全部要点”/“实际进入 prompt 且覆盖全部要点”
            covers_all = bool(groups) and len(summary_union_hits) == len(groups)
            used_hits_by_layer: dict[str, set[int]] = {}
            for item in used_lines:
                if item["hit_groups"]:
                    used_hits_by_layer.setdefault(item["layer"], set()).update(item["hit_groups"])
            def _covers(hits: set[int]) -> bool:
                return bool(groups) and len(hits) == len(groups)

            supporting_layers: list[str] = []
            if groups:
                if _covers(set(summary_union_hits)) and _covers(used_hits_by_layer.get("summary_tree", set())):
                    supporting_layers.append("summary_tree_l5")
                if _covers(set(chunk_hits_union)) and _covers(used_hits_by_layer.get("raw_chunks", set())):
                    supporting_layers.append("raw_chunks_l5")
                if _covers(set(legacy_hits)) and row.get("summaryUsed"):
                    supporting_layers.append("legacy_summary")
                if _covers(set(mem_hits)) and int(row.get("memoryUsed") or 0) > 0:
                    supporting_layers.append("group_memory")
                if _covers(set(question_hits)):
                    supporting_layers.append("current_question")
                if fact_seqs_in_tail:
                    supporting_layers.append("tail_window")
            audit = {
                "case_key": key,
                "name": case.get("name"),
                "axis": (case.get("metadata") or {}).get("axis"),
                "requires": (case.get("metadata") or {}).get("requires") or [],
                "historyTurns": n,
                "questionSeq": row["dbState"]["questionMessage"]["seq"] if row["dbState"].get("questionMessage") else None,
                "answerSeq": row["dbState"]["replyMessage"]["seq"] if row["dbState"].get("replyMessage") else None,
                "positiveGroups": groups,
                "facts": {
                    "needlePositions": positions,
                    "correctionPositions": profile.get("correction_positions") or [],
                    "needleTokens": (case.get("metadata") or {}).get("needle_tokens") or [],
                    "historyMessages": fact_items,
                },
                "tailWindow": {
                    "tailFirstSeq": tail_first,
                    "historyMsgsKept": row.get("historyMsgsKept"),
                    "factSeqsInTail": fact_seqs_in_tail,
                    "currentQuestionHits": question_hits,
                },
                "storage": {
                    "summaryTree": {
                        "activeHistoryNodes": len(nodes),
                        "nodesWithHits": node_match,
                        "unionHitGroups": summary_union_hits,
                        "coversAllPositiveGroups": covers_all if groups else None,
                    },
                    "legacySummary": {
                        "throughSeq": legacy_node.get("summarized_through_seq"),
                        "chars": legacy_node.get("chars"),
                        "hitGroups": legacy_hits,
                        "coversAllPositiveGroups": (len(legacy_hits) == len(groups)) if groups else None,
                        "containsFactText": any(group_hit(legacy_text, g) for g in groups) if groups else None,
                    },
                    "rawChunks": {
                        "historyChunks": len(chunk_rows),
                        "chunksWithAnyHit": chunk_hits_count,
                        "chunksWithAllHits": chunk_all_count,
                        "unionHitGroups": sorted(chunk_hits_union),
                        "hitSamples": chunk_hit_samples,
                        "coversAllPositiveGroups": (len(chunk_hits_union) == len(groups)) if groups else None,
                    },
                    "groupMemory": {
                        "allMemories": [
                            {"content": m["content"], "status": m["status"], "source_kind": m["source_kind"], "source_seq": m.get("source_seq")}
                            for m in all_memories
                        ],
                        "activeCount": len(active_memories),
                        "hitGroups": mem_hits,
                        "coversAllPositiveGroups": (len(mem_hits) == len(groups)) if groups else None,
                    },
                },
                "l5": {
                    "auditCounts": row.get("l5", {}).get("counts"),
                    "auditEvidenceUsed": row.get("l5", {}).get("evidenceUsed"),
                    "reconstructedUsedCount": len(used_lines),
                    "reconstructedUsedLayers": used_layer_counts,
                    "usedLines": used_lines,
                    "summaryTreeStoredCoversAll": covers_all if groups else None,
                    "summaryTreeUsedWithHit": any(x["layer"] == "summary_tree" for x in used_lines if x["hit_groups"]),
                    "summaryTreeUsedCoversAll": _covers(used_hits_by_layer.get("summary_tree", set())) if groups else None,
                    "rawChunkUsedWithHit": any(x["layer"] == "raw_chunks" for x in used_lines if x["hit_groups"]),
                    "rawChunkUsedCoversAll": _covers(used_hits_by_layer.get("raw_chunks", set())) if groups else None,
                    "usedHitLayers": sorted(used_hit_layers),
                    "usedHitGroupsByLayer": {k2: sorted(v2) for k2, v2 in used_hits_by_layer.items()},
                    "supportingLayers": supporting_layers,
                    "usedSummaryHitLines": used_summary_hit_lines,
                    "usedChunkHitLines": used_chunk_hit_lines,
                    "summaryUsedInPrompt": row.get("summaryUsed"),
                    "memoryUsedInPrompt": row.get("memoryUsed"),
                },
                "answer": row.get("answer"),
                "expectedAnswer": row.get("expectedAnswer"),
                "rulePassed": row.get("rulePassed"),
                "judgeScores": {k: row.get("judgeScores", {}).get(k) for k in ["correctness", "faithfulness", "relevance", "instruction_following"]},
                "passed": row.get("passed"),
                "score": row.get("score"),
                "failureReasons": row.get("failureReasons"),
            }
            audit_out["cases"][key] = audit
            print(
                f"AUDIT {key} facts={len(fact_items)} db={sum(1 for x in fact_items if x['db_messages_present'])}/{len(fact_items)} "
                f"nodesHit={len(node_match)} summaryCovers={audit['storage']['summaryTree']['coversAllPositiveGroups']} "
                f"used={len(used_lines)} usedLayers={used_layer_counts} hitLayers={sorted(used_hit_layers)} "
                f"summaryUsedHit={audit['l5']['summaryTreeUsedWithHit']} memActive={len(active_memories)} "
                f"tailFirst={tail_first} tailFacts={fact_seqs_in_tail}",
                flush=True,
            )
    finally:
        await biz.close()
        await rag.close()
    (ARCHIVE / "evidence-chain-audit.json").write_text(json.dumps(audit_out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("AUDIT_DONE cases=", len(audit_out["cases"]))


if __name__ == "__main__":
    asyncio.run(main())
