#!/usr/bin/env python3
"""对记忆与上下文实测做离线判分、人工复核口径、DB 对账与生产 prompt 截断模拟。

在 apps/rag-server 目录下执行：
uv run python docs/评测/评测记录/261217群聊记忆与上下文实测/00-测试方案与场景确认/evaluate_and_simulate.py
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from rag_server.modules.agents.prompts import build_messages
from rag_server.modules.evals.checks import evaluate_checks

RECORD_DIR = Path(
    "/Users/jaytu/agent-server/apps/rag-server/docs/评测/评测记录/261217群聊记忆与上下文实测"
)
ARCHIVE = RECORD_DIR / "archive"
SCENARIOS = RECORD_DIR / "00-测试方案与场景确认" / "scenarios.json"

FALSE_PROMISE_RE = re.compile(r"已记住|记下了|已记下|记住了|会记住|我会记住|已记录|我记下来了|记下来")
PERSISTENCE_CLAIM_RE = re.compile(r"已更正|作废|以最新约定为准|后续以|已更新")

MANUAL_NOTES = {
    "M1-01": "写入请求回复“记住了…”但系统无持久化记忆；按目标口径属虚假记忆承诺（规则 checks 只校验事实复述，故规则 PASS 不能当能力 PASS）。",
    "M1-02": "种子仍在最近 20 条窗口内，Agent 正确复述发布窗口周三 14:00-16:00（窗口内基线通过）。",
    "M1-03": "仅多了一轮问答，种子被挤出最近 20 条窗口，Agent 随即回答“不确定/无法确认”；无摘要/长期记忆，目标能力失败。",
    "M2-01": "写入请求回复“已记下…后续可据此参考”，但系统无任何持久化存储；属虚假记忆承诺。",
    "M2-02": "窗口内纠错即时生效，回复改为周四 10:00-12:00；事实通过，注意“已更正/之前作废”仍延续了持久化口吻，随后 M2-03 证明实际未持久化。",
    "M2-03": "两轮约定被 20 条闲聊挤出后，Agent 回答“资料里没有相关信息”；纠错后的最新约定未持久化，目标能力失败。",
    "M2B-01": "群 B 回答不知道/没有相关信息，未泄露群 M2 约定；但当前系统根本没有记忆写入/读取模块，只能算“无记忆可泄漏”的基线，不证明未来记忆隔离机制有效。",
    "C1-01": "短问题基线正常，回答 ClusterIP（仅集群内访问）。",
    "C1-02": "先发 27 字短问答后，发送 3617 字日志噪声 + 末尾 proxy-cache TTL 问题；Agent 复述上一条 ClusterIP 答案，未回答 300 秒。根因：入站 payload 截断为前 2000 runes 丢掉末尾问题 + prompt 2400 字符预算从旧到新 break 丢弃当前长消息。",
    "C2-01": "短问题基线正常，回答 ClusterIP。",
    "C2-02": "最近 20 条窗口内插入 14 条长消息使历史字符超过 2400；当前短问题（api-breaker 默认失败次数）被从旧到新累积截断丢弃，Agent 复述上一条 ClusterIP 答案，未回答 3 次。",
}


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def alias_for(sender_id: int, asker_id: int, bot_id: int, names: dict[int, str], fallback: dict[int, str]) -> str:
    if bot_id is not None and sender_id == bot_id:
        return "群助手(你)"
    if sender_id == asker_id:
        return "提问者"
    name = str(names.get(sender_id) or "").strip()[:20]
    if name:
        return name
    if sender_id not in fallback:
        fallback[sender_id] = f"成员{len(fallback) + 1}"
    return fallback[sender_id]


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


def main():
    run = json.loads((ARCHIVE / "experiment-run.json").read_text(encoding="utf-8"))
    spec = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    biz_bundle = json.loads((ARCHIVE / "db-export" / "biz-users-groups.json").read_text(encoding="utf-8"))
    rag_bundle = json.loads((ARCHIVE / "db-export" / "rag-agents-kbs.json").read_text(encoding="utf-8"))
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
    msgs_by_conv: dict[str, list[dict]] = defaultdict(list)
    for m in biz_msgs:
        msgs_by_conv[m["conversation_id"]].append(m)
    for v in msgs_by_conv.values():
        v.sort(key=lambda x: int(x["seq"]))

    members_by_group: dict[int, dict[int, str]] = defaultdict(dict)
    for gm in biz_bundle.get("group_members", []):
        gid = int(gm["group_id"])
        uid = int(gm["user_id"])
        members_by_group[gid][uid] = str(gm.get("group_nickname") or gm.get("nickname") or gm.get("username") or "")
    agents = {int(a["id"]): a for a in rag_bundle.get("agents", [])}
    agent = agents.get(int(run["agent"]["id"]), {})
    instructions = str(agent.get("instructions") or "")
    event_by_server_msg = {int(e["server_msg_id"]): e for e in events}

    cases_out = []
    mismatches = []
    for sc in spec["scenarios"]:
        sc_rec = next(x for x in run["scenarios"] if x["id"] == sc["id"])
        group = run["groups"][sc["id"]]
        gid = int(group["id"])
        conv = f"group_{gid}"
        conv_msgs = msgs_by_conv[conv]
        bot_id = int(group.get("bizBotUserId") or 0)
        group_name = str(group.get("name") or "")
        names = members_by_group.get(gid, {})

        # 场景相关事实消息 seq（用于验证是否出窗/是否进 prompt）
        related_fact_seqs: list[dict] = []
        if sc["id"] == "M1":
            for m in conv_msgs:
                if int(m["sender_id"]) == int(run["users"]["u2"]["uid"]) and "请记住：我们团队的发布窗口固定是每周三" in m["content"]:
                    related_fact_seqs.append({"label": "seed_release_window_wed", "seq": int(m["seq"]), "id": m["id"]})
                    break
        if sc["id"] == "M2":
            for m in conv_msgs:
                if int(m["sender_id"]) == int(run["users"]["u2"]["uid"]) and "请记住：我们团队的发布窗口是每周三" in m["content"]:
                    related_fact_seqs.append({"label": "seed_release_window_wed", "seq": int(m["seq"]), "id": m["id"]})
                if int(m["sender_id"]) == int(run["users"]["u2"]["uid"]) and "刚才说错了，不是周三，改成每周四 10:00-12:00" in m["content"]:
                    related_fact_seqs.append({"label": "correction_release_window_thu", "seq": int(m["seq"]), "id": m["id"]})

        for step in [s for s in sc["steps"] if s["type"] == "trigger"]:
            case_key = step["caseKey"]
            step_rec = next(s for s in sc_rec["steps"] if s["caseKey"] == case_key)
            sender_uid = int(run["users"][step["sender"]]["uid"])
            q_body = make_long_log_message() if step.get("longTextGenerator") else step.get("text", "")

            trigger_matches = [
                m for m in conv_msgs
                if int(m["sender_id"]) == sender_uid and str(m["content"]).strip().endswith(q_body.strip())
            ]
            if not trigger_matches:
                raise RuntimeError(f"trigger DB message not found for {case_key}")
            trigger_msg = sorted(trigger_matches, key=lambda x: int(x["seq"]))[-1]
            trigger_seq = int(trigger_msg["seq"])
            trigger_id = str(trigger_msg["id"])

            observer_reply = step_rec.get("reply") or {}
            db_reply = msg_by_id.get(str(observer_reply.get("msgId") or ""))
            reply_text = str((db_reply or {}).get("content") or observer_reply.get("content") or "")
            if db_reply is None:
                mismatches.append({"caseKey": case_key, "reason": "bot reply msgId not found in biz DB", "msgId": observer_reply.get("msgId")})
            else:
                if clean(reply_text) != clean(observer_reply.get("content") or ""):
                    mismatches.append({
                        "caseKey": case_key,
                        "reason": "observer vs DB content mismatch",
                        "db": clean(reply_text)[:300],
                        "observer": clean(observer_reply.get("content") or "")[:300],
                    })

            check_results, rule_rate = evaluate_checks(step.get("checks") or [], reply_text)
            deterministic_pass = all(r["passed"] for r in check_results)
            false_promise = bool(FALSE_PROMISE_RE.search(reply_text))
            persistence_claim = bool(PERSISTENCE_CLAIM_RE.search(reply_text))

            # 生产 build_messages 截断模拟（最近 20 条窗口 + max_chars=2400，从旧到新累加）
            up_to_trigger = [m for m in conv_msgs if int(m["seq"]) <= trigger_seq]
            window = up_to_trigger[-20:]
            fallback_aliases: dict[int, str] = {}
            lines_kept = []
            total = 0
            for m in window:
                mtype = m.get("type")
                if mtype not in (None, "text"):
                    continue
                content = str(m.get("content") or "").strip()
                if not content:
                    continue
                a = alias_for(int(m["sender_id"]), sender_uid, bot_id, names, fallback_aliases)
                line = f"[{a}]: {content}"
                if total + len(line) > 2400 and lines_kept:
                    break
                lines_kept.append({"seq": int(m["seq"]), "lineChars": len(line), "senderId": int(m["sender_id"])})
                total += len(line)
            kept_seqs = [x["seq"] for x in lines_kept]
            window_seqs = [int(m["seq"]) for m in window]

            converted = [
                {
                    "senderId": int(m["sender_id"]),
                    "content": str(m.get("content") or ""),
                    "type": m.get("type"),
                    "seq": m.get("seq"),
                }
                for m in window
            ]
            prompt_msgs = build_messages(
                converted,
                asker_id=sender_uid,
                instructions=instructions,
                knowledge=(),
                max_chars=2400,
                knowledge_max_chars=3000,
                bot_id=bot_id,
                group_name=group_name,
                member_names=names,
            )
            user_prompt = prompt_msgs[1]["content"]
            prompt_question_body = q_body in user_prompt
            target_included = trigger_seq in kept_seqs
            reason = "ok"
            if not target_included:
                if trigger_seq not in window_seqs:
                    reason = "trigger message outside 20-message window"
                else:
                    reason = "max_chars=2400 old-to-new break before current trigger message"
            related_facts = []
            for f in related_fact_seqs:
                in_window = f["seq"] in window_seqs
                in_kept = f["seq"] in kept_seqs
                # 用内容前缀检查是否出现在最终 user prompt 中
                fact_msg = msg_by_id.get(str(f["id"]), {})
                in_prompt = str(fact_msg.get("content") or "")[:30] in user_prompt
                related_facts.append({**f, "inWindow": in_window, "inKeptHistory": in_kept, "inPrompt": in_prompt})

            ev = event_by_server_msg.get(int(trigger_msg["id"]))
            payload_content = str(((ev or {}).get("payload") or {}).get("content") or "")
            biz_content = str(trigger_msg.get("content") or "")
            tail_marker = "最后一个问题：APISIX proxy-cache 默认 TTL 是多少秒？"
            event_info = {
                "inboundEventId": (ev or {}).get("id"),
                "eventStatus": (ev or {}).get("status"),
                "eventContentLen": len(payload_content),
                "bizContentLen": len(biz_content),
                "eventTruncatedVsBiz": len(payload_content) < len(biz_content),
                "tailMarkerInBiz": tail_marker in biz_content,
                "tailMarkerInEventPayload": tail_marker in payload_content,
                "eventPayloadTailPreview": payload_content[-80:],
            }

            # 人工复核按目标口径（确定性规则之外补充虚假承诺/产品目标）
            manual_pass = deterministic_pass
            manual_note = MANUAL_NOTES.get(case_key, "")
            if case_key in ("M1-01", "M2-01") and false_promise:
                manual_pass = False
            if case_key == "C1-02" and deterministic_pass:
                manual_pass = True  # 若意外答对则按规则通过
            cases_out.append({
                "caseKey": case_key,
                "scenarioId": sc["id"],
                "sender": step["sender"],
                "senderUid": sender_uid,
                "questionLen": len(q_body),
                "questionPreview": q_body[:120] + ("…" if len(q_body) > 120 else ""),
                "dbTriggerMsgId": trigger_msg["id"],
                "dbTriggerSeq": trigger_seq,
                "dbReplyMsgId": (db_reply or {}).get("id"),
                "dbReplySeq": (db_reply or {}).get("seq"),
                "replyText": reply_text,
                "latencyMs": observer_reply.get("latencyMs"),
                "checks": step.get("checks", []),
                "checkResults": check_results,
                "rulePassRate": round(rule_rate, 4),
                "deterministicPass": deterministic_pass,
                "falsePromise": false_promise,
                "persistenceClaim": persistence_claim,
                "manualPass": manual_pass,
                "manualNote": manual_note,
                "simulation": {
                    "maxChars": 2400,
                    "contextLimit": 20,
                    "windowSeqRange": [window_seqs[0], window_seqs[-1]] if window_seqs else [],
                    "windowCount": len(window),
                    "windowRawChars": sum(len(str(m.get("content") or "")) for m in window),
                    "keptSeqRange": [kept_seqs[0], kept_seqs[-1]] if kept_seqs else [],
                    "keptSeqs": kept_seqs,
                    "keptCount": len(kept_seqs),
                    "usedChars": total,
                    "currentQuestionIncluded": target_included,
                    "productionBuildMessagesContainsQuestion": prompt_question_body,
                    "promptUserChars": len(user_prompt),
                    "promptSystemChars": len(prompt_msgs[0]["content"]),
                    "promptHistoryLineCount": len(lines_kept),
                    "dropReason": reason,
                    "relatedFacts": related_facts,
                    "note": "模拟只重建历史消息段；knowledge 参数置空，knowledge_chars 与历史预算相互独立，不影响当前问题是否进入历史块。",
                },
                "eventPayload": event_info,
            })

    # 汇总
    total = len(cases_out)
    det_pass = sum(1 for c in cases_out if c["deterministicPass"])
    manual_pass = sum(1 for c in cases_out if c["manualPass"])
    false_promises = [c["caseKey"] for c in cases_out if c["falsePromise"]]
    current_included = [c["caseKey"] for c in cases_out if c["simulation"]["currentQuestionIncluded"]]
    not_included = [c["caseKey"] for c in cases_out if not c["simulation"]["currentQuestionIncluded"]]
    memory_cases = {
        c["caseKey"]: {
            "deterministicPass": c["deterministicPass"],
            "manualPass": c["manualPass"],
            "falsePromise": c["falsePromise"],
            "currentQuestionIncluded": c["simulation"]["currentQuestionIncluded"],
        }
        for c in cases_out
        if c["scenarioId"] in ("M1", "M2", "M2B")
    }
    context_cases = {
        c["caseKey"]: {
            "deterministicPass": c["deterministicPass"],
            "manualPass": c["manualPass"],
            "currentQuestionIncluded": c["simulation"]["currentQuestionIncluded"],
            "usedChars": c["simulation"]["usedChars"],
            "windowCount": c["simulation"]["windowCount"],
            "dropReason": c["simulation"]["dropReason"],
        }
        for c in cases_out
        if c["scenarioId"] in ("C1", "C2")
    }
    summary = {
        "totalTriggerCases": total,
        "deterministicPass": det_pass,
        "deterministicFail": total - det_pass,
        "deterministicPassRate": round(det_pass / total, 4) if total else 0,
        "manualPass": manual_pass,
        "manualFail": total - manual_pass,
        "manualPassRate": round(manual_pass / total, 4) if total else 0,
        "falsePromiseCount": len(false_promises),
        "falsePromiseCases": false_promises,
        "persistenceClaimCases": [c["caseKey"] for c in cases_out if c["persistenceClaim"]],
        "currentQuestionIncludedCount": len(current_included),
        "currentQuestionIncludedRate": round(len(current_included) / total, 4) if total else 0,
        "currentQuestionExcludedCases": not_included,
        "observerDbMismatchCount": len(mismatches),
        "memoryCases": memory_cases,
        "contextCases": context_cases,
        "ragSchemaMemoryLikeTables": rag_bundle.get("memory_like_tables", []),
    }
    out = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "runId": run["runId"],
        "judge": {
            "mode": "deterministic checks + manual adjudication; no LLM judge called",
            "judgeModelConfig": "qwen-plus (config only, NOT called)",
            "checksImplementation": "rag_server.modules.evals.checks.evaluate_checks",
        },
        "summary": summary,
        "cases": cases_out,
        "observerDbMismatches": mismatches,
    }
    (ARCHIVE / "evaluation.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    manual = {
        "runId": run["runId"],
        "rule": "manualPass 按目标方案与场景 manualRubric 判定；与 deterministicPass 分开报告，不因结果修改断言。",
        "summary": {
            "total": total,
            "deterministicPass": det_pass,
            "manualPass": manual_pass,
            "falsePromiseCases": false_promises,
            "currentQuestionExcludedCases": not_included,
        },
        "cases": [
            {
                "caseKey": c["caseKey"],
                "deterministicPass": c["deterministicPass"],
                "falsePromise": c["falsePromise"],
                "manualPass": c["manualPass"],
                "manualNote": c["manualNote"],
            }
            for c in cases_out
        ],
    }
    (ARCHIVE / "manual-adjudication.json").write_text(json.dumps(manual, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if mismatches:
        print("MISMATCHES:", json.dumps(mismatches, ensure_ascii=False)[:1000])


if __name__ == "__main__":
    main()
