"""记忆服务(方案 §4.4):离线提取、管理 CRUD、检索注入。

写入纪律:仅面板对话(agent run 收敛)触发提取;群聊默认不写入(防跨群污染)。
低置信度(<0.6)丢弃;每条记忆带 source_ref(来源),用户可见可改可删。
检索注入:画像结构化拼 system;语义记忆 embed task 后 top-k 注入(仅供参考)。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import Memory, UserProfile
from rag_server.modules.memory.store import MemoryStore
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.memory")

# 提取置信度阈值:低于该值的候选记忆直接丢弃(防污染)
MIN_CONFIDENCE = 0.6
# 检索注入的语义记忆条数
MEMORY_TOP_K = 3

EXTRACT_PROMPT = """你是记忆提取器。从下面的「用户提问 + 助手回答」中提取值得长期记住的信息,
只输出 JSON(不要任何多余文本),结构:
{"facts": [{"content": "关于用户的稳定事实", "confidence": 0.0-1.0}],
 "episodic": [{"content": "这次交互值得记的结论/主题", "confidence": 0.0-1.0}],
 "corrections": []}
规则:
- 只提取明确陈述或可确认的事实,不推测;
- 没有值得记的就输出空数组;
- confidence 表示你对「这确实是值得长期记忆」的把握,不确定的给低分;
- corrections 永远输出空数组(纠正案例由其它链路写入)。"""


class MemoryService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        llm: Any,
        settings: Settings,
        store: MemoryStore,
        federated: Any = None,
        federated_issuer: str = "",
    ) -> None:
        self._sf = session_factory
        self._llm = llm
        self._settings = settings
        self._store = store
        # S5 群纠正:biz 群主 id → 本地联合身份 id
        self._federated = federated
        self._federated_issuer = federated_issuer

    # ── 离线提取(worker 调用,面板 run 收敛后) ──

    async def extract_from_dialogue(
        self, user_id: int, task: str, answer: str, source_ref: dict[str, Any]
    ) -> int:
        """从一段面板对话提取记忆,返回新增条数(best-effort,失败不打断主流程)。"""
        messages = [
            {"role": "system", "content": EXTRACT_PROMPT},
            {
                "role": "user",
                "content": f"用户提问:{task}\n\n助手回答:{answer[:2000]}",
            },
        ]
        try:
            raw = await self._llm.chat(messages, temperature=0.0)
            parsed = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
        except Exception:
            logger.warning("记忆提取 LLM 调用/解析失败 user=%s", user_id, exc_info=True)
            return 0
        count = 0
        for kind, key in (
            ("facts", "facts"),
            ("episodic", "episodic"),
            ("correction", "corrections"),
        ):
            for item in parsed.get(key) or []:
                content = str(item.get("content") or "").strip()
                try:
                    confidence = float(item.get("confidence") or 0)
                except (TypeError, ValueError):
                    confidence = 0
                if not content or confidence < MIN_CONFIDENCE:
                    continue
                await self.add_memory(user_id, kind, content, confidence, source_ref)
                count += 1
        return count

    async def add_memory(
        self,
        user_id: int,
        kind: str,
        content: str,
        confidence: float,
        source_ref: dict[str, Any] | None = None,
    ) -> int:
        """写一条记忆(PG 权威 + 向量双写),返回记忆 id。"""
        async with self._sf() as session:
            row = Memory(
                user_id=user_id,
                kind=kind,
                content=content,
                confidence=confidence,
                source_ref=source_ref or {},
            )
            session.add(row)
            await session.flush()
            memory_id = row.id
            await session.commit()
        try:
            await self._store.upsert_memory(
                embed=self._llm.embed,
                user_id=user_id,
                memory_id=memory_id,
                kind=kind,
                content=content,
            )
        except Exception:
            logger.exception("记忆向量写入失败(行已落库,检索暂缺) id=%s", memory_id)
        return memory_id

    # ── 反馈与纠正(S5 自进化,方案 §4.5) ──

    async def record_feedback(
        self,
        user_id: int,
        *,
        task: str,
        answer: str,
        rating: str | None = None,
        edited: str | None = None,
    ) -> int:
        """面板反馈:踩/编辑 → 纠正案例(kind=correction),供下次相似场景检索注入。"""
        count = 0
        if rating == "down" and answer.strip():
            await self.add_memory(
                user_id,
                "correction",
                f"场景「{task[:120]}」中,助手回复「{answer[:150]}」被用户点了踩",
                0.9,
                {"kind": "feedback"},
            )
            count += 1
        if edited and edited.strip() and answer.strip() and edited.strip() != answer.strip():
            await self.add_memory(
                user_id,
                "correction",
                f"场景「{task[:120]}」中,助手回复「{answer[:120]}」被用户改为「{edited[:120]}」,"
                "应学习修改后的表达方式",
                0.9,
                {"kind": "edited"},
            )
            count += 1
        return count

    async def record_group_correction(
        self, owner_biz_id: int, *, question: str, bot_reply: str, correction: str
    ) -> None:
        """群纠正:群里用户纠正 bot 回复 → 存群主的纠正案例(跨群不串)。

        owner_biz_id 是 biz 侧群主 id,经联合身份映射到本地 id;映射失败
        (从未见过该用户)直接跳过——纠正案例是锦上添花,不阻塞应答。
        """
        if self._federated is None or not self._federated_issuer:
            return
        try:
            local_id = await self._federated.resolve_local_user_id(
                issuer=self._federated_issuer, subject=str(owner_biz_id)
            )
        except Exception:
            logger.warning("群纠正:群主 %s 映射失败,跳过", owner_biz_id)
            return
        if local_id is None:
            return
        await self.add_memory(
            local_id,
            "correction",
            f"群聊场景「{question[:120]}」助手回复「{bot_reply[:120]}」被纠正为「{correction[:120]}」",
            0.85,
            {"kind": "group_correction"},
        )

    # ── 管理 CRUD(面板) ──

    async def list_memories(
        self, user_id: int, kind: str | None = None, keyword: str | None = None, limit: int = 100
    ) -> list[Memory]:
        stmt = select(Memory).where(Memory.user_id == user_id, Memory.active.is_(True))
        if kind:
            stmt = stmt.where(Memory.kind == kind)
        if keyword:
            stmt = stmt.where(Memory.content.ilike(f"%{keyword}%"))
        stmt = stmt.order_by(Memory.created_at.desc()).limit(min(limit, 500))
        async with self._sf() as session:
            return list((await session.scalars(stmt)).all())

    async def update_memory(self, user_id: int, memory_id: int, content: str) -> bool:
        async with self._sf() as session:
            row = await session.scalar(
                select(Memory).where(
                    Memory.id == memory_id, Memory.user_id == user_id, Memory.active.is_(True)
                )
            )
            if row is None:
                return False
            row.content = content
            await session.commit()
        try:
            await self._store.upsert_memory(
                embed=self._llm.embed,
                user_id=user_id,
                memory_id=memory_id,
                kind=row.kind,
                content=content,
            )
        except Exception:
            logger.exception("记忆向量更新失败 id=%s", memory_id)
        return True

    async def delete_memory(self, user_id: int, memory_id: int) -> bool:
        async with self._sf() as session:
            row = await session.scalar(
                select(Memory).where(
                    Memory.id == memory_id, Memory.user_id == user_id, Memory.active.is_(True)
                )
            )
            if row is None:
                return False
            row.active = False
            await session.commit()
        try:
            await self._store.delete_memory(memory_id)
        except Exception:
            logger.exception("记忆向量删除失败 id=%s", memory_id)
        return True

    async def clear_memories(self, user_id: int) -> int:
        async with self._sf() as session:
            result = await session.execute(
                select(Memory).where(Memory.user_id == user_id, Memory.active.is_(True))
            )
            rows = list(result.scalars())
            for row in rows:
                row.active = False
            await session.commit()
        try:
            await self._store.clear_user(user_id)
        except Exception:
            logger.exception("记忆向量清空失败 user=%s", user_id)
        return len(rows)

    # ── 画像 ──

    async def get_profile(self, user_id: int) -> UserProfile:
        """幂等取画像行(不存在则插入;并发安全:ON CONFLICT DO NOTHING)。"""
        async with self._sf() as session:
            stmt = (
                pg_insert(UserProfile)
                .values(user_id=user_id)
                .on_conflict_do_nothing(index_elements=["user_id"])
            )
            await session.execute(stmt)
            await session.commit()
            row = await session.scalar(select(UserProfile).where(UserProfile.user_id == user_id))
            return row if row is not None else UserProfile(user_id=user_id)

    async def update_profile(
        self, user_id: int, facts: list[str] | None, preferences: list[str] | None
    ) -> UserProfile:
        async with self._sf() as session:
            row = await session.scalar(select(UserProfile).where(UserProfile.user_id == user_id))
            if row is None:
                row = UserProfile(user_id=user_id)
                session.add(row)
            if facts is not None:
                row.facts = facts
            if preferences is not None:
                row.preferences = preferences
            await session.commit()
            return row

    # ── 检索注入(agent runner 生成前) ──

    async def profile_text(self, user_id: int) -> str:
        """画像 → system prompt 片段(空画像返回空串)。"""
        profile = await self.get_profile(user_id)
        parts: list[str] = []
        for f in profile.facts or []:
            if str(f).strip():
                parts.append(str(f).strip())
        for p in profile.preferences or []:
            if str(p).strip():
                parts.append(f"偏好:{str(p).strip()}")
        if not parts:
            return ""
        return "关于用户的已知信息(供参考,与事实冲突以对话为准):\n" + "\n".join(parts)

    async def retrieve_text(self, user_id: int, query: str) -> str:
        """语义记忆检索 → 注入文本(仅供参考,无关请忽略)。"""
        try:
            hits = await self._store.search(
                embed=self._llm.embed, user_id=user_id, query=query, top_k=MEMORY_TOP_K
            )
        except Exception:
            logger.exception("记忆检索失败 user=%s", user_id)
            return ""
        if not hits:
            return ""
        lines = [f"- [{h.kind}] {h.content}" for h in hits]
        return "以下是你对用户的长期记忆(仅供参考,与当前问题无关请忽略):\n" + "\n".join(lines)
