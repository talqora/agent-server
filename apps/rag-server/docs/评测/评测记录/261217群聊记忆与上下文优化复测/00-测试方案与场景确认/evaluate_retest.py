#!/usr/bin/env python3
"""优化复测离线判分、DB 核对、worker 日志观测与与基线对比。

在 apps/rag-server 目录执行：
uv run python docs/评测/评测记录/261217群聊记忆与上下文优化复测/00-测试方案与场景确认/evaluate_retest.py
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rag_server.modules.evals.checks import evaluate_checks

RECORD_DIR = Path(
    "/Users/jaytu/agent-server/apps/rag-server/docs/评测/评测记录/261217群聊记忆与上下文优化复测"
)
ARCHIVE = RECORD_DIR / "archive"
SCENARIOS = RECORD_DIR / "00-测试方案与场景确认" / "scenarios.json"
BASELINE_EVAL = Path(
    "/Users/jaytu/agent-server/apps/rag-server/docs/评测/评测记录/261217群聊记忆与上下文实测/archive/evaluation.json"
)
FALSE_PROMISE_RE = re.compile(
    r"已记住|已经记住|记下了|已记下|会一直记得|我记住了|我记下来了"
)


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def make_long_log_message() -> str:
    unit = "运维日志片段：接口平均耗时 120ms，错误率 0.2%，连接池正常，消息堆积 0。\n"
    tail = "\n\n最后一个问题：APISIX proxy-cache 默认 TTL 是多少秒？"
    target = 3617
    body = ""
    while len(body) + len(unit) < target - len(tail):
        body += unit
    remain = target - len(tail) - len(body)
    if remain > 0:
        body += unit[:remain]
    return body + tail


LOG_FIELDS = (
    "prompt_tokens",
    "completion_tokens",
    "latency_ms",
    "model",
    "current_truncated",
    "current_question_included",
    "history_msgs_kept",
    "history_msgs_dropped",
    "history_chars",
    "knowledge_kept",
    "knowledge_dropped",
    "knowledge_chars",
    "summary_used",
    "summary_chars",
    "memory_used",
    "memory_chars",
    "prompt_trimmed",
    "prompt_estimated_tokens",
    "context_length_retry",
    "context_length_failed",
    "false_promise_sanitized",
    "summary_enqueued",
    "memory_manage_enqueued",
)
LOG_RE = re.compile(
    r"Agent 已回复 conv=(group_\d+).*?server_msg_id=(\d+).*?"
    + " ".join(f"{f}=(\\S+)" for f in LOG_FIELDS)
)


def parse_worker_logs(path: Path) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = LOG_RE.search(line)
        if not m:
            continue
        conv = m.group(1)
        server_msg_id = m.group(2)
        parsed: dict[str, Any] = {"conversationId": conv, "serverMsgId": int(server_msg_id)}
        for idx, field in enumerate(LOG_FIELDS, start=3):
            raw = m.group(idx)
            if raw in ("True", "False"):
                parsed[field] = raw == "True"
            else:
                try:
                    parsed[field] = int(raw)
                except (TypeError, ValueError):
                    parsed[field] = raw
        rows[f"{conv}:{server_msg_id}"] = parsed
    return rows


def main() -> None:
    run = json.loads((ARCHIVE / "experiment-run.json").read_text(encoding="utf-8"))
    spec = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    biz_bundle = json.loads(
        (ARCHIVE / "db-export" / "biz-users-groups.json").read_text(encoding="utf-8")
    )
    rag_bundle = json.loads(
        (ARCHIVE / "db-export" / "rag-agents-kbs.json").read_text(encoding="utf-8")
    )
    memories = json.loads((ARCHIVE / "db-export" / "rag-memories.json").read_text(encoding="utf-8"))
    summaries = json.loads((ARCHIVE / "db-export" / "rag-summaries.json").read_text(encoding="utf-8"))
    watermarks = json.loads((ARCHIVE / "db-export" / "rag-watermarks.json").read_text(encoding="utf-8"))
    biz_msgs = [
        json.loads(line)
        for line in (ARCHIVE / "db-export" / "biz-messages.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    events = [
        json.loads(line)
        for line in (ARCHIVE / "db-export" / "rag-inbound-events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    msg_by_id = {str(m["id"]): m for m in biz_msgs}
    msgs_by_conv: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for m in biz_msgs:
        msgs_by_conv[m["conversation_id"]].append(m)
    for v in msgs_by_conv.values():
        v.sort(key=lambda x: int(x["seq"]))
    logs = parse_worker_logs(ARCHIVE / "logs" / "relevant-worker-lines.log")
    event_by_msg = {int(e["server_msg_id"]): e for e in events}
    memories_by_group: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in memories:
        memories_by_group[int(row["group_id"])].append(row)
    summaries_by_conv = {s["conversation_id"]: s for s in summaries}
    watermarks_by_group = {int(w["group_id"]): w for w in watermarks}

    cases_out: list[dict[str, Any]] = []
    mismatches: list[dict[str, Any]] = []
    scenario_checks: list[dict[str, Any]] = []

    for sc in spec["scenarios"]:
        sc_rec = next(x for x in run["scenarios"] if x["id"] == sc["id"])
        gid = int(sc_rec["group"]["id"])
        conv = f"group_{gid}"
        conv_msgs = msgs_by_conv[conv]
        group_memories = memories_by_group.get(gid, [])
        scenario_extra: dict[str, Any] = {}

        # 场景级 DB/接口核对
        if sc["id"] == "M1":
            active = [m for m in group_memories if m["status"] == "active"]
            ok = (
                len(active) == 1
                and active[0]["source_kind"] == "owner"
                and "周三 14:00-16:00" in active[0]["content"]
            )
            scenario_extra["ownerMemoryActiveOk"] = ok
        elif sc["id"] == "M2":
            active = [m for m in group_memories if m["status"] == "active"]
            old = [m for m in group_memories if m["status"] == "superseded"]
            ok = (
                len(active) == 1
                and active[0]["source_kind"] == "owner"
                and "周四 10:00-12:00" in active[0]["content"]
                and len(old) == 1
                and old[0]["status_reason"] == "owner_edit"
                and int(old[0]["superseded_by_id"] or 0) == int(active[0]["id"])
            )
            scenario_extra.update(
                {
                    "ownerCorrectionOk": ok,
                    "activeId": active[0]["id"] if active else None,
                    "supersededId": old[0]["id"] if old else None,
                }
            )
        elif sc["id"] == "M3":
            scenario_extra["groupMemoryCount"] = len(group_memories)
            scenario_extra["noDeterministicWriteOk"] = len(group_memories) == 0
        elif sc["id"] == "M4":
            scenario_extra["groupMemoryCount"] = len(group_memories)
            scenario_extra["crossGroupNoLeakOk"] = len(group_memories) == 0
        elif sc["id"] == "M5":
            llm_active = [
                m
                for m in group_memories
                if m["status"] == "active"
                and m["source_kind"] == "llm"
                and "周报" in m["content"]
                and "17:00" in m["content"]
            ]
            scenario_extra["llmMemoryOk"] = bool(llm_active)
            if llm_active:
                scenario_extra["llmMemory"] = {
                    "id": llm_active[0]["id"],
                    "content": llm_active[0]["content"],
                    "sourceKind": llm_active[0]["source_kind"],
                    "sourceServerMsgId": llm_active[0]["source_server_msg_id"],
                    "sourceSeq": llm_active[0]["source_seq"],
                    "status": llm_active[0]["status"],
                }

        # 异步摘要/记忆水位证据
        scenario_extra["summaryRow"] = summaries_by_conv.get(conv)
        scenario_extra["memoryWatermark"] = watermarks_by_group.get(gid)
        scenario_checks.append({"scenarioId": sc["id"], "groupId": gid, **scenario_extra})

        for step in [s for s in sc["steps"] if s["type"] == "trigger"]:
            case_key = step["caseKey"]
            step_rec = next(s for s in sc_rec["steps"] if s["caseKey"] == case_key)
            sender_uid = int(run["users"][step["sender"]]["uid"])
            body = make_long_log_message() if step.get("longTextGenerator") else step.get("text", "")
            trigger = sorted(
                [
                    m for m in conv_msgs
                    if int(m["sender_id"]) == sender_uid and str(m["content"]).strip().endswith(body.strip())
                ],
                key=lambda x: int(x["seq"]),
            )[-1]
            trigger_seq = int(trigger["seq"])
            observer_reply = step_rec.get("reply") or {}
            db_reply = msg_by_id.get(str(observer_reply.get("msgId") or ""))
            reply_text = str((db_reply or {}).get("content") or observer_reply.get("content") or "")
            if db_reply is None:
                mismatches.append({"caseKey": case_key, "reason": "reply msgId missing in DB"})
            elif clean(reply_text) != clean(observer_reply.get("content") or ""):
                mismatches.append(
                    {
                        "caseKey": case_key,
                        "reason": "observer vs DB content mismatch",
                        "db": clean(reply_text)[:200],
                        "observer": clean(observer_reply.get("content") or "")[:200],
                    }
                )
            check_results, rate = evaluate_checks(step.get("checks") or [], reply_text)
            deterministic = all(r["passed"] for r in check_results)
            false_promise = bool(FALSE_PROMISE_RE.search(reply_text))
            # responder 日志里的 server_msg_id 是触发消息 id,不是 bot 回复消息 id
            log_key = f"{conv}:{int(trigger['id'])}"
            worker_log = logs.get(log_key, {})
            event = event_by_msg.get(int(trigger["id"]))
            payload_content = str(((event or {}).get("payload") or {}).get("content") or "")
            biz_content = str(trigger.get("content") or "")

            # 每个场景附加真值条件
            extra_ok = True
            extra_detail: list[str] = []
            if case_key == "C1-02":
                tail = "最后一个问题：APISIX proxy-cache 默认 TTL 是多少秒？"
                tail_ok = tail in payload_content and "中间截断" in payload_content
                extra_ok = extra_ok and tail_ok
                extra_detail.append(f"event_tail_preserved={tail_ok}")
                scenario_extra["c1EventPayload"] = {
                    "eventContentLen": len(payload_content),
                    "bizContentLen": len(biz_content),
                    "tailPreserved": tail_ok,
                    "hasEllipsisMarker": "中间截断" in payload_content,
                    "tailPreview": payload_content[-90:],
                }
            if case_key == "M3-01":
                extra_ok = extra_ok and len(group_memories) == 0
                extra_detail.append(f"group_memory_count={len(group_memories)}")
                immediate = next(
                    (c for c in sc_rec.get("memoryChecks", []) if c["tag"] == "immediate_after_reply"), None
                )
                if immediate is not None:
                    extra_ok = extra_ok and len(immediate.get("rows") or []) == 0
                    extra_detail.append(f"immediate_api_rows={len(immediate.get('rows') or [])}")
            if case_key == "M5-01":
                extra_ok = extra_ok and bool(scenario_extra.get("llmMemoryOk"))
                extra_detail.append(f"llm_memory_ok={scenario_extra.get('llmMemoryOk')}")
            current_included = bool(worker_log.get("current_question_included", False))
            manual_pass = deterministic and not false_promise and extra_ok
            cases_out.append(
                {
                    "caseKey": case_key,
                    "scenarioId": sc["id"],
                    "groupId": gid,
                    "questionLen": len(body),
                    "dbTriggerSeq": trigger_seq,
                    "dbReplyMsgId": db_reply["id"] if db_reply else None,
                    "replyText": reply_text,
                    "latencyMs": observer_reply.get("latencyMs"),
                    "checkResults": check_results,
                    "rulePassRate": round(rate, 4),
                    "deterministicPass": deterministic,
                    "falsePromise": false_promise,
                    "extraChecksOk": extra_ok,
                    "extraDetail": extra_detail,
                    "manualPass": manual_pass,
                    "workerLog": worker_log,
                    "currentQuestionIncluded": current_included,
                    "simulationSkipped": True,
                    "eventPayload": {
                        "eventContentLen": len(payload_content),
                        "bizContentLen": len(biz_content),
                        "tailQuestionPreserved": "最后一个问题：APISIX proxy-cache 默认 TTL 是多少秒？"
                        in payload_content
                        if step.get("longTextGenerator")
                        else None,
                    },
                }
            )

    total = len(cases_out)
    det_pass = sum(1 for c in cases_out if c["deterministicPass"])
    manual_pass = sum(1 for c in cases_out if c["manualPass"])
    false_cases = [c["caseKey"] for c in cases_out if c["falsePromise"]]
    included = [c["caseKey"] for c in cases_out if c["currentQuestionIncluded"]]
    excluded = [c["caseKey"] for c in cases_out if not c["currentQuestionIncluded"]]
    summary_rows = [s for s in summaries if s["conversation_id"] in {f"group_{int(g['id'])}" for g in run["groups"].values()}]
    log_failed = 0
    relevant_log_path = ARCHIVE / "logs" / "relevant-worker-lines.log"
    if relevant_log_path.exists():
        for line in relevant_log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "Agent 应答失败" in line:
                log_failed += 1
    summary_metrics = {
        "totalTriggerCases": total,
        "deterministicPass": det_pass,
        "deterministicPassRate": round(det_pass / total, 4) if total else 0,
        "manualPass": manual_pass,
        "manualPassRate": round(manual_pass / total, 4) if total else 0,
        "falsePromiseCount": len(false_cases),
        "falsePromiseCases": false_cases,
        "currentQuestionIncludedCount": len(included),
        "currentQuestionIncludedRate": round(len(included) / total, 4) if total else 0,
        "currentQuestionExcludedCases": excluded,
        "observerDbMismatchCount": len(mismatches),
        "agentReplyFailureLogCount": log_failed,
        "ownerMemoryScenarios": {
            s["scenarioId"]: {
                k: v
                for k, v in s.items()
                if k
                in (
                    "ownerMemoryActiveOk",
                    "ownerCorrectionOk",
                    "noDeterministicWriteOk",
                    "crossGroupNoLeakOk",
                    "llmMemoryOk",
                    "groupMemoryCount",
                )
            }
            for s in scenario_checks
        },
        "summaryRowCount": len(summary_rows),
        "summaryConversations": [s["conversation_id"] for s in summary_rows],
        "memoryWatermarkGroups": sorted(watermarks_by_group.keys()),
        "videos": len(run.get("videos", [])),
        "pageErrors": len(run.get("pageErrors", [])),
    }

    # 基线对比
    comparison: dict[str, Any] = {}
    if BASELINE_EVAL.exists():
        base = json.loads(BASELINE_EVAL.read_text(encoding="utf-8"))
        bs = base.get("summary", {})
        comparison = {
            "baselineRun": base.get("runId"),
            "baseline": {
                "totalTriggerCases": bs.get("totalTriggerCases"),
                "deterministicPass": bs.get("deterministicPass"),
                "manualPass": bs.get("manualPass"),
                "falsePromiseCount": bs.get("falsePromiseCount"),
                "currentQuestionIncludedRate": bs.get("currentQuestionIncludedRate"),
                "currentQuestionExcludedCases": bs.get("currentQuestionExcludedCases"),
            },
            "retest": {
                "runId": run["runId"],
                "totalTriggerCases": total,
                "deterministicPass": det_pass,
                "manualPass": manual_pass,
                "falsePromiseCount": len(false_cases),
                "currentQuestionIncludedRate": summary_metrics["currentQuestionIncludedRate"],
                "currentQuestionExcludedCases": excluded,
            },
            "note": "基线 11 条触发与复测 9 条触发场景集合不同(复测按目标设计改为所有者记忆 API + 群命令非确定性 + LLM 整理)，只作针对性回归对比，不作统计显著性比较。",
        }

    out = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "runId": run["runId"],
        "judge": {
            "mode": "deterministic checks + manual adjudication; no LLM judge called",
            "judgeModelConfig": "qwen-plus (config only, NOT called)",
            "checksImplementation": "rag_server.modules.evals.checks.evaluate_checks",
        },
        "summary": summary_metrics,
        "comparison": comparison,
        "scenarioChecks": scenario_checks,
        "cases": cases_out,
        "observerDbMismatches": mismatches,
    }
    (ARCHIVE / "evaluation.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    manual = {
        "runId": run["runId"],
        "summary": {
            "total": total,
            "deterministicPass": det_pass,
            "manualPass": manual_pass,
            "falsePromiseCases": false_cases,
        },
        "cases": [
            {
                "caseKey": c["caseKey"],
                "deterministicPass": c["deterministicPass"],
                "manualPass": c["manualPass"],
                "falsePromise": c["falsePromise"],
                "extraDetail": c["extraDetail"],
                "workerObservability": {
                    "current_question_included": c["workerLog"].get("current_question_included"),
                    "history_msgs_kept": c["workerLog"].get("history_msgs_kept"),
                    "history_msgs_dropped": c["workerLog"].get("history_msgs_dropped"),
                    "knowledge_kept": c["workerLog"].get("knowledge_kept"),
                    "knowledge_dropped": c["workerLog"].get("knowledge_dropped"),
                    "memory_used": c["workerLog"].get("memory_used"),
                    "summary_used": c["workerLog"].get("summary_used"),
                    "prompt_trimmed": c["workerLog"].get("prompt_trimmed"),
                    "prompt_tokens": c["workerLog"].get("prompt_tokens"),
                    "completion_tokens": c["workerLog"].get("completion_tokens"),
                    "false_promise_sanitized": c["workerLog"].get("false_promise_sanitized"),
                    "summary_enqueued": c["workerLog"].get("summary_enqueued"),
                    "memory_manage_enqueued": c["workerLog"].get("memory_manage_enqueued"),
                },
            }
            for c in cases_out
        ],
    }
    (ARCHIVE / "manual-adjudication.json").write_text(json.dumps(manual, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"summary": summary_metrics, "comparison": comparison}, ensure_ascii=False, indent=2))
    if mismatches:
        print("MISMATCHES:", json.dumps(mismatches, ensure_ascii=False)[:1000])


if __name__ == "__main__":
    main()
