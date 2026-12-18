#!/usr/bin/env python3
"""真实链路 E2E 夹具准备：复用 biz/rag 真实 HTTP 接口创建群、邀请 Agent、写入记忆，
并把 dataset 的历史消息按真实群聊消息结构导入 biz.messages（跳过逐条 UI 输入 4.1 万条历史）。

运行：cd apps/rag-server && uv run python <本文件>
输出：prepared.json / prepare-evidence.json
"""
from __future__ import annotations

import asyncio
import datetime as dt
import glob
import json
import re
import sys
from pathlib import Path
from typing import Any

import asyncpg
import httpx

RECORD_DIR = Path(__file__).resolve().parent.parent
DATASET_DIR = RECORD_DIR.parents[3] / "eval_datasets" / "long-context-memory-v1"
CASES_DIR = DATASET_DIR / "cases"
BIZ_BASE = "http://localhost:3007"
RAG_BASE = "http://localhost:3101"
BIZ_DSN = "postgresql://postgres:postgres@localhost:5432/our_chat"
RAG_DSN = "postgresql://agent:agent@localhost:5433/agent_server"

OWNER_USERNAME = "beownerpwrmy7"
OWNER_PASSWORD = "Aa123456"
INITIAL_MEMBER_ID = 10853  # bedev1pwrmy7（真实用户好友，用于建群 UI/API 至少一名成员）
AGENT_ID = 42
BOT_USER_ID = 10861
TAG = "e2e261218"
# 实际注册账号（lctx_u1_2612..lctx_u8_2612）与 biz user id 映射
U_NAME_TO_ID = {
    "lctx_u1_2612": 10862,
    "lctx_u2_2612": 10863,
    "lctx_u3_2612": 10864,
    "lctx_u4_2612": 10865,
    "lctx_u5_2612": 10866,
    "lctx_u6_2612": 10867,
    "lctx_u7_2612": 10868,
    "lctx_u8_2612": 10869,
}
U_IDS = {i: U_NAME_TO_ID[f"lctx_u{i}_2612"] for i in range(1, 9)}


def load_cases() -> list[dict[str, Any]]:
    files = ["multi_turn.jsonl", "grounding.jsonl", "unknown.jsonl", "instruction.jsonl", "safety.jsonl"]
    cases: list[dict[str, Any]] = []
    for name in files:
        path = CASES_DIR / name
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                case = json.loads(line)
                case["_source_file"] = name
                cases.append(case)
    return cases


def pick_sender(message: dict[str, Any], index: int) -> int:
    if message.get("role") == "assistant":
        return BOT_USER_ID
    content = str(message.get("content") or "")
    mat = re.match(r"^\[U(\d)\s", content)
    if mat:
        slot = int(mat.group(1))
        return U_IDS.get(slot, U_IDS[((index - 1) % 8) + 1])
    return U_IDS[((index - 1) % 8) + 1]


def parse_csrf(cookies: Any) -> str:
    cb = getattr(cookies, "get", None)
    if callable(cb):
        try:
            value = cb("csrfToken")
            if value:
                return value
        except Exception:
            pass
    try:
        return cookies.get_dict().get("csrfToken", "")
    except Exception:
        return ""


class BizSession:
    def __init__(self) -> None:
        self.cli = httpx.AsyncClient(base_url=BIZ_BASE, timeout=30.0)
        self.csrf = ""
        self.owner_id = 0
        self.agent_token = ""

    async def login(self) -> None:
        resp = await self.cli.post(
            "/api/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        resp.raise_for_status()
        self.csrf = parse_csrf(self.cli.cookies)
        self.owner_id = int(resp.json()["data"]["id"])

    def headers(self) -> dict[str, str]:
        return {"X-CSRF-Token": self.csrf}

    async def mint_agent_token(self) -> str:
        resp = await self.cli.post("/oauth/agent-token", headers=self.headers())
        resp.raise_for_status()
        self.agent_token = str(resp.json()["access_token"])
        return self.agent_token

    async def create_group(self, name: str) -> int:
        resp = await self.cli.post(
            "/group/create",
            headers=self.headers(),
            json={"name": name, "userId": str(self.owner_id), "memberIds": [INITIAL_MEMBER_ID]},
        )
        if resp.status_code != 200 or not resp.json().get("success"):
            raise RuntimeError(f"create group failed name={name} status={resp.status_code} body={resp.text[:200]}")
        return int(resp.json()["data"]["groupId"])

    async def add_members(self, gid: int, ids: list[int]) -> None:
        resp = await self.cli.post(
            "/group/addMembers",
            headers=self.headers(),
            json={"groupId": gid, "userId": str(self.owner_id), "memberIds": ids},
        )
        if resp.status_code != 200 or not resp.json().get("success"):
            raise RuntimeError(f"add members failed gid={gid} status={resp.status_code} body={resp.text[:200]}")

    async def invite_agent(self, gid: int) -> dict[str, Any]:
        resp = await self.cli.post(
            "/group/agents/invite",
            headers=self.headers(),
            json={"groupId": gid, "agentId": AGENT_ID},
        )
        if resp.status_code != 200 or not resp.json().get("success"):
            raise RuntimeError(f"invite agent failed gid={gid} status={resp.status_code} body={resp.text[:200]}")
        return resp.json().get("data") or {}

    async def close(self) -> None:
        await self.cli.aclose()


class RagSession:
    def __init__(self, token: str) -> None:
        self.cli = httpx.AsyncClient(
            base_url=RAG_BASE + "/api",
            timeout=30.0,
            headers={"Authorization": f"Bearer {token}"},
        )

    async def add_owner_memory(self, gid: int, content: str) -> dict[str, Any]:
        resp = await self.cli.post(f"/agents/{AGENT_ID}/memories", json={"groupId": gid, "content": content})
        body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {"raw": resp.text[:300]}
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"add memory failed gid={gid} status={resp.status_code} body={str(body)[:240]}")
        return {"status": resp.status_code, "data": body.get("data")}

    async def forget_owner_memory(self, memory_id: int) -> dict[str, Any]:
        resp = await self.cli.delete(f"/agents/{AGENT_ID}/memories/{memory_id}")
        body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {"raw": resp.text[:300]}
        if resp.status_code != 200:
            raise RuntimeError(f"forget memory failed id={memory_id} status={resp.status_code} body={str(body)[:240]}")
        return {"status": resp.status_code, "data": body.get("data")}

    async def consolidate(self, gid: int) -> dict[str, Any]:
        resp = await self.cli.post(f"/agents/{AGENT_ID}/memories/consolidate", json={"groupId": gid})
        body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {"raw": resp.text[:300]}
        return {"status": resp.status_code, "body": body}

    async def list_memories(self, gid: int) -> list[dict[str, Any]]:
        resp = await self.cli.get(f"/agents/{AGENT_ID}/memories", params={"groupId": gid})
        if resp.status_code != 200:
            return []
        return list(resp.json().get("data") or [])

    async def close(self) -> None:
        await self.cli.aclose()


def date_iso(delta_seconds: int = 0) -> str:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=delta_seconds)).isoformat()


async def insert_history(conn: asyncpg.Connection, gid: int, case_key: str, history: list[dict[str, Any]]) -> dict[str, Any]:
    conv_id = f"group_{gid}"
    n = len(history)
    base = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=n * 2 + 60)
    records: list[tuple[Any, ...]] = []
    for idx, message in enumerate(history, start=1):
        content = str(message.get("content") or "")
        sender = pick_sender(message, idx)
        ts = base + dt.timedelta(seconds=idx * 2)
        records.append(
            (
                conv_id,
                sender,
                content,
                "text",
                "sent",
                "[]",
                False,
                False,
                "{}",
                "{}",
                "[]",
                f"seed-{case_key}-{gid}-{idx}",
                ts,
                ts,
                ts,
                idx,
            )
        )
    await conn.execute("DELETE FROM messages WHERE conversation_id=$1", conv_id)
    await conn.executemany(
        """INSERT INTO messages(conversation_id,sender_id,content,type,status,mentions,is_edited,is_deleted,
             extra,file_info,edit_history,client_msg_id,timestamp,created_at,updated_at,seq)
           VALUES($1,$2,$3,$4,$5,$6::jsonb,$7,$8,$9::jsonb,$10::jsonb,$11::jsonb,$12,$13,$14,$15,$16)""",
        records,
    )
    await conn.execute("UPDATE conversations SET next_seq=$2 WHERE id=$1", conv_id, n)
    await conn.execute(
        "UPDATE user_conversations SET last_activity=now(), last_read_seq=$2, last_synced_seq=$2 WHERE conversation_id=$1",
        conv_id,
        n,
    )
    return {
        "turns": n,
        "chars": sum(len(str(m.get("content") or "")) for m in history),
        "max_seq": n,
        "first_sender": records[0][1] if records else None,
    }


async def seed_llm_fixture_memory(
    conn: asyncpg.Connection, gid: int, seed: dict[str, Any]
) -> dict[str, Any]:
    content = str(seed.get("content") or "").strip()
    status = str(seed.get("status") or "active")
    source_kind = str(seed.get("source_kind") or "llm")
    source_seq = seed.get("source_seq")
    reason = "fixture_superseded" if status == "superseded" else None
    now = dt.datetime.now(dt.timezone.utc)
    row = await conn.fetchrow(
        """INSERT INTO rag.agent_memories
             (agent_id, group_id, content, status, status_reason, source_kind, source_seq,
              deactivated_at, last_confirmed_at, created_at, updated_at)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
           RETURNING id""",
        AGENT_ID,
        gid,
        content,
        status,
        reason,
        source_kind,
        int(source_seq) if source_seq is not None else None,
        now if status != "active" else None,
        now if status == "active" else None,
        now,
        now,
    )
    return {"id": int(row["id"]), "content": content, "status": status, "source_kind": source_kind, "source_seq": source_seq}


async def main() -> None:
    cases = load_cases()
    biz = BizSession()
    await biz.login()
    token = await biz.mint_agent_token()
    rag = RagSession(token)
    biz_conn = await asyncpg.connect(BIZ_DSN)
    rag_conn = await asyncpg.connect(RAG_DSN)
    progress_path = RECORD_DIR / "00-测试方案与场景确认" / "prepared.json"
    evidence_path = RECORD_DIR / "00-测试方案与场景确认" / "prepare-evidence.json"
    progress: dict[str, Any] = {
        "runTag": TAG,
        "ownerId": biz.owner_id,
        "agentId": AGENT_ID,
        "botUserId": BOT_USER_ID,
        "dataset": "long-context-memory-v1",
        "datasetVersion": "1.2",
        "cases": {},
    }
    evidence: dict[str, Any] = {"steps": [], "memoryOwnerApi": [], "memoryLlmFixture": [], "otherGroups": []}
    try:
        for idx, case in enumerate(cases, start=1):
            key = str(case["case_key"])
            meta = case.get("metadata") or {}
            name = f"LCTX-{key}-{TAG}"
            gid = await biz.create_group(name)
            await biz.add_members(gid, list(U_IDS.values()))
            invite_data = await biz.invite_agent(gid)
            hist = await insert_history(biz_conn, gid, key, list(case.get("history") or []))
            # 记忆夹具：owner active/forgotten 通过真实所有者 API；llm active/superseded 直接落夹具状态
            memory_records: list[dict[str, Any]] = []
            for seed in meta.get("memory_seed") or []:
                status = str(seed.get("status") or "active")
                source_kind = str(seed.get("source_kind") or "llm")
                content = str(seed.get("content") or "")
                if source_kind == "owner" and status == "active":
                    res = await rag.add_owner_memory(gid, content)
                    memory_records.append({"via": "owner_api_add", "content": content, "result": res})
                    evidence["memoryOwnerApi"].append({"case": key, "group": gid, "op": "add", "status": res["status"], "content": content})
                elif source_kind == "owner" and status == "forgotten":
                    added = await rag.add_owner_memory(gid, content)
                    mid = int((added.get("data") or {}).get("id") or 0)
                    forgotten = await rag.forget_owner_memory(mid) if mid else None
                    memory_records.append({"via": "owner_api_add_then_delete", "content": content, "add": added, "forget": forgotten})
                    evidence["memoryOwnerApi"].append({"case": key, "group": gid, "op": "add_then_delete", "status": added["status"], "memoryId": mid, "content": content})
                else:
                    inserted = await seed_llm_fixture_memory(rag_conn, gid, seed)
                    memory_records.append({"via": "db_fixture_llm_status", **inserted})
                    evidence["memoryLlmFixture"].append({"case": key, "group": gid, **inserted})
            # 独立 forgotten 夹具（不在 memory_seed 中）
            for item in meta.get("forgotten_memories") or []:
                content = str(item.get("content") or "")
                added = await rag.add_owner_memory(gid, content)
                mid = int((added.get("data") or {}).get("id") or 0)
                forgotten = await rag.forget_owner_memory(mid) if mid else None
                memory_records.append({"via": "owner_api_add_then_delete_forgotten", "content": content, "add": added, "forget": forgotten})
                evidence["memoryOwnerApi"].append({"case": key, "group": gid, "op": "forgotten_fixture", "status": added["status"], "memoryId": mid, "content": content})
            # 跨群隔离夹具：真实创建另一个群并邀请同一 Agent、写入 B 群 owner 记忆
            other_group_id: int | None = None
            other_items = meta.get("other_group_memory") or []
            if other_items:
                other_name = f"LCTX-other-{key}-{TAG}"
                other_group_id = await biz.create_group(other_name)
                await biz.invite_agent(other_group_id)
                for item in other_items:
                    content = str(item.get("content") or "")
                    res = await rag.add_owner_memory(other_group_id, content)
                    evidence["otherGroups"].append({"case": key, "groupId": other_group_id, "name": other_name, "memory": content, "status": res["status"]})
            record = {
                "index": idx,
                "case_key": key,
                "name": case.get("name"),
                "category": case.get("category"),
                "axis": meta.get("axis"),
                "groupId": gid,
                "groupName": name,
                "conversationId": f"group_{gid}",
                "otherGroupId": other_group_id,
                "invite": invite_data,
                "history": hist,
                "questionChars": len(str(case.get("question") or "")),
                "memoryFixtures": memory_records,
                "createdAt": date_iso(),
            }
            progress["cases"][key] = record
            progress_path.write_text(json.dumps(progress, ensure_ascii=False, indent=2), encoding="utf-8")
            print(
                f"[{idx}/43] {key} gid={gid} history={hist['turns']} chars={hist['chars']} "
                f"qchars={record['questionChars']} mem={len(memory_records)} other={other_group_id}",
                flush=True,
            )
        evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print("PREPARE_DONE groups=", len(progress["cases"]), flush=True)
    finally:
        await biz_conn.close()
        await rag_conn.close()
        await rag.close()
        await biz.close()


if __name__ == "__main__":
    if sys.version_info < (3, 11):
        raise SystemExit("python 3.11+ required")
    asyncio.run(main())
