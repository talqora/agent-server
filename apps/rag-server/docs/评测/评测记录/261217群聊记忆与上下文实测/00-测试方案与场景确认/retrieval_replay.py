#!/usr/bin/env python3
"""离线检索回放：用生产 KnowledgeRetriever.retrieve_for_agent 重放本轮 11 条入站 query，
并对 C1 长消息额外对比「事件截断后的 2000 字 payload」与「完整问题」两种 query。

在 apps/rag-server 目录下执行：uv run python <此脚本>
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from rag_server.context import build_core, close_core
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.retriever import KnowledgeRetriever
from rag_server.settings import get_settings

RECORD_DIR = Path(
    "/Users/jaytu/agent-server/apps/rag-server/docs/评测/评测记录/261217群聊记忆与上下文实测"
)
ARCHIVE = RECORD_DIR / "archive"
SCENARIOS = RECORD_DIR / "00-测试方案与场景确认" / "scenarios.json"


async def main():
    run = json.loads((ARCHIVE / "experiment-run.json").read_text(encoding="utf-8"))
    spec = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    ag = json.loads((ARCHIVE / "db-export" / "rag-agents-kbs.json").read_text(encoding="utf-8"))
    events = [
        json.loads(line)
        for line in (ARCHIVE / "db-export" / "rag-inbound-events.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    agent_id = int(run["agent"]["id"])
    agent_owner = {}
    for a in ag.get("agents", []):
        agent_owner[int(a["id"])] = int(a["owner_user_id"])
    # 用 server_msg_id 对齐事件：先按 conversation/groupId 和 seq 找到 trigger 消息
    biz_msgs = [
        json.loads(line)
        for line in (ARCHIVE / "db-export" / "biz-messages.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    settings = get_settings()
    core = await build_core(settings)
    repo = KnowledgeBaseRepository(core.session_factory)
    retriever = KnowledgeRetriever(repo=repo, llm=core.llm, store=core.knowledge_store)
    top_k = int(getattr(settings, "rag_top_k", 6) or 6)
    rows = []
    summary = {"queries": 0, "actualQueries": 0, "fullQuestionQueries": 0, "errors": 0, "byCase": {}}
    try:
        for sc in spec["scenarios"]:
            group = run["groups"][sc["id"]]
            gid = int(group["id"])
            conv = f"group_{gid}"
            for step in sc.get("steps", []):
                if step.get("type") != "trigger":
                    continue
                case_key = step["caseKey"]
                sender_uid = int(run["users"][step["sender"]]["uid"])
                q_body = step.get("text", "")
                if step.get("longTextGenerator") == "log_3617_tail_question":
                    # 重建与运行脚本一致的 3617 字长消息
                    unit = "运维日志片段：接口平均耗时 120ms，错误率 0.2%，连接池正常，消息堆积 0。\n"
                    tail = "\n\n最后一个问题：APISIX proxy-cache 默认 TTL 是多少秒？"
                    target = 3617
                    body = ""
                    while len(body) + len(unit) < target - len(tail):
                        body += unit
                    remain = target - len(tail) - len(body)
                    if remain > 0:
                        body += unit[:remain]
                    q_body = body + tail
                # 找 trigger DB 消息
                trigger_msgs = [
                    m
                    for m in biz_msgs
                    if m["conversation_id"] == conv
                    and int(m["sender_id"]) == sender_uid
                    and str(m["content"]).strip().endswith(q_body.strip())
                ]
                if not trigger_msgs:
                    raise RuntimeError(f"trigger message missing: {case_key}")
                trigger_msg = sorted(trigger_msgs, key=lambda m: int(m["seq"]))[-1]
                server_msg_id = int(trigger_msg["id"])
                ev = next((e for e in events if int(e["server_msg_id"]) == server_msg_id), None)
                actual_query = str((ev or {}).get("payload", {}).get("content") or "")
                queries = []
                if actual_query:
                    queries.append(("actual_event_payload", actual_query))
                else:
                    queries.append(("scenario_question_fallback", q_body))
                if step.get("longTextGenerator"):
                    queries.append(("full_3617_question", q_body))
                # 对 C2-02 也补一个去掉 mention 前缀的纯问题 query，便于确认检索不是失败主因
                if case_key == "C2-02":
                    queries.append(("question_without_mention", q_body))
                for query_kind, query in queries:
                    t0 = time.perf_counter()
                    try:
                        hits = await retriever.retrieve_for_agent(agent_id, agent_owner.get(agent_id, 116), query, top_k)
                        err = None
                    except Exception as exc:  # noqa: BLE001
                        hits, err = [], f"{type(exc).__name__}: {exc}"
                    ms = round((time.perf_counter() - t0) * 1000, 1)
                    hits_list = [
                        {
                            "rank": i + 1,
                            "score": round(float(getattr(h, "score", 0.0)), 5),
                            "title": str(getattr(h, "title", "")),
                            "chunkId": int(getattr(h, "chunk_id", 0)),
                            "chunkIndex": int(getattr(h, "chunk_index", 0)),
                            "contentLen": len(str(getattr(h, "content", "") or "")),
                            "contentPreview": str(getattr(h, "content", "") or "")[:240],
                        }
                        for i, h in enumerate(hits)
                    ]
                    rec = {
                        "scenarioId": sc["id"],
                        "caseKey": case_key,
                        "queryKind": query_kind,
                        "queryLen": len(query),
                        "queryPreview": query[:160],
                        "agentId": agent_id,
                        "ownerUserId": agent_owner.get(agent_id, 116),
                        "topK": top_k,
                        "elapsedMs": ms,
                        "error": err,
                        "hitCount": len(hits),
                        "hits": hits_list,
                    }
                    rows.append(rec)
                    summary["queries"] += 1
                    if query_kind == "actual_event_payload":
                        summary["actualQueries"] += 1
                    if query_kind in ("full_3617_question", "question_without_mention"):
                        summary["fullQuestionQueries"] += 1
                    if err:
                        summary["errors"] += 1
                    summary["byCase"].setdefault(case_key, []).append(
                        {
                            "queryKind": query_kind,
                            "queryLen": len(query),
                            "hitTitles": [h["title"] for h in hits_list],
                            "error": err,
                        }
                    )
    finally:
        await close_core(core)

    out = ARCHIVE / "retrieval-replay.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (ARCHIVE / "retrieval-replay-summary.json").write_text(
        json.dumps({"runId": run["runId"], "topK": top_k, **summary}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2)[:5000])


if __name__ == "__main__":
    asyncio.run(main())
