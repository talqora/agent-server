"""聊天索引的开关编排(方案 §4.3:开启=批量历史索引,关闭=清空;增量走事件)。

开关权威在 user_agent_settings(chat_index_enabled);biz 侧薄表开关经
BizClient.sync_settings 同步(biz 据此控制 message_created 事件派发)。
开启的批量历史拉取是后台任务(best-effort):agent-token 有效期 15 分钟,
超时中断也不影响——增量事件会持续补齐,历史缺口下次重开/巡检再补。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import UserAgentSettings
from rag_server.modules.chat_index.store import ChatIndexStore
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.chat_index")

# 批量建索引时单会话分页大小(与 biz 端点 1~200 上限对齐)
HISTORY_PAGE = 200
# 每会话批量建索引的消息上限(历史太长只索引最近部分,增量继续补齐)
MAX_HISTORY_PER_CONV = 2000


class BizBridge(Protocol):
    async def pull_conversations_for(self, act_as: int) -> dict[str, Any]: ...

    async def pull_messages_for(
        self, conversation_id: str, limit: int, before_seq: int, act_as: int
    ) -> dict[str, Any]: ...

    async def sync_settings(
        self,
        user_id: int,
        proactive_enabled: bool | None = None,
        chat_index_enabled: bool | None = None,
    ) -> dict[str, Any]: ...


class ChatIndexService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        llm: Any,
        settings: Settings,
        store: ChatIndexStore,
        biz: BizBridge | None,
        federated: Any = None,
        federated_issuer: str = "",
    ) -> None:
        self._sf = session_factory
        self._llm = llm
        self._settings = settings
        self._store = store
        self._biz = biz
        # 联合身份映射:biz 事件里的用户 id 是 biz 侧 id,索引/开关以本地 id 为键,
        # 增量索引前必须经 federated 映射成本地 id(首次自动建号)。
        self._federated = federated
        self._federated_issuer = federated_issuer
        self._pending: set[int] = set()  # 正在批量建索引的用户(防并发重复)

    async def _resolve_local_id(self, biz_user_id: int) -> int | None:
        """biz 用户 id → 本地联合身份 id;无法映射返回 None。"""
        if self._federated is None or not self._federated_issuer:
            return None
        return await self._federated.resolve_local_user_id(
            issuer=self._federated_issuer, subject=str(biz_user_id)
        )

    # ── 设置读写 ──

    async def get_settings(self, user_id: int) -> UserAgentSettings:
        """幂等取设置行(不存在则插入;并发安全:ON CONFLICT DO NOTHING)。"""
        async with self._sf() as session:
            stmt = (
                pg_insert(UserAgentSettings)
                .values(user_id=user_id)
                .on_conflict_do_nothing(index_elements=["user_id"])
            )
            await session.execute(stmt)
            await session.commit()
            row = await session.scalar(
                select(UserAgentSettings).where(UserAgentSettings.user_id == user_id)
            )
            return row if row is not None else UserAgentSettings(user_id=user_id)

    async def is_index_enabled(self, user_id: int) -> bool:
        return (await self.get_settings(user_id)).chat_index_enabled

    async def set_index_enabled(self, user_id: int, enabled: bool) -> None:
        async with self._sf() as session:
            stmt = pg_insert(UserAgentSettings).values(user_id=user_id, chat_index_enabled=enabled)
            stmt = stmt.on_conflict_do_update(
                index_elements=["user_id"],
                set_={"chat_index_enabled": stmt.excluded.chat_index_enabled},
            )
            await session.execute(stmt)
            await session.commit()

    # ── 开启 / 关闭 ──

    async def enable(self, user_id: int, *, biz_subject: int) -> None:
        """开启:落库开关 → 同步 biz(事件过滤条件)→ 后台批量历史索引。

        biz_subject 是 biz 侧用户 id:开关薄表/事件过滤都以 biz id 为键,
        批量历史拉取走服务委托(OBO,actAs=biz_subject),不再依赖用户 token
        时效(批量任务可能超过 token 有效期,旧方案会被 15 分钟截断)。
        """
        await self.set_index_enabled(user_id, True)
        if self._biz is not None:
            try:
                await self._biz.sync_settings(biz_subject, chat_index_enabled=True)
            except Exception:
                logger.warning("同步 biz 开关失败(事件过滤未生效,增量暂缺) user=%s", user_id)
        if user_id in self._pending:
            return
        self._pending.add(user_id)
        asyncio.get_running_loop().create_task(
            self._index_history(user_id, biz_subject), name=f"chat-index-{user_id}"
        )

    async def disable(self, user_id: int, *, biz_subject: int) -> None:
        """关闭:落库开关 → 同步 biz → 后台清空索引。"""
        await self.set_index_enabled(user_id, False)
        if self._biz is not None:
            try:
                await self._biz.sync_settings(biz_subject, chat_index_enabled=False)
            except Exception:
                logger.warning("同步 biz 开关失败 user=%s", user_id)
        asyncio.get_running_loop().create_task(
            self._clear_async(user_id), name=f"chat-index-clear-{user_id}"
        )

    async def _clear_async(self, user_id: int) -> None:
        try:
            await self._store.clear_user(user_id)
            # 索引已清空,游标必须同步清零:否则重开开关按旧游标跳过,索引永远不完整
            await self._save_cursor(user_id, {})
        except Exception:
            logger.exception("清空聊天索引失败 user=%s", user_id)

    async def _index_history(self, user_id: int, act_as: int) -> None:
        """后台批量历史索引:会话列表 → 逐会话分页拉取 → upsert。

        拉取走服务委托(OBO,actAs):后台任务没有 HTTP 上下文,不依赖用户
        token 时效。增量游标(chat_index_cursor:{conv_id: last_seq}):分页从最新
        往前,只索引 seq > 游标的消息;页内最小 seq 已追平游标即停(更旧部分已
        索引)。重开开关因此只 embed 增量部分,不再全量重跑(embed 是成本大头)。
        游标写回 best-effort:失败仅日志,幂等 upsert 保证下次重跑结果一致。
        """
        try:
            if self._biz is None:
                return
            cursor = await self._load_cursor(user_id)
            resp = await self._biz.pull_conversations_for(act_as)
            convs = resp.get("data") or []
            total = 0
            new_cursor: dict[str, int] = {}
            for conv in convs:
                conv_id = str(conv.get("conversationId") or "")
                if not conv_id:
                    continue
                is_private = str(conv.get("convType") or "") == "single"
                last_seq = cursor.get(conv_id, 0)
                before = 0
                conv_max_seq = 0
                for _ in range(MAX_HISTORY_PER_CONV // HISTORY_PAGE + 1):
                    page = await self._biz.pull_messages_for(
                        conv_id, limit=HISTORY_PAGE, before_seq=before, act_as=act_as
                    )
                    msgs = page.get("data") or []
                    if not msgs:
                        break
                    page_seqs = [int(m.get("seq") or 0) for m in msgs]
                    conv_max_seq = max(conv_max_seq, max(page_seqs))
                    # 只索引游标之后的消息(游标之前已索引,跳过 embed)
                    items = [
                        {
                            "server_msg_id": int(m["id"]),
                            "conversation_id": conv_id,
                            "seq": int(m.get("seq") or 0),
                            "sent_at": int(_msg_time(m)),
                            "is_private": is_private,
                            "content": m.get("content") or "",
                        }
                        for m in msgs
                        if (int(m.get("seq") or 0) > last_seq)
                        and (m.get("type") in (None, "text"))
                        and (m.get("content") or "").strip()
                    ]
                    if items:
                        await self._store.upsert_msgs(
                            embed=self._llm.embed, user_id=user_id, items=items
                        )
                        total += len(items)
                    # 页内最小 seq 已追平游标 → 本会话增量已补完,更旧部分已索引
                    if min(page_seqs) <= last_seq:
                        break
                    if not page.get("hasMore"):
                        break
                    before = int(page.get("beforeSeq") or 0)
                    if before <= 0:
                        break
                new_cursor[conv_id] = conv_max_seq
            if await self._save_cursor(user_id, new_cursor):
                logger.info(
                    "聊天索引历史建完 user=%s 新增 %d 条 cursor=%s", user_id, total, new_cursor
                )
            else:
                logger.warning("聊天索引游标写回失败(下次重开重跑) user=%s", user_id)
        except Exception:
            logger.exception("批量历史索引失败 user=%s", user_id)
        finally:
            self._pending.discard(user_id)

    async def _load_cursor(self, user_id: int) -> dict[str, int]:
        """读索引游标;JSONB 数值做防御性转换,坏值按 0 处理。"""
        async with self._sf() as session:
            row = await session.scalar(
                select(UserAgentSettings.chat_index_cursor).where(
                    UserAgentSettings.user_id == user_id
                )
            )
        out: dict[str, int] = {}
        for k, v in (row or {}).items():
            try:
                out[str(k)] = int(v)
            except (TypeError, ValueError):
                continue
        return out

    async def _save_cursor(self, user_id: int, cursor: dict[str, int]) -> bool:
        stmt = pg_insert(UserAgentSettings).values(user_id=user_id, chat_index_cursor=cursor)
        stmt = stmt.on_conflict_do_update(
            index_elements=["user_id"],
            set_={"chat_index_cursor": stmt.excluded.chat_index_cursor},
        )
        async with self._sf() as session:
            result = await session.execute(stmt)
            await session.commit()
        return result.rowcount == 1

    # ── 检索(agent 工具 chat_search 的出口) ──

    async def search(
        self, user_id: int, query: str, top_k: int, conversation_id: str | None = None
    ) -> Any:
        """语义检索(强制 user_id 过滤);调用方应先经 is_index_enabled 检查开关。"""
        return await self._store.search(
            embed=self._llm.embed,
            user_id=user_id,
            query=query,
            top_k=top_k,
            conversation_id=conversation_id,
        )

    # ── 增量(worker 事件) ──

    async def handle_message_created(self, payload: dict[str, Any]) -> None:
        """message_created 事件:对开启索引的用户 upsert 事件携带的原文。

        biz 已在事件里带 content(截断 2000),无需回拉;主键 server_msg_id
        保证事件重放幂等。事件里没有的单聊/群聊隐私位,用会话前缀推导。
        """
        user_ids = payload.get("indexedUserIds") or []
        content = str(payload.get("content") or "").strip()
        conv_id = str(payload.get("conversationId") or "")
        if not user_ids or not content or not conv_id:
            return
        is_private = not conv_id.startswith("group_")
        sent_at = int(payload.get("timestamp") or int(time.time()))
        for uid in user_ids:
            try:
                biz_id = int(uid)
            except (TypeError, ValueError):
                continue
            # 事件里的用户 id 是 biz 侧 id → 映射成本地联合身份 id(首次自动建号)
            user_id = await self._resolve_local_id(biz_id)
            if user_id is None:
                logger.warning("biz 用户 %s 无法映射本地 id,跳过增量索引", biz_id)
                continue
            if not await self.is_index_enabled(user_id):
                continue  # 开关已关:事件与开关存在竞态窗口,以开关为权威
            try:
                await self._store.upsert_msgs(
                    embed=self._llm.embed,
                    user_id=user_id,
                    items=[
                        {
                            "server_msg_id": int(payload["serverMsgId"]),
                            "conversation_id": conv_id,
                            "seq": int(payload.get("seq") or 0),
                            "sent_at": sent_at,
                            "is_private": is_private,
                            "content": content,
                        }
                    ],
                )
            except Exception:
                logger.exception("增量索引失败 user=%s conv=%s", user_id, conv_id)


def _msg_time(msg: dict[str, Any]) -> int:
    """biz 消息时间戳(timestamp/createdAt ISO8601)→ unix 秒;失败回 0。"""
    raw = msg.get("timestamp") or msg.get("createdAt")
    if not raw:
        return 0
    try:
        from datetime import datetime

        return int(datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp())
    except (ValueError, TypeError):
        return 0
