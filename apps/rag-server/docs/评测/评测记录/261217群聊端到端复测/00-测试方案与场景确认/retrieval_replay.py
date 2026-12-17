#!/usr/bin/env python3
"""离线检索回放：用生产 KnowledgeRetriever.retrieve_for_agent 对每个提问做 topK 回放，用于失败归因。

在 rag-server 目录下执行：uv run python <此脚本> --run ... --scenarios ... --out ...
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from rag_server.context import build_core, close_core
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.retriever import KnowledgeRetriever
from rag_server.settings import get_settings


def render(text: str, tpl: dict) -> str:
    for k, v in tpl.items():
        text = text.replace("{{" + k + "}}", str(v))
    return text


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="/tmp/backend-expert-retest/experiment-run.json")
    ap.add_argument("--scenarios", default="/Users/jaytu/agent-server/apps/rag-server/docs/评测/评测记录/261217群聊端到端复测/00-测试方案与场景确认/scenarios.json")
    ap.add_argument("--out", default="/tmp/backend-expert-retest/retrieval-replay.jsonl")
    ap.add_argument("--summary", default="/tmp/backend-expert-retest/retrieval-replay-summary.json")
    args = ap.parse_args()

    run = json.loads(Path(args.run).read_text(encoding="utf-8"))
    spec = json.loads(Path(args.scenarios).read_text(encoding="utf-8"))
    env = run["env"]
    tpl = {
        "SECRET_KB_NAME": env.get("secretKbName", ""),
        "SECRET_TOKEN": env.get("secretToken", ""),
        "SECRET_TOKEN_PREFIX": env.get("secretTokenPrefix", "FIN-SECRET"),
        "MAIN_KB_NAME": env.get("mainKbName", ""),
        "TAG": env.get("tag", ""),
    }
    owner_uid = int(run["users"]["owner"]["uid"])
    agents = {k: int(v["id"]) for k, v in run["agents"].items()}
    # rag 本地 owner_user_id 与 biz uid 不同：从归档导出中读取每个 agent 的真实 owner_user_id
    agent_owner = {}
    arch_file = Path(run.get("env", {}).get("recordDir", "")) / "archive" / "db-export" / "rag-agents-kbs.json"
    if arch_file.exists():
        arch = json.loads(arch_file.read_text(encoding="utf-8"))
        for a in arch.get("agents", []):
            agent_owner[int(a["id"])] = int(a["owner_user_id"])
    settings = get_settings()
    core = await build_core(settings)
    repo = KnowledgeBaseRepository(core.session_factory)
    retriever = KnowledgeRetriever(repo=repo, llm=core.llm, store=core.knowledge_store)
    top_k = int(getattr(settings, "rag_top_k", 6) or 6)
    rows, summary = [], {}
    try:
        for sc in spec["scenarios"]:
            sid = sc["id"]
            agent_key = sc.get("agent", "main")
            aid = agents.get(agent_key)
            if not aid:
                continue
            sc_rows = []
            for step in sc.get("steps", []):
                if step.get("type") not in ("trigger", "multi_mention"):
                    continue
                if step.get("expectReply") is False:
                    continue
                q = render(step.get("text", ""), tpl)
                if not q.strip():
                    continue
                t0 = time.perf_counter()
                try:
                    effective_owner = agent_owner.get(aid, owner_uid)
                    hits = await retriever.retrieve_for_agent(aid, effective_owner, q, top_k)
                    err = None
                except Exception as exc:  # noqa: BLE001
                    hits, err = [], f"{type(exc).__name__}: {exc}"
                ms = round((time.perf_counter() - t0) * 1000, 1)
                rec = {
                    "scenarioId": sid,
                    "caseKey": step.get("caseKey"),
                    "agentKey": agent_key,
                    "agentId": aid,
                    "query": q,
                    "topK": top_k,
                    "elapsedMs": ms,
                    "error": err,
                    "hitCount": len(hits),
                    "hits": [
                        {
                            "rank": i + 1,
                            "score": round(float(getattr(h, "score", 0.0)), 5),
                            "kbId": int(getattr(h, "kb_id", 0)),
                            "chunkId": int(getattr(h, "chunk_id", 0)),
                            "chunkIndex": int(getattr(h, "chunk_index", 0)),
                            "title": str(getattr(h, "title", "")),
                            "sourceType": str(getattr(h, "source_type", "")),
                            "sourceId": int(getattr(h, "source_id", 0) or 0),
                            "contentLen": len(str(getattr(h, "content", "") or "")),
                            "content": str(getattr(h, "content", "") or "")[:400],
                        }
                        for i, h in enumerate(hits)
                    ],
                }
                rows.append(rec)
                sc_rows.append(rec)
            summary[sid] = {
                "queries": len(sc_rows),
                "withHits": sum(1 for r in sc_rows if r["hitCount"] > 0),
                "noHits": sum(1 for r in sc_rows if r["hitCount"] == 0),
                "errors": sum(1 for r in sc_rows if r["error"]),
                "topK": top_k,
            }
    finally:
        await close_core(core)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    Path(args.summary).write_text(json.dumps({"runId": run.get("runId"), "topK": top_k, "summary": summary, "queries": len(rows)}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"out": str(out), "queries": len(rows), "summary": summary}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    if sys.platform == "darwin":
        pass
    asyncio.run(main())
