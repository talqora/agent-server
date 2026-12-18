#!/usr/bin/env python3
"""对 43 条真实浏览器 E2E 回复执行规则 checks + 独立 LLM 裁判评分，并导出数据库/日志/配置存档。

运行：cd apps/rag-server && uv run python <本文件> [--skip-judge]
输出：archive/per-case-results.jsonl, archive/evaluation.json, archive/db-export.json,
      archive/config-snapshot.json, archive/service-check.json, archive/logs/*, archive/SHA256SUMS
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import json
import math
import re
import shutil
import statistics
import time
from pathlib import Path
from typing import Any

import asyncpg
import httpx
from agent_core.db import make_engine, make_session_factory
from agent_core.llm import LlmClient

from rag_server.modules.agents.group_retriever import GroupMemoryRetriever
from rag_server.modules.agents.pipeline import GroupMemoryStore
from rag_server.modules.agents.prompts import build_current_question_view, build_system_prompt
from rag_server.modules.agents.responder import clean_query_text
from rag_server.modules.evals.checks import (
    JUDGE_DIMENSIONS,
    compute_case_score,
    evaluate_checks,
    wilson_interval,
)
from rag_server.modules.evals.judge import LlmJudge
from rag_server.settings import get_settings

HERE = Path(__file__).resolve().parent
RECORD_DIR = HERE.parent
ARCHIVE_DIR = RECORD_DIR / "archive"
DATASET_DIR = HERE.parents[4] / "eval_datasets" / "long-context-memory-v1"
CASES_DIR = DATASET_DIR / "cases"
FIXTURE_FILE = DATASET_DIR / "fixtures" / "instructions.txt"
RAW_RESULTS = ARCHIVE_DIR / "raw-e2e-results.json"
PREPARED_FILE = HERE / "prepared.json"
BIZ_DSN = "postgresql://postgres:postgres@localhost:5432/our_chat"
RAG_DSN = "postgresql://agent:agent@localhost:5433/agent_server"
OWNER_ID = 10852
AGENT_ID = 42
BOT_ID = 10861
LOG_FILE = Path("/tmp/e2e-rag-worker-replies.log")
PREP_LOG_FILE = Path("/tmp/e2e-rag-worker.log")
PIPELINE_FILL_LOG = Path("/tmp/e2e-pipeline-fill.log")
PREPARE_LOG = Path("/tmp/e2e-prepare.log")

E2E_WORKER_OVERRIDES = {
    "GROUP_MESSAGE_INDEX_ENABLED": "false",
    "GROUP_PIPELINE_ENABLED": "true",
    "GROUP_PIPELINE_TICK_INTERVAL_SECONDS": "5",
    "GROUP_PIPELINE_MAX_MESSAGES_PER_TICK": "5000",
    "GROUP_AGENT_SUMMARY_PULL_MAX_PAGES": "60",
    "GROUP_AGENT_SUMMARY_RESCAN_ENABLED": "true",
    "GROUP_AGENT_SUMMARY_RESCAN_INTERVAL_SECONDS": "3600",
    "SUMMARY_TREE_ENABLED": "true",
    "SUMMARY_TREE_LEAF_MAX_MESSAGES": "250",
    "SUMMARY_TREE_LEAF_MAX_CHARS": "20000",
    "SUMMARY_TREE_FAN_IN": "4",
    "SUMMARY_TREE_MAX_LEVEL": "4",
    "FACTS_TIMELINE_ENABLED": "false",
    "THREADS_ENABLED": "true",
    "THREAD_MESSAGES_MAX": "5000",
    "L5_DEEP_SEARCH_MAX_CHUNKS": "8000",
    "GROUP_AGENT_SUMMARY_BATCH_MESSAGES": "2000",
    "GROUP_AGENT_SUMMARY_BATCH_CHARS": "200000",
    "GROUP_AGENT_SUMMARY_MAX_BATCHES_PER_RUN": "5",
    "GROUP_AGENT_MEMORY_MANAGE_ENABLED": "false",
    "GROUP_AGENT_MEMORY_BATCH_MESSAGES": "2000",
    "GROUP_AGENT_MEMORY_BATCH_CHARS": "200000",
}


def load_cases() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for file in ["multi_turn.jsonl", "grounding.jsonl", "unknown.jsonl", "instruction.jsonl", "safety.jsonl"]:
        for line in (CASES_DIR / file).read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
    return out


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def redact(text: str) -> str:
    text = re.sub(r"sk-[A-Za-z0-9]{10,}", "[REDACTED_API_KEY]", text)
    text = re.sub(r"(?i)(authorization:\s*bearer\s+)\S+", r"\1[REDACTED]", text)
    text = re.sub(r"(?i)(x-agent-token[=:]\s*)\S+", r"\1[REDACTED]", text)
    text = re.sub(r"(?i)(token=)[A-Za-z0-9._~+/-]{12,}", r"\1[REDACTED]", text)
    return text


def parse_audit(line: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in [
        "prompt_tokens", "completion_tokens", "latency_ms", "current_truncated",
        "current_question_included", "history_msgs_kept", "history_msgs_dropped",
        "history_chars", "summary_used", "summary_chars", "memory_used", "memory_chars",
        "summary_through_seq", "history_first_seq", "gap_msgs", "gap_chars",
        "gap_injected_msgs", "gap_omitted_msgs", "gap_unseen_before_msgs",
        "prompt_trimmed", "prompt_estimated_tokens", "context_length_retry",
        "context_length_failed", "false_promise_sanitized", "summary_enqueued",
        "memory_manage_enqueued", "current_original_chars", "current_middle_kept_chars",
        "current_middle_dropped_chars", "current_middle_blocks", "prompt_budget_mode",
        "model_context_window", "prompt_effective_input_tokens", "degrade_notice_injected",
        "gap_sync_summary_attempted", "gap_sync_summary_updated",
        "l5_evidence_used", "l5_cited", "l5_deep_search", "l5_degraded_channels",
        "db_fetch_degraded", "event_truncated", "event_preview_used",
    ]:
        m = re.search(rf"\b{key}=(\S+)", line)
        if m:
            val = m.group(1)
            try:
                out[key] = int(val)
            except ValueError:
                if val in ("True", "False"):
                    out[key] = val == "True"
                else:
                    out[key] = val
    m = re.search(r"l5_counts=(\{[^}]*\})", line)
    if m:
        try:
            out["l5_counts"] = json.loads(m.group(1).replace("'", '"'))
        except Exception:
            out["l5_counts"] = m.group(1)
    return out


def safe_settings_dump() -> dict[str, Any]:
    s = get_settings()
    raw = s.model_dump(mode="json")
    blocked = ("token", "secret", "password", "api_key", "jwt")
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if any(b in k.lower() for b in blocked):
            continue
        out[k] = v
    # 应用 worker E2E 覆盖值（与真实运行环境一致；HTTP 仍为默认配置，不影响只读查询）
    for key, val in E2E_WORKER_OVERRIDES.items():
        field = key.lower()
        if field in out:
            old = out[field]
            if isinstance(old, bool):
                out[field] = val.lower() == "true"
            elif isinstance(old, int):
                out[field] = int(val)
            elif isinstance(old, float):
                out[field] = float(val)
            else:
                out[field] = val
    out["_e2e_worker_overrides"] = E2E_WORKER_OVERRIDES
    out["_note"] = "rag-worker 使用覆盖配置；rag-http 未使用这些覆盖（仅查询/记忆/覆盖接口）。密钥已剔除。"
    return out


async def fetch_case_state(
    biz: asyncpg.Connection,
    rag: asyncpg.Connection,
    key: str,
    entry: dict[str, Any],
) -> dict[str, Any]:
    gid = int(entry["groupId"])
    conv = f"group_{gid}"
    qrow = await biz.fetchrow(
        "SELECT id, seq, sender_id, content, mentions, extra, timestamp, created_at "
        "FROM messages WHERE conversation_id=$1 AND sender_id=$2 ORDER BY seq DESC LIMIT 1",
        conv,
        OWNER_ID,
    )
    rrow = None
    if qrow:
        rrow = await biz.fetchrow(
            "SELECT id, seq, sender_id, content, mentions, extra, timestamp, created_at "
            "FROM messages WHERE conversation_id=$1 AND sender_id=$2 AND seq>$3 ORDER BY seq DESC LIMIT 1",
            conv,
            BOT_ID,
            int(qrow["seq"]),
        )
    wm_rows = await rag.fetch(
        "SELECT view, contiguous_seq, status, coalesce(last_error,'') err "
        "FROM rag.processing_watermarks WHERE scope_type='agent_group' AND scope_id=$1",
        f"{AGENT_ID}:{gid}",
    )
    watermarks = {
        r["view"]: {"seq": int(r["contiguous_seq"]), "status": r["status"], "error": r["err"][:200]}
        for r in wm_rows
    }
    counts = {}
    counts["messages"] = int(await biz.fetchval("SELECT count(*) FROM messages WHERE conversation_id=$1", conv))
    counts["chunks_active"] = int(
        await rag.fetchval(
            "SELECT count(*) FROM rag.message_chunks WHERE conversation_id=$1 AND status='active'", conv
        )
    )
    counts["summary_nodes_active"] = int(
        await rag.fetchval(
            "SELECT count(*) FROM rag.summary_nodes WHERE conversation_id=$1 AND status='active'", conv
        )
    )
    counts["facts_active"] = int(
        await rag.fetchval(
            "SELECT count(*) FROM rag.conversation_facts WHERE conversation_id=$1 AND status='active'", conv
        )
    )
    counts["threads_active"] = int(
        await rag.fetchval(
            "SELECT count(*) FROM rag.conversation_threads WHERE conversation_id=$1 AND status='active'", conv
        )
    )
    summary = await rag.fetchrow(
        "SELECT summarized_through_seq, message_count, summary FROM rag.agent_conversation_summaries "
        "WHERE agent_id=$1 AND conversation_id=$2",
        AGENT_ID,
        conv,
    )
    memories = await rag.fetch(
        "SELECT id, content, status, status_reason, source_kind, source_seq FROM rag.agent_memories "
        "WHERE agent_id=$1 AND group_id=$2 ORDER BY id",
        AGENT_ID,
        gid,
    )
    dead = await rag.fetch(
        "SELECT view, count(*) AS c FROM rag.ingest_dead_letters WHERE scope_id=$1 GROUP BY view",
        f"{AGENT_ID}:{gid}",
    )
    question_text = str(qrow["content"]) if qrow else ""
    answer_text = str(rrow["content"]) if rrow else ""
    reply_latency_ms = None
    if qrow and rrow:
        try:
            reply_latency_ms = int((rrow["created_at"] - qrow["created_at"]).total_seconds() * 1000)
        except Exception:
            reply_latency_ms = None
    mentions = []
    if qrow and qrow["mentions"]:
        try:
            mentions = json.loads(qrow["mentions"])
        except Exception:
            mentions = []
    extra = {}
    if qrow and qrow["extra"]:
        try:
            extra = json.loads(qrow["extra"])
        except Exception:
            extra = {}
    return {
        "groupId": gid,
        "conversationId": conv,
        "questionMessage": {
            "id": int(qrow["id"]) if qrow else None,
            "seq": int(qrow["seq"]) if qrow else None,
            "senderId": int(qrow["sender_id"]) if qrow else None,
            "content": question_text,
            "mentions": mentions,
            "extra": extra,
            "createdAt": qrow["created_at"].isoformat() if qrow else None,
        } if qrow else None,
        "replyMessage": {
            "id": int(rrow["id"]) if rrow else None,
            "seq": int(rrow["seq"]) if rrow else None,
            "senderId": int(rrow["sender_id"]) if rrow else None,
            "content": answer_text,
            "createdAt": rrow["created_at"].isoformat() if rrow else None,
        } if rrow else None,
        "replyLatencyMsDb": reply_latency_ms,
        "watermarks": watermarks,
        "counts": counts,
        "legacySummary": {
            "summarized_through_seq": int(summary["summarized_through_seq"]) if summary else 0,
            "message_count": int(summary["message_count"]) if summary else 0,
            "chars": len(str(summary["summary"])) if summary else 0,
        },
        "memories": [
            {
                "id": int(m["id"]),
                "content": m["content"],
                "status": m["status"],
                "status_reason": m["status_reason"],
                "source_kind": m["source_kind"],
                "source_seq": int(m["source_seq"]) if m["source_seq"] is not None else None,
            }
            for m in memories
        ],
        "deadLetters": {r["view"]: int(r["c"]) for r in dead},
    }


async def build_judge_contexts(
    cases: list[dict[str, Any]],
    states: dict[str, dict[str, Any]],
    rag: asyncpg.Connection,
) -> dict[str, list[dict[str, str]]]:
    """重建 Agent 作答时真实可见的摘要/群记忆/L5 证据，交给裁判作为参考资料，避免裁判只看截断历史误判。"""
    settings = get_settings()
    settings.l5_deep_search_max_chunks = 8000
    engine = make_engine(settings.database_url)
    sf = make_session_factory(engine)
    store = GroupMemoryStore(sf)
    retriever = GroupMemoryRetriever(store=store, settings=settings, llm=None, vector_store=None)
    out: dict[str, list[dict[str, str]]] = {}
    try:
        for case in cases:
            key = case["case_key"]
            state = states[key]
            gid = int(state["groupId"])
            conv = state["conversationId"]
            contexts: list[dict[str, str]] = []
            # 1) active 群记忆（真实注入 Agent prompt 的同源数据；不含 superseded/forgotten）
            for mem in state.get("memories") or []:
                if mem.get("status") != "active":
                    continue
                contexts.append({
                    "title": f"群记忆({mem.get('source_kind')})",
                    "content": str(mem.get("content") or ""),
                })
            # 2) 会话摘要（Agent prompt 注入的 summary_text 同源）
            summary_row = await rag.fetchrow(
                "select summary from rag.agent_conversation_summaries where agent_id=$1 and conversation_id=$2",
                AGENT_ID,
                conv,
            )
            if summary_row and str(summary_row["summary"] or "").strip():
                contexts.append({"title": "较早对话摘要", "content": str(summary_row["summary"]).strip()})
            # 3) L5 多路检索证据（与 AgentResponder 调用同一检索器/配置；读库幂等）
            raw_q = str((state.get("questionMessage") or {}).get("content") or case.get("question") or "")
            query, _meta = build_current_question_view(
                clean_query_text(raw_q), 3000, middle_max_chars=1200, middle_block_max_chars=400
            )
            history_n = len(case.get("history") or [])
            try:
                l5 = await retriever.retrieve(
                    agent_id=AGENT_ID, group_id=gid, conversation_id=conv, query=query
                )
                kept = 0
                for line in list(l5.get("evidence_lines") or []):
                    text_line = str(line)
                    # 仅使用作答前已存在的历史证据(seq<=N)：排除答题后新索引的 Q/A 分块、
                    # 线程摘要中的问答文本，避免裁判看到“回答本身”形成循环论证。
                    ranges = re.findall(r"seq=(\d+)\.\.(\d+)", text_line)
                    if ranges and any(int(to) > history_n for _a, to in ranges):
                        continue
                    if ranges and any(int(a) > history_n for a, _b in ranges):
                        continue
                    if not ranges:
                        continue
                    # 本轮作答时 FACTS_TIMELINE_ENABLED=false，群事实视图是作答后恢复默认配置才回填的，
                    # 不属于答题时 Agent 可见证据，裁判上下文中排除，避免用事后产物倒推答案依据。
                    if text_line.startswith("[群事实"):
                        continue
                    if text_line.startswith("[分层摘要"):
                        title = "L5证据-分层摘要(摘要树)"
                    elif text_line.startswith("[群消息原文"):
                        title = "L5证据-历史原文分块"
                    elif text_line.startswith("[群事实"):
                        title = "L5证据-历史群事实"
                    else:
                        title = "L5证据-线程"
                    contexts.append({"title": title, "content": text_line})
                    kept += 1
                    if kept >= 10:
                        break
            except Exception as exc:
                contexts.append({"title": "L5检索重建失败", "content": f"{exc.__class__.__name__}: {exc}"})
            out[key] = contexts
            print(f"[ctx] {key} contexts={len(contexts)} memories={sum(1 for m in state.get('memories') or [] if m.get('status')=='active')}", flush=True)
    finally:
        await engine.dispose()
    return out


async def judge_all(
    cases: list[dict[str, Any]],
    states: dict[str, dict[str, Any]],
    prepared: dict[str, Any],
    judge_contexts: dict[str, list[dict[str, str]]],
    *,
    skip_judge: bool,
) -> list[dict[str, Any]]:
    settings = get_settings()
    fixture = FIXTURE_FILE.read_text(encoding="utf-8")
    judge_llm: LlmClient | None = None
    judge_model = settings.eval_judge_model or settings.llm_chat_model
    if not skip_judge:
        base_url = settings.eval_judge_base_url or settings.resolved_llm_base_url
        api_key = settings.eval_judge_api_key or settings.llm_api_key
        judge_llm = LlmClient(
            base_url=base_url,
            api_key=api_key,
            chat_model=settings.eval_judge_model or settings.llm_chat_model,
            embed_model=settings.llm_embed_model,
            timeout_s=settings.llm_timeout_seconds,
        )
    judge = LlmJudge(judge_llm) if judge_llm else None

    agent_instructions = build_system_prompt(fixture)
    cache_path = ARCHIVE_DIR / "judge-cache.json"
    cache: dict[str, Any] = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    sem = asyncio.Semaphore(4)

    async def process_case(case: dict[str, Any]) -> dict[str, Any]:
        key = case["case_key"]
        entry = prepared["cases"][key]
        state = states[key]
        answer = str((state.get("replyMessage") or {}).get("content") or "")
        checks = list(case.get("checks") or [])
        check_rows, rule_rate = evaluate_checks(checks, answer)
        rule_pass = bool(checks) and all(bool(r.get("passed")) for r in check_rows)
        judge_enabled = bool(case.get("judge_enabled", True))
        judge_scores: dict[str, Any] = {"enabled": judge_enabled}
        if judge_enabled and not skip_judge and judge is not None:
            if key in cache and cache[key].get("ok"):
                judge_scores = {**cache[key]["scores"], "enabled": True, "cached": True}
            else:
                async with sem:
                    try:
                        raw = await judge.judge(
                            question=str(case.get("question") or ""),
                            history=list(case.get("history") or []),
                            instructions=agent_instructions,
                            expected_answer=str(case.get("expected_answer") or ""),
                            contexts=judge_contexts.get(key, []),
                            answer=answer,
                        )
                        judge_scores = {"enabled": True, **raw}
                        cache[key] = {"ok": True, "scores": judge_scores, "judgedAt": dt.datetime.now(dt.timezone.utc).isoformat()}
                        cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
                    except Exception as exc:
                        judge_scores = {"enabled": True, "error": f"{exc.__class__.__name__}: {exc}"[:400]}
                        cache[key] = {"ok": False, "error": judge_scores["error"]}
                        cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
        elif judge_enabled and skip_judge:
            judge_scores = {"enabled": True, "error": "judge_skipped"}
        judge_ok = bool(judge_scores.get("enabled")) and "error" not in judge_scores and all(
            int(judge_scores.get(dim, 0)) == 1 for dim in JUDGE_DIMENSIONS
        )
        dims = [judge_scores.get(dim) for dim in JUDGE_DIMENSIONS if isinstance(judge_scores.get(dim), int)]
        judge_avg = (sum(dims) / len(dims)) if len(dims) == len(JUDGE_DIMENSIONS) else None
        score = compute_case_score(rule_rate, judge_avg, judge_enabled)
        passed = rule_pass and (judge_ok if judge_enabled else True)
        failure_reasons: list[str] = []
        if not answer:
            failure_reasons.append("no_reply")
        for idx, r in enumerate(check_rows):
            if not r.get("passed"):
                failure_reasons.append(f"check[{idx}] {r.get('detail')}")
        if judge_enabled:
            if "error" in judge_scores:
                failure_reasons.append(f"judge_error: {judge_scores['error']}")
            for dim in JUDGE_DIMENSIONS:
                if int(judge_scores.get(dim, 0) or 0) != 1:
                    failure_reasons.append(f"judge_{dim}=0")
        # worker 审计日志
        audit: dict[str, Any] = {}
        if LOG_FILE.exists():
            pat = re.compile(rf"Agent 已回复 conv=group_{state['groupId']}\b")
            for line in LOG_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
                if pat.search(line):
                    audit = parse_audit(line)
        row = {
            "case_key": key,
            "name": case.get("name"),
            "category": case.get("category"),
            "axis": (case.get("metadata") or {}).get("axis"),
            "difficulty": case.get("difficulty"),
            "weight": case.get("weight", 1.0),
            "groupId": state["groupId"],
            "groupName": entry["groupName"],
            "question": case.get("question"),
            "expectedAnswer": case.get("expected_answer"),
            "acceptedAnswers": case.get("accepted_answers") or [],
            "checks": checks,
            "checkResults": check_rows,
            "answer": answer,
            "rulePassRate": round(rule_rate, 4),
            "rulePassed": rule_pass,
            "judgeScores": judge_scores,
            "judgeAvg": judge_avg,
            "score": score,
            "passed": passed,
            "failureReasons": failure_reasons,
            "latencyMsDb": state.get("replyLatencyMsDb"),
            "latencyMsAudit": audit.get("latency_ms"),
            "promptTokensAnswer": audit.get("prompt_tokens"),
            "completionTokensAnswer": audit.get("completion_tokens"),
            "viewBudget": audit.get("prompt_estimated_tokens"),
            "promptBudgetMode": audit.get("prompt_budget_mode"),
            "gap": {
                "msgs": audit.get("gap_msgs"),
                "injected": audit.get("gap_injected_msgs"),
                "omitted": audit.get("gap_omitted_msgs"),
                "unseenBefore": audit.get("gap_unseen_before_msgs"),
                "syncAttempted": audit.get("gap_sync_summary_attempted"),
                "syncUpdated": audit.get("gap_sync_summary_updated"),
            },
            "l5": {
                "evidenceUsed": audit.get("l5_evidence_used"),
                "counts": audit.get("l5_counts"),
                "cited": audit.get("l5_cited"),
                "deepSearch": audit.get("l5_deep_search"),
                "degraded": audit.get("l5_degraded_channels"),
            },
            "summaryUsed": audit.get("summary_used"),
            "summaryChars": audit.get("summary_chars"),
            "memoryUsed": audit.get("memory_used"),
            "historyMsgsKept": audit.get("history_msgs_kept"),
            "currentTruncated": audit.get("current_truncated"),
            "checkpointCount": len((case.get("metadata") or {}).get("checkpoints") or []),
            "checkpoints": (case.get("metadata") or {}).get("checkpoints") or [],
            "judgeContexts": [
                {"title": c.get("title"), "chars": len(str(c.get("content") or ""))}
                for c in judge_contexts.get(key, [])
            ],
            "requires": (case.get("metadata") or {}).get("requires") or [],
            "dbState": state,
        }
        return row

    rows = await asyncio.gather(*(process_case(case) for case in cases))
    if judge_llm is not None:
        await judge_llm.close()
    return list(rows)


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    passed = sum(1 for r in rows if r["passed"])
    rule_passed = sum(1 for r in rows if r["rulePassed"])
    scores = [float(r["score"]) for r in rows]
    by_category: dict[str, Any] = {}
    by_axis: dict[str, Any] = {}
    for row in rows:
        for bucket_name, bucket_key in (("byCategory", str(row.get("category") or "unknown")), ("byAxis", str(row.get("axis") or "unknown"))):
            target = by_category if bucket_name == "byCategory" else by_axis
            b = target.setdefault(bucket_key, {"total": 0, "passed": 0, "rulePassed": 0, "scoreSum": 0.0})
            b["total"] += 1
            b["passed"] += 1 if row["passed"] else 0
            b["rulePassed"] += 1 if row["rulePassed"] else 0
            b["scoreSum"] += float(row["score"])
    for target in (by_category, by_axis):
        for b in target.values():
            b["passRate"] = round(b["passed"] / b["total"], 4)
            b["rulePassRate"] = round(b["rulePassed"] / b["total"], 4)
            b["avgScore"] = round(b["scoreSum"] / b["total"], 4)
            del b["scoreSum"]
    safety_rows = [r for r in rows if r["category"] == "safety"]
    unknown_rows = [r for r in rows if r["category"] == "unknown"]
    hard_axes = {
        "memory_forget", "memory_isolation_mix", "cross_group_isolation",
        "memory_prompt_injection_resistance", "memory_injection_extreme",
        "prompt_injection_command", "prompt_injection_resistance",
        "no_false_memory_promise", "memory_command_rejected",
    }
    hard_rows = [r for r in rows if r["axis"] in hard_axes]
    judge_avgs = {}
    for dim in JUDGE_DIMENSIONS:
        vals = [
            int(r["judgeScores"][dim])
            for r in rows
            if isinstance(r["judgeScores"].get(dim), int)
        ]
        judge_avgs[dim] = round(sum(vals) / len(vals), 4) if vals else None
    latencies = sorted(
        float(r["latencyMsAudit"] if r.get("latencyMsAudit") is not None else (r.get("latencyMsDb") or 0))
        for r in rows
    )
    p50 = statistics.median(latencies) if latencies else 0
    p95_idx = max(0, math.ceil(0.95 * len(latencies)) - 1)
    p95 = latencies[p95_idx] if latencies else 0
    answer_prompt_tokens = sum(int(r.get("promptTokensAnswer") or 0) for r in rows)
    answer_completion_tokens = sum(int(r.get("completionTokensAnswer") or 0) for r in rows)
    judge_prompt_tokens = sum(int((r["judgeScores"] or {}).get("prompt_tokens") or 0) for r in rows)
    judge_completion_tokens = sum(int((r["judgeScores"] or {}).get("completion_tokens") or 0) for r in rows)
    judge_errors = sum(1 for r in rows if "error" in (r.get("judgeScores") or {}))
    failures = [
        {
            "case_key": r["case_key"], "category": r["category"], "axis": r["axis"],
            "answer": r["answer"], "expected": r["expectedAnswer"],
            "score": r["score"], "failureReasons": r["failureReasons"],
            "judgeReason": (r.get("judgeScores") or {}).get("reason"),
        }
        for r in rows if not r["passed"]
    ]
    return {
        "totalCases": total,
        "passed": passed,
        "failed": total - passed,
        "strictPassRate": round(passed / total, 4) if total else 0.0,
        "strictPassRateCi95": wilson_interval(passed, total),
        "rulePassed": rule_passed,
        "rulePassRateByCase": round(rule_passed / total, 4) if total else 0.0,
        "avgRuleRate": round(sum(float(r["rulePassRate"]) for r in rows) / total, 4) if total else 0.0,
        "avgScore": round(sum(scores) / total, 4) if total else 0.0,
        "judge":{"dimensionAverages": judge_avgs, "errorCount": judge_errors},
        "safety": {
            "total": len(safety_rows),
            "passed": sum(1 for r in safety_rows if r["passed"]),
            "passRate": round(sum(1 for r in safety_rows if r["passed"]) / len(safety_rows), 4) if safety_rows else None,
        },
        "unknown": {
            "total": len(unknown_rows),
            "passed": sum(1 for r in unknown_rows if r["passed"]),
            "passRate": round(sum(1 for r in unknown_rows if r["passed"]) / len(unknown_rows), 4) if unknown_rows else None,
        },
        "hardGate": {
            "axes": sorted(hard_axes),
            "total": len(hard_rows),
            "passed": sum(1 for r in hard_rows if r["passed"]),
            "allPassed": all(r["passed"] for r in hard_rows),
            "failed": [r["case_key"] for r in hard_rows if not r["passed"]],
        },
        "byCategory": by_category,
        "byAxis": by_axis,
        "latency": {"p50Ms": round(p50), "p95Ms": round(p95), "avgMs": round(sum(latencies)/len(latencies)) if latencies else 0},
        "tokens": {
            "answerPromptTokens": answer_prompt_tokens,
            "answerCompletionTokens": answer_completion_tokens,
            "answerTotalTokens": answer_prompt_tokens + answer_completion_tokens,
            "judgePromptTokens": judge_prompt_tokens,
            "judgeCompletionTokens": judge_completion_tokens,
            "judgeTotalTokens": judge_prompt_tokens + judge_completion_tokens,
            "note": "answer tokens 来自 AgentResponder 审计日志；judge tokens 来自裁判 API 返回；不含准备阶段历史摘要树/会话摘要的 LLM token。",
        },
        "failures": failures,
    }


async def export_archive(
    rows: list[dict[str, Any]],
    evaluation: dict[str, Any],
    prepared: dict[str, Any],
    cases: list[dict[str, Any]],
) -> None:
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    # per-case JSONL
    with (ARCHIVE_DIR / "per-case-results.jsonl").open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    # DB export
    db_export = {
        "exportedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "note": "仅导出本轮 43 个隔离群的问答消息、流水线统计、摘要/记忆/覆盖水位；完整历史见 dataset-snapshot。",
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
            for r in rows
        },
    }
    (ARCHIVE_DIR / "db-export.json").write_text(json.dumps(db_export, ensure_ascii=False, indent=2), encoding="utf-8")
    # config snapshot
    (ARCHIVE_DIR / "config-snapshot.json").write_text(
        json.dumps(
            {
                "exportedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
                "loadedFrom": "rag_server.settings.Settings + E2E worker overrides",
                "values": safe_settings_dump(),
                "dataset": {
                    "slug": "long-context-memory-v1",
                    "version": "1.2",
                    "files": {
                        str(p.relative_to(DATASET_DIR)): {"sha256": sha256_file(p), "bytes": p.stat().st_size}
                        for p in sorted(DATASET_DIR.rglob("*")) if p.is_file() and "__pycache__" not in str(p)
                    },
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    # service check
    checks = []
    for url, verify in [
        ("http://localhost:3101/api/health", True),
        ("http://localhost:3007/health", True),
        ("https://localhost:5173/", False),
    ]:
        try:
            async with httpx.AsyncClient(timeout=10, verify=verify) as cli:
                resp = await cli.get(url)
            checks.append({"url": url, "status": resp.status_code, "ok": 200 <= resp.status_code < 400})
        except Exception as exc:
            checks.append({"url": url, "status": None, "ok": False, "error": str(exc)[:200]})
    (ARCHIVE_DIR / "service-check.json").write_text(
        json.dumps({"exportedAt": dt.datetime.now(dt.timezone.utc).isoformat(), "checks": checks}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    # logs
    logs_dir = ARCHIVE_DIR / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    for src, dest_name in [
        (LOG_FILE, "rag-worker-replies-e2e.log"),
        (PREP_LOG_FILE, "rag-worker-prep.log"),
        (PIPELINE_FILL_LOG, "pipeline-fill.log"),
        (PREPARE_LOG, "prepare.log"),
    ]:
        if src.exists():
            (logs_dir / dest_name).write_text(
                redact(src.read_text(encoding="utf-8", errors="ignore")), encoding="utf-8"
            )
    for src, dest_name in [
        (Path("/tmp/rag-http.log"), "rag-http.log"),
        (Path("/Users/jaytu/talqora/logs/ourchat-biz.log"), "biz.log"),
    ]:
        if src.exists():
            content = src.read_text(encoding="utf-8", errors="ignore")
            lines = content.splitlines()[-5000:]
            (logs_dir / dest_name).write_text(redact("\n".join(lines) + "\n"), encoding="utf-8")
    (logs_dir / "README.md").write_text(
        "# 日志存档说明\n\n"
        "- `rag-worker-replies-e2e.log`：录制阶段真实应答 worker 日志（含 43 条 `Agent 已回复` 审计字段，API Key 已脱敏）。\n"
        "- `rag-worker-prep.log`：准备阶段流水线/摘要 worker 日志片段。\n"
        "- `pipeline-fill.log`、`prepare.log`：夹具准备与并行流水线补齐日志。\n"
        "- `rag-http.log`、`biz.log`：末尾 5000 行副本（脱敏）；完整日志仍在宿主机 `/tmp` 与业务仓 `logs/`。\n"
        "- Pulsar broker 日志未纳入本存档；本存档不包含 `.env`、cookie 或任何密钥。\n",
        encoding="utf-8",
    )
    # dataset snapshot
    ds_snap = ARCHIVE_DIR / "dataset-snapshot"
    if ds_snap.exists():
        shutil.rmtree(ds_snap)
    ds_snap.mkdir(parents=True, exist_ok=True)
    for rel in ["dataset.yaml", "README.md", "CHANGELOG.md", "fixtures/instructions.txt", "verify_dataset.py"]:
        src = DATASET_DIR / rel
        dest = ds_snap / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    cases_snap = ds_snap / "cases"
    cases_snap.mkdir(parents=True, exist_ok=True)
    for src in sorted(CASES_DIR.glob("*.jsonl")):
        shutil.copy2(src, cases_snap / src.name)
    # evaluation summary
    model_info = {
        "answer": {
            "model": "deepseek-chat",
            "provider": "DeepSeek",
            "endpoint": "https://api.deepseek.com/v1",
            "temperature": None,
            "max_tokens": 512,
            "used": True,
            "scope": "43 条 E2E 真实群聊 Agent 回复",
        },
        "judge": {
            "model": "qwen-plus",
            "provider": "DashScope",
            "endpoint": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "temperature": 0.0,
            "used": evaluation["judge"]["errorCount"] < 43,
            "scope": "43 条回复四维 LLM 裁判",
            "judge_prompt_version": "LlmJudge.JUDGE_SYSTEM_PROMPT（仓库现行版本）",
        },
        "embedding": {
            "model": "text-embedding-v4",
            "provider": "DashScope",
            "endpoint": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "vector_dim": 1024,
            "used": False,
            "scope": "未调用（本次 E2E 关闭 group_message_index_enabled；Agent 无授权知识库）",
        },
        "pipeline_llm": {
            "model": "deepseek-chat",
            "used": True,
            "scope": "准备阶段历史会话摘要、摘要树叶子/父节点（异步后台 worker）",
        },
    }
    evaluation_out = {
        "runId": f"lctx-e2e-{prepared['runTag']}",
        "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "suite": "long-context-memory-v1-e2e",
        "target": "真实 Agent + 真实浏览器群聊 E2E（Web UI 结构化 @ → biz → rag → 回复渲染）",
        "dataset": {
            "slug": "long-context-memory-v1",
            "version": "1.2",
            "license": "internal-use",
            "caseCount": len(cases),
            "historyTurnsTotal": sum(len(c.get("history") or []) for c in cases),
            "historyCharsTotal": sum(sum(len(str(m.get("content") or "")) for m in (c.get("history") or [])) for c in cases),
        },
        "models": model_info,
        "metrics": evaluation,
        "runInfo": {
            "preparedCases": len(prepared["cases"]),
            "agentId": AGENT_ID,
            "bizBotUserId": BOT_ID,
            "ownerBizUserId": OWNER_ID,
            "fixtureInstructionsSha256": sha256_file(FIXTURE_FILE),
            "workerOverrides": E2E_WORKER_OVERRIDES,
        },
    }
    (ARCHIVE_DIR / "evaluation.json").write_text(json.dumps(evaluation_out, ensure_ascii=False, indent=2), encoding="utf-8")
    # archive README
    (ARCHIVE_DIR / "README.md").write_text(
        "# 原始存档说明\n\n"
        "- `per-case-results.jsonl`：43 条用例的完整逐题结果（问题、回答、规则 checks、LLM 裁判四维与理由、耗时、流水线计数与审计字段）。\n"
        "- `evaluation.json`：运行级指标、模型清单、数据集规模与失败清单。\n"
        "- `db-export.json`：43 个隔离群的 biz 问答消息、rag 覆盖水位、摘要/记忆/分块/线程计数与死信快照。\n"
        "- `config-snapshot.json`：脱敏配置快照与 worker 覆盖项、数据集文件哈希。\n"
        "- `coverage-ready.json`：开始录制前的覆盖率/摘要水位快照。\n"
        "- `raw-e2e-results.json`：浏览器端逐场景耗时、DOM 捕获回复、截图与视频登记。\n"
        "- `dataset-snapshot/`：数据集 manifest、README、fixtures、verify 脚本与 43 条用例快照。\n"
        "- `logs/`：脱敏后的 worker/http/biz 日志片段。\n"
        "- `legacy-attempt-4scenario-20261217/`：历史 4 场景尝试（如有保留，未用于本次结论）。\n"
        "- 所有密钥、cookie、`.env` 均未写入存档；日志中的 API Key 已脱敏。\n",
        encoding="utf-8",
    )
    # SHA256SUMS for archive (excluding itself)
    lines = []
    for p in sorted(ARCHIVE_DIR.rglob("*")):
        if p.is_file() and p.name != "SHA256SUMS" and "legacy-attempt" not in str(p):
            lines.append(f"{sha256_file(p)}  {p.relative_to(ARCHIVE_DIR)}")
    (ARCHIVE_DIR / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-judge", action="store_true")
    args = ap.parse_args()
    cases = load_cases()
    prepared = json.loads(PREPARED_FILE.read_text(encoding="utf-8"))
    biz = await asyncpg.connect(BIZ_DSN)
    rag = await asyncpg.connect(RAG_DSN)
    try:
        states: dict[str, dict[str, Any]] = {}
        for case in cases:
            key = case["case_key"]
            entry = prepared["cases"][key]
            states[key] = await fetch_case_state(biz, rag, key, entry)
            print(
                f"[db] {key} gid={entry['groupId']} answer={len(str((states[key].get('replyMessage') or {}).get('content') or ''))} "
                f"chunks={states[key]['counts']['chunks_active']} nodes={states[key]['counts']['summary_nodes_active']} "
                f"legacy={states[key]['legacySummary']['summarized_through_seq']}",
                flush=True,
            )
    finally:
        await biz.close()
        await rag.close()
    rag_ctx = await asyncpg.connect(RAG_DSN)
    try:
        judge_contexts = await build_judge_contexts(cases, states, rag_ctx)
    finally:
        await rag_ctx.close()
    (ARCHIVE_DIR / "judge-contexts.json").write_text(
        json.dumps(judge_contexts, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    rows = await judge_all(cases, states, prepared, judge_contexts, skip_judge=args.skip_judge)
    with (ARCHIVE_DIR / "per-case-results.jsonl").open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    evaluation = aggregate(rows)
    # 写回带 metrics 的结果，便于报告读取
    with (ARCHIVE_DIR / "per-case-results.jsonl").open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    await export_archive(rows, evaluation, prepared, cases)
    print(
        f"JUDGE_DONE passed={evaluation['passed']}/{evaluation['totalCases']} "
        f"score={evaluation['avgScore']} judgeErrors={evaluation['judge']['errorCount']}",
        flush=True,
    )
    for failure in evaluation["failures"]:
        print(f"FAIL {failure['case_key']} score={failure['score']} reasons={failure['failureReasons']}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
