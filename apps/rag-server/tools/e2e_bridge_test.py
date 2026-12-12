"""biz 桥接通道 e2e 自检(真实 rag-http;PG 断言可选)。

前置:rag-http 已启动(默认 http://localhost:3101),其 .env 的
AGENT_INTERNAL_TOKEN 与 --token 一致;biz 无需在跑(本脚本直接扮演 biz 推送方)。

覆盖:
  1. 无 token → 401;
  2. 同一事件投递两次 → 均 200(幂等,V-G4 的一半);
  3. 若 DATABASE_URL 可连(asyncpg),断言 rag.inbound_events 该幂等键只有一行;
  4. bot 登记 upsert → 200;同 bot 再推不同 enabled → 200(更新不新增)。

用法(仓库根):
  uv run python apps/rag-server/tools/e2e_bridge_test.py [--base http://localhost:3101/api] [--token dev-agent-token]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from typing import Any

import httpx

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    mark = "✓" if ok else "✗"
    print(f"  {mark} {name}" + (f"  [{detail}]" if detail and not ok else ""))


async def _count_inbound_rows(database_url: str, server_msg_id: int, event_type: str) -> int:
    """直连 PG 数幂等键行数(asyncpg 需同步 DSN)。"""
    import asyncpg

    dsn = database_url.replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(dsn)
    try:
        return int(
            await conn.fetchval(
                "SELECT count(*) FROM rag.inbound_events"
                " WHERE server_msg_id = $1 AND event_type = $2",
                server_msg_id,
                event_type,
            )
        )
    finally:
        await conn.close()


def check_inbound_rows(database_url: str, server_msg_id: int, event_type: str) -> int:
    """可选 PG 断言:不可连 / 缺依赖返回 -1(跳过,不算失败)。"""
    if not database_url:
        print("  (跳过 PG 断言:未配置 DATABASE_URL)")
        return -1
    try:
        return asyncio.run(_count_inbound_rows(database_url, server_msg_id, event_type))
    except Exception as exc:
        print(f"  (跳过 PG 断言:连接失败 {exc})")
        return -1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://localhost:3101/api")
    parser.add_argument(
        "--token", default=os.environ.get("AGENT_INTERNAL_TOKEN", "dev-agent-token")
    )
    args = parser.parse_args()

    client = httpx.Client(base_url=args.base, timeout=10)
    headers = {"X-Agent-Token": args.token}
    # 幂等键唯一:取当前毫秒,避免与历史投递冲突
    server_msg_id = int(time.time() * 1000)
    event: dict[str, Any] = {
        "type": "group_mention",
        "serverMsgId": server_msg_id,
        "conversationId": "group_9001",
        "seq": 1,
        "senderId": 1001,
        "groupId": 9001,
        "botUserIds": [2001],
        "mentionedUserIds": [],
        "indexedUserIds": [],
        "timestamp": int(time.time()),
    }

    print("== 1. 鉴权 ==")
    no_token = client.post("/internal/agent/events", json=event)
    check("无 token 401", no_token.status_code == 401, str(no_token.status_code))

    print("== 2. 事件投递(幂等:两次都 200)==")
    for attempt in (1, 2):
        resp = client.post("/internal/agent/events", json=event, headers=headers)
        check(f"第 {attempt} 次投递 200", resp.status_code == 200, resp.text[:200])

    print("== 3. bot 登记 upsert ==")
    bot: dict[str, Any] = {
        "action": "upsert",
        "botUserId": 2001,
        "groupId": 9001,
        "ownerUserId": 1001,
        "enabled": True,
    }
    up = client.post("/internal/agent/bots", json=bot, headers=headers)
    check("bot upsert 200", up.status_code == 200, up.text[:200])
    up2 = client.post("/internal/agent/bots", json={**bot, "enabled": False}, headers=headers)
    check("bot 再 upsert(停用)200", up2.status_code == 200, up2.text[:200])

    print("== 4. 可选:PG 幂等断言 ==")
    rows = check_inbound_rows(os.environ.get("DATABASE_URL", ""), server_msg_id, "group_mention")
    if rows >= 0:
        check("inbound_events 该幂等键只有一行", rows == 1, f"rows={rows}")

    print()
    print(f"结果: {len(PASS)} 通过, {len(FAIL)} 失败")
    if FAIL:
        print("失败项:")
        for name in FAIL:
            print(f"  - {name}")
        return 1
    print("bridge e2e 通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
