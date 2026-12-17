#!/usr/bin/env python3
"""记忆与上下文专项实测：导出原始数据、DB 真值与日志到 record/archive/。"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from pathlib import Path


def psql_json(container: str, user: str, db: str, sql: str):
    cmd = ["docker", "exec", container, "psql", "-U", user, "-d", db, "-tA", "-c", sql]
    out = subprocess.check_output(cmd, stderr=subprocess.PIPE).decode("utf-8").strip()
    if not out:
        return []
    val = json.loads(out)
    return val if val is not None else []


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def write_jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="/tmp/backend-expert-memory-context/experiment-run.json")
    ap.add_argument("--out", default="/tmp/backend-expert-memory-context")
    ap.add_argument(
        "--archive",
        default="/Users/jaytu/agent-server/apps/rag-server/docs/评测/评测记录/261217群聊记忆与上下文实测/archive",
    )
    ap.add_argument("--log", default="/tmp/backend-expert-memory-context.log")
    args = ap.parse_args()

    run_path = Path(args.run)
    run = json.loads(run_path.read_text(encoding="utf-8"))
    archive = Path(args.archive)
    archive.mkdir(parents=True, exist_ok=True)
    (archive / "db-export").mkdir(exist_ok=True)
    (archive / "logs").mkdir(exist_ok=True)

    # 原始实验记录与运行日志
    shutil.copy2(run_path, archive / "experiment-run.json")
    if Path(args.log).exists():
        shutil.copy2(args.log, archive / "logs" / "experiment-run.log")
    for name in ("rag-worker.log", "rag-http.log"):
        src = Path("/tmp") / name
        if src.exists():
            shutil.copy2(src, archive / "logs" / name)

    user_uids = sorted({int(u["uid"]) for u in run["users"].values()})
    group_ids = sorted({int(g["id"]) for g in run["groups"].values()})
    agent_ids = sorted({int(run["agent"]["id"])})
    kb_ids = sorted({int(run["knowledgeBase"]["id"])})
    group_conv_ids = [f"group_{gid}" for gid in group_ids]
    uid_list = ",".join(str(x) for x in user_uids)
    gid_list = ",".join(str(x) for x in group_ids)
    aid_list = ",".join(str(x) for x in agent_ids)
    kbid_list = ",".join(str(x) for x in kb_ids)
    conv_list = ",".join("'" + c + "'" for c in group_conv_ids)

    biz = {
        "users": psql_json(
            "our-chat-postgres", "postgres", "our_chat",
            f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,username,nickname,email,type,ai_enabled from users where id in ({uid_list}) order by id) t;",
        ),
        "user_groups": psql_json(
            "our-chat-postgres", "postgres", "our_chat",
            f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,name,description,owner_id,created_at from user_groups where id in ({gid_list}) order by id) t;",
        ),
        "group_members": psql_json(
            "our-chat-postgres", "postgres", "our_chat",
            f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select gm.group_id,gm.user_id,u.username,u.nickname,gm.role,gm.nickname as group_nickname,gm.joined_at from group_members gm left join users u on u.id=gm.user_id where gm.group_id in ({gid_list}) order by gm.group_id,gm.user_id) t;",
        ),
        "conversations": psql_json(
            "our-chat-postgres", "postgres", "our_chat",
            f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,conv_type,title,next_seq from conversations where id in ({conv_list}) order by id) t;",
        ),
        "messages": psql_json(
            "our-chat-postgres", "postgres", "our_chat",
            f"""select coalesce(json_agg(row_to_json(t)),'[]'::json) from (
                select m.id,m.seq,m.conversation_id,m.sender_id,u.username,m.type,m.content,
                       m.mentions,m.extra,m.client_msg_id,m.timestamp,m.is_deleted,
                       m.conversation_id as group_key
                from messages m left join users u on u.id=m.sender_id
                where m.conversation_id in ({conv_list})
                order by m.conversation_id,m.seq,m.id
            ) t;""",
        ),
    }
    write_json(
        archive / "db-export" / "biz-users-groups.json",
        {k: biz[k] for k in ("users", "user_groups", "group_members", "conversations")},
    )
    write_jsonl(archive / "db-export" / "biz-messages.jsonl", biz["messages"])

    rag = {
        "agents": psql_json(
            "agent-postgres", "agent", "agent_server",
            f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,owner_user_id,name,description,instructions,status,biz_bot_user_id,created_at,updated_at from rag.agents where id in ({aid_list}) order by id) t;",
        ),
        "knowledge_bases": psql_json(
            "agent-postgres", "agent", "agent_server",
            f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,owner_user_id,name,description,created_at,updated_at from rag.knowledge_bases where id in ({kbid_list}) order by id) t;",
        ),
        "grants": psql_json(
            "agent-postgres", "agent", "agent_server",
            f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select g.agent_id,a.name as agent_name,g.kb_id,k.name as kb_name,g.permission,g.created_at from rag.agent_knowledge_grants g left join rag.agents a on a.id=g.agent_id left join rag.knowledge_bases k on k.id=g.kb_id where g.agent_id in ({aid_list}) order by g.agent_id,g.kb_id) t;",
        ),
        "chunk_counts": psql_json(
            "agent-postgres", "agent", "agent_server",
            f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select kb_id,count(*)::int as chunks from rag.knowledge_base_chunks where kb_id in ({kbid_list}) group by kb_id order by kb_id) t;",
        ),
        "inbound_events": psql_json(
            "agent-postgres", "agent", "agent_server",
            f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,server_msg_id,event_type,status,processed_at,created_at,payload from rag.inbound_events where payload->>'groupId' in ({','.join(repr(str(g)) for g in group_ids)}) order by id) t;",
        ),
        "schema_tables": psql_json(
            "agent-postgres", "agent", "agent_server",
            "select coalesce(json_agg(table_name order by table_name),'[]'::json) from information_schema.tables where table_schema='rag';",
        ),
        "memory_like_tables": psql_json(
            "agent-postgres", "agent", "agent_server",
            "select coalesce(json_agg(table_name order by table_name),'[]'::json) from information_schema.tables where table_schema='rag' and (table_name ilike '%memory%' or table_name ilike '%summar%' or table_name ilike '%conversation%');",
        ),
    }
    write_json(
        archive / "db-export" / "rag-agents-kbs.json",
        {k: rag[k] for k in ("agents", "knowledge_bases", "grants", "chunk_counts")},
    )
    write_jsonl(archive / "db-export" / "rag-inbound-events.jsonl", rag["inbound_events"])
    write_json(
        archive / "db-export" / "schema-check.json",
        {
            "checkedAt": run.get("finishedAt"),
            "ragTables": rag["schema_tables"],
            "memoryLikeTables": rag["memory_like_tables"],
            "note": "information_schema.tables 查询，rag schema 中不存在 memory/summary/conversation 名称的表。",
        },
    )

    summary = {
        "runId": run["runId"],
        "tag": run["tag"],
        "startedAt": run["startedAt"],
        "finishedAt": run["finishedAt"],
        "users": run["users"],
        "groups": run["groups"],
        "agent": run["agent"],
        "knowledgeBase": run["knowledgeBase"],
        "biz": {
            "userCount": len(biz["users"]),
            "groupCount": len(biz["user_groups"]),
            "memberRows": len(biz["group_members"]),
            "messageCount": len(biz["messages"]),
            "messagesByConversation": {
                c: sum(1 for m in biz["messages"] if m["conversation_id"] == c)
                for c in group_conv_ids
            },
        },
        "rag": {
            "agents": [
                {
                    "id": a["id"],
                    "name": a["name"],
                    "owner_user_id": a["owner_user_id"],
                    "status": a["status"],
                    "biz_bot_user_id": a["biz_bot_user_id"],
                }
                for a in rag["agents"]
            ],
            "grants": rag["grants"],
            "chunkCounts": rag["chunk_counts"],
            "inboundEventCount": len(rag["inbound_events"]),
            "memoryLikeTables": rag["memory_like_tables"],
        },
        "videos": run.get("videos", []),
        "screenshots": [],
    }
    write_json(archive / "db-export" / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2)[:5000])


if __name__ == "__main__":
    main()
