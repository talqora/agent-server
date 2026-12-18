#!/usr/bin/env python3
"""补充验证 CTX-MT-16 的 LLM 后台自主记忆整理（真实 API → Pulsar → worker MemoryManagerService → rag.agent_memories）。

说明：主评测的 43 条回复使用已落库的 memory_seed 夹具；本脚本另建一个隔离群并只灌历史（不预置记忆），
调用真实 `POST /api/agents/42/memories/consolidate`，检查 worker 是否按 expected_memory_ops 沉淀巡检约定。
运行前 worker 需带 GROUP_AGENT_MEMORY_BATCH_MESSAGES=2000、GROUP_AGENT_MEMORY_BATCH_CHARS=200000。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import time
from pathlib import Path
from typing import Any

import asyncpg
import httpx

HERE = Path(__file__).resolve().parent
RECORD_DIR = HERE.parent
ARCHIVE = RECORD_DIR / "archive"
DATASET = HERE.parents[4] / "eval_datasets" / "long-context-memory-v1" / "cases" / "multi_turn.jsonl"
BIZ_DSN = "postgresql://postgres:postgres@localhost:5432/our_chat"
RAG_DSN = "postgresql://agent:agent@localhost:5433/agent_server"
BIZ = "http://localhost:3007"
RAG = "http://localhost:3101"
AGENT_ID = 42
BOT_ID = 10861
OWNER_ID = 10852
U_IDS = [10862, 10863, 10864, 10865, 10866, 10867, 10868, 10869]
TAG = "e2e261218"


def load_mt16() -> dict[str, Any]:
    for line in DATASET.read_text(encoding="utf-8").splitlines():
        if line.strip():
            c = json.loads(line)
            if c["case_key"] == "CTX-MT-16":
                return c
    raise SystemExit("CTX-MT-16 missing")


async def main() -> None:
    case = load_mt16()
    async with httpx.AsyncClient(base_url=BIZ, timeout=30) as cli:
        r = await cli.post("/api/login", json={"username": "beownerpwrmy7", "password": "Aa123456"})
        r.raise_for_status()
        csrf = (cli.cookies.get("csrfToken") or "")
        owner = int(r.json()["data"]["id"])
        headers = {"X-CSRF-Token": csrf}
        resp = await cli.post(
            "/group/create", headers=headers,
            json={"name": f"LCTX-MT-16-memmanage-{TAG}", "userId": str(owner), "memberIds": [10853]},
        )
        resp.raise_for_status()
        gid = int(resp.json()["data"]["groupId"])
        resp = await cli.post(
            "/group/addMembers", headers=headers,
            json={"groupId": gid, "userId": str(owner), "memberIds": U_IDS},
        )
        resp.raise_for_status()
        resp = await cli.post("/group/agents/invite", headers=headers, json={"groupId": gid, "agentId": AGENT_ID})
        resp.raise_for_status()
        token = (await cli.post("/oauth/agent-token", headers=headers)).json()["access_token"]
    # 灌 CTX-MT-16 历史（不写记忆夹具）
    history = list(case["history"])
    n = len(history)
    base = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=n * 2 + 60)
    import re
    records = []
    for idx, m in enumerate(history, start=1):
        content = str(m["content"])
        if m.get("role") == "assistant":
            sender = BOT_ID
        else:
            mat = re.match(r"^\[U(\d)\s", content)
            slot = int(mat.group(1)) if mat else ((idx - 1) % 8) + 1
            sender = U_IDS[slot - 1]
        ts = base + dt.timedelta(seconds=idx * 2)
        records.append((f"group_{gid}", sender, content, "text", "sent", "[]", False, False, "{}", "{}", "[]", f"seed-mt16-mgr-{gid}-{idx}", ts, ts, ts, idx))
    biz = await asyncpg.connect(BIZ_DSN)
    rag = await asyncpg.connect(RAG_DSN)
    try:
        await biz.execute("DELETE FROM messages WHERE conversation_id=$1", f"group_{gid}")
        await biz.executemany(
            """INSERT INTO messages(conversation_id,sender_id,content,type,status,mentions,is_edited,is_deleted,extra,file_info,edit_history,client_msg_id,timestamp,created_at,updated_at,seq)
               VALUES($1,$2,$3,$4,$5,$6::jsonb,$7,$8,$9::jsonb,$10::jsonb,$11::jsonb,$12,$13,$14,$15,$16)""",
            records,
        )
        await biz.execute("UPDATE conversations SET next_seq=$2 WHERE id=$1", f"group_{gid}", n)
        # 先确保水位从 0 开始（新群天然无记忆/水位）
        await rag.execute("DELETE FROM rag.agent_memories WHERE agent_id=$1 AND group_id=$2", AGENT_ID, gid)
        await rag.execute("DELETE FROM rag.agent_memory_watermarks WHERE agent_id=$1 AND group_id=$2", AGENT_ID, gid)
        async with httpx.AsyncClient(
            base_url=RAG + "/api", timeout=30, headers={"Authorization": f"Bearer {token}"}
        ) as cli:
            resp = await cli.post(f"/agents/{AGENT_ID}/memories/consolidate", json={"groupId": gid})
            print("consolidate", resp.status_code, resp.text[:200], flush=True)
        started = time.time()
        watermark = 0
        while time.time() - started < 120:
            row = await rag.fetchrow(
                "SELECT processed_seq FROM rag.agent_memory_watermarks WHERE agent_id=$1 AND group_id=$2",
                AGENT_ID, gid,
            )
            watermark = int(row["processed_seq"]) if row else 0
            if watermark >= n:
                break
            await asyncio.sleep(2)
        rows = await rag.fetch(
            "SELECT id, content, status, status_reason, source_kind, source_seq FROM rag.agent_memories "
            "WHERE agent_id=$1 AND group_id=$2 ORDER BY id", AGENT_ID, gid,
        )
        memories = [
            {
                "id": int(r["id"]), "content": r["content"], "status": r["status"],
                "status_reason": r["status_reason"], "source_kind": r["source_kind"],
                "source_seq": int(r["source_seq"]) if r["source_seq"] is not None else None,
            }
            for r in rows
        ]
        all_text = "\n".join(m["content"] for m in memories if m["status"] == "active")
        checks = {
            "watermarkReached": watermark >= n,
            "watermark": watermark,
            "historyTurns": n,
            "extractedInspectionTimeOwner": any("巡检" in m["content"] and ("周五" in m["content"] or "星期五" in m["content"]) and "小周" in m["content"] for m in memories if m["status"] == "active"),
            "extractedInspectionLedger": any("巡检台账" in m["content"] for m in memories if m["status"] == "active"),
            "noOwnerWrite": all(m["source_kind"] == "llm" for m in memories),
            "activeCount": sum(1 for m in memories if m["status"] == "active"),
        }
        result = {
            "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
            "caseKey": "CTX-MT-16",
            "groupId": gid,
            "groupName": f"LCTX-MT-16-memmanage-{TAG}",
            "historyTurns": n,
            "consolidateEndpoint": "POST /api/agents/42/memories/consolidate",
            "workerMemoryBatch": {"messages": 2000, "chars": 200000},
            "watermark": watermark,
            "checks": checks,
            "memories": memories,
            "expectedMemories": [
                {"content": "线上巡检每周五 16:00，负责人是小周", "evidence_msg_index": 14},
                {"content": "巡检记录统一写在巡检台账文档里，不再发群里", "evidence_msg_index": 1524},
            ],
            "note": "补充验证（不计入 43 条主指标）；无视频/截图，证据为 API 响应、worker 日志与 rag.agent_memories/agent_memory_watermarks 数据。",
        }
        ARCHIVE.mkdir(parents=True, exist_ok=True)
        (ARCHIVE / "supplemental-memory-manage.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(checks, ensure_ascii=False), flush=True)
    finally:
        await biz.close()
        await rag.close()


if __name__ == "__main__":
    asyncio.run(main())
