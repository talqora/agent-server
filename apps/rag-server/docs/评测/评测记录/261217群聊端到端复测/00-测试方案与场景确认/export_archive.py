#!/usr/bin/env python3
"""复测原始数据归档：导出 biz/rag 数据库记录、复制实验原始输出与日志、生成摘要。"""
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
    ap.add_argument("--run", default="/tmp/backend-expert-retest/experiment-run.json")
    ap.add_argument("--out", default="/tmp/backend-expert-retest")
    ap.add_argument("--archive", default="/Users/jaytu/agent-server/apps/rag-server/docs/评测/评测记录/261217群聊端到端复测/archive")
    ap.add_argument("--log", default="/tmp/backend-expert-retest-run.log")
    args = ap.parse_args()

    run_path = Path(args.run)
    run = json.loads(run_path.read_text(encoding="utf-8"))
    archive = Path(args.archive)
    archive.mkdir(parents=True, exist_ok=True)
    (archive / "db-export").mkdir(exist_ok=True)
    (archive / "logs").mkdir(exist_ok=True)
    (archive / "screenshots").mkdir(exist_ok=True)

    # 原始实验输出 & 日志
    shutil.copy2(run_path, archive / "experiment-run.json")
    if Path(args.log).exists():
        shutil.copy2(args.log, archive / "logs" / "experiment-run.log")
    for name in ("rag-worker.log", "rag-http.log"):
        src = Path("/tmp") / name
        if src.exists():
            shutil.copy2(src, archive / "logs" / name)
    shot_src = Path(args.out) / "screenshots"
    if shot_src.exists():
        for f in shot_src.glob("*.png"):
            shutil.copy2(f, archive / "screenshots" / f.name)

    # 标识
    owner_uid = run["users"]["owner"]["uid"]
    user_uids = [int(u["uid"]) for u in run["users"].values()]
    group_ids = [int(g["id"]) for g in run["groups"].values()]
    agent_ids = [int(a["id"]) for a in run["agents"].values()]
    kb_ids = [int(k["id"]) for k in run["knowledgeBases"].values() if k.get("id")]
    group_conv_ids = [f"group_{gid}" for gid in group_ids]

    gid_list = ",".join(str(x) for x in group_ids)
    uid_list = ",".join(str(x) for x in user_uids)
    aid_list = ",".join(str(x) for x in agent_ids)
    kbid_list = ",".join(str(x) for x in kb_ids)
    conv_list = ",".join("'" + c + "'" for c in group_conv_ids)

    biz = {
        "users": psql_json("our-chat-postgres", "postgres", "our_chat",
                           f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,username,nickname,email,type,ai_enabled from users where id in ({uid_list}) order by id) t;"),
        "user_groups": psql_json("our-chat-postgres", "postgres", "our_chat",
                                 f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,name,description,owner_id,created_at from user_groups where id in ({gid_list}) order by id) t;"),
        "group_members": psql_json("our-chat-postgres", "postgres", "our_chat",
                                   f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select gm.group_id,gm.user_id,u.username,u.nickname,gm.role,gm.nickname as group_nickname,gm.joined_at from group_members gm left join users u on u.id=gm.user_id where gm.group_id in ({gid_list}) order by gm.group_id,gm.user_id) t;"),
        "conversations": psql_json("our-chat-postgres", "postgres", "our_chat",
                                   f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,conv_type,title,next_seq from conversations where id in ({conv_list}) order by id) t;"),
        "messages": psql_json("our-chat-postgres", "postgres", "our_chat",
                              f"""select coalesce(json_agg(row_to_json(t)),'[]'::json) from (
                                select m.id,m.seq,m.conversation_id,m.sender_id,u.username,m.type,m.content,
                                       m.mentions,m.extra,m.client_msg_id,m.timestamp,m.is_deleted,
                                       m.conversation_id as group_key
                                from messages m left join users u on u.id=m.sender_id
                                where m.conversation_id in ({conv_list})
                                order by m.conversation_id,m.seq,m.id
                              ) t;"""),
    }
    write_json(archive / "db-export" / "biz-users-groups.json", {k: biz[k] for k in ("users", "user_groups", "group_members", "conversations")})
    write_jsonl(archive / "db-export" / "biz-messages.jsonl", biz["messages"])

    rag = {
        "agents": psql_json("agent-postgres", "agent", "agent_server",
                            f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,owner_user_id,name,description,instructions,status,biz_bot_user_id,created_at,updated_at from rag.agents where id in ({aid_list}) order by id) t;"),
        "knowledge_bases": psql_json("agent-postgres", "agent", "agent_server",
                                     f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,owner_user_id,name,description,created_at,updated_at from rag.knowledge_bases where id in ({kbid_list}) order by id) t;"),
        "grants": psql_json("agent-postgres", "agent", "agent_server",
                            f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select g.agent_id,a.name as agent_name,g.kb_id,k.name as kb_name,g.permission,g.created_at from rag.agent_knowledge_grants g left join rag.agents a on a.id=g.agent_id left join rag.knowledge_bases k on k.id=g.kb_id where g.agent_id in ({aid_list}) order by g.agent_id,g.kb_id) t;"),
        "documents": psql_json("agent-postgres", "agent", "agent_server",
                               f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,kb_id,filename,status,chunk_count,error_msg,created_at,updated_at from rag.knowledge_base_documents where kb_id in ({kbid_list}) order by kb_id,id) t;"),
        "items": psql_json("agent-postgres", "agent", "agent_server",
                           f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,kb_id,title,content,status,error_msg,created_at,updated_at from rag.knowledge_base_items where kb_id in ({kbid_list}) order by kb_id,id) t;"),
        "events": psql_json("agent-postgres", "agent", "agent_server",
                            f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,kb_id,action,target_type,target_id,title,detail,data,created_at from rag.knowledge_base_events where kb_id in ({kbid_list}) order by id) t;"),
        "chunk_counts": psql_json("agent-postgres", "agent", "agent_server",
                                  f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select kb_id,count(*)::int as chunks, count(distinct source_type)::int as source_types from rag.knowledge_base_chunks where kb_id in ({kbid_list}) group by kb_id order by kb_id) t;"),
        "inbound_events": psql_json("agent-postgres", "agent", "agent_server",
                                    f"select coalesce(json_agg(row_to_json(t)),'[]'::json) from (select id,server_msg_id,event_type,status,processed_at,created_at,payload from rag.inbound_events where created_at >= '{run['startedAt']}'::timestamptz order by id) t;"),
    }
    write_json(archive / "db-export" / "rag-agents-kbs.json", {k: rag[k] for k in ("agents", "knowledge_bases", "grants", "chunk_counts")})
    write_jsonl(archive / "db-export" / "rag-documents.jsonl", rag["documents"])
    write_jsonl(archive / "db-export" / "rag-items.jsonl", rag["items"])
    write_json(archive / "db-export" / "rag-kb-events.json", rag["events"])
    write_jsonl(archive / "db-export" / "rag-inbound-events.jsonl", rag["inbound_events"])

    # 摘要
    kb_by_id = {k["id"]: k for k in rag["knowledge_bases"]}
    agents_by_id = {a["id"]: a for a in rag["agents"]}
    grants_by_agent = {}
    for g in rag["grants"]:
        grants_by_agent.setdefault(g["agent_id"], []).append({"kb_id": g["kb_id"], "kb_name": g["kb_name"], "permission": g["permission"]})
    summary = {
        "runId": run["runId"],
        "tag": run["tag"],
        "startedAt": run["startedAt"],
        "finishedAt": run["finishedAt"],
        "users": run["users"],
        "groups": run["groups"],
        "agents": {k: {"id": v["id"], "name": v["name"], "bizBotUserId": v.get("bizBotUserId")} for k, v in run["agents"].items()},
        "knowledgeBases": {k: {"id": v["id"], "name": v["name"]} for k, v in run["knowledgeBases"].items()},
        "biz": {
            "groupCount": len(biz["user_groups"]),
            "memberRows": len(biz["group_members"]),
            "messageCount": len(biz["messages"]),
            "messagesByConversation": {c: sum(1 for m in biz["messages"] if m["conversation_id"] == c) for c in group_conv_ids},
        },
        "rag": {
            "agents": [{"id": a["id"], "name": a["name"], "owner_user_id": a["owner_user_id"], "status": a["status"], "biz_bot_user_id": a["biz_bot_user_id"]} for a in rag["agents"]],
            "grants": grants_by_agent,
            "chunkCounts": rag["chunk_counts"],
            "documentCountsByKbStatus": {},
            "itemCountByKb": {},
            "inboundEventCount": len(rag["inbound_events"]),
        },
    }
    for d in rag["documents"]:
        key = f"{d['kb_id']}:{d['status']}"
        summary["rag"]["documentCountsByKbStatus"][key] = summary["rag"]["documentCountsByKbStatus"].get(key, 0) + 1
    for it in rag["items"]:
        summary["rag"]["itemCountByKb"][str(it["kb_id"])] = summary["rag"]["itemCountByKb"].get(str(it["kb_id"]), 0) + 1
    write_json(archive / "db-export" / "summary.json", summary)
    print(json.dumps({
        "archive": str(archive),
        "bizMessages": len(biz["messages"]),
        "ragChunkCounts": rag["chunk_counts"],
        "grants": grants_by_agent,
        "items": rag["items"],
    }, ensure_ascii=False, indent=2)[:4500])


if __name__ == "__main__":
    main()
