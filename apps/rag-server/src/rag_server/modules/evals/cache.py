# ruff: noqa: RUF002, RUF003
"""评测平台持久化 Embedding 缓存（SQLite）+ 可缓存 LlmClient 包装。

目的：
- 沙盒/生产检索评测复用同一份向量（content_hash + model + dim）；
- 避免重复评测时重复消耗 embedding token（Run #14 曾每次 run 重嵌 12k chunks）；
- 记录 embedding token / 调用次数 / 命中率进入 run 成本口径。

设计：
- 标准库 sqlite3（无新依赖），WAL 模式；表 embeddings(key PK, vector BLOB, tokens, ...)；
- key = sha256(embed_model|dim|text) 的十六进制；
- 向量用 array('f') 二进制存储，避免 JSON 膨胀；
- CachedEmbeddingClient 对外暴露与 LlmClient 相同的 embed()，供 SandboxRetriever /
  KnowledgeRetriever 透明使用。
"""

from __future__ import annotations

import array
import hashlib
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("rag_server.evals.cache")


def default_cache_dir(settings: Any = None) -> Path:
    configured = str(getattr(settings, "eval_vector_cache_dir", "") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    # modules/evals/cache.py -> apps/rag-server
    base = Path(__file__).resolve().parents[4]
    return (base / "storage" / "eval_cache").resolve()


def _estimate_tokens(text: str) -> int:
    # 粗估：CJK 约 1 字 1 token，其他 /3；仅在上游未返回 usage 时兜底
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = max(0, len(text) - cjk)
    return max(1, cjk + (other + 2) // 3)


class EmbeddingCache:
    """SQLite 持久化文本向量缓存（线程安全，可在同一进程并发调用）。"""

    def __init__(self, path: Path, *, embed_model: str, dim: int) -> None:
        self.path = Path(path)
        self.embed_model = str(embed_model or "")
        self.dim = int(dim)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS embeddings (
                key TEXT PRIMARY KEY,
                model TEXT NOT NULL,
                dim INTEGER NOT NULL,
                vector BLOB NOT NULL,
                tokens INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            )
            """
        )
        self._conn.commit()
        self._mem: dict[str, list[float] | None] = {}

    def key_for(self, text: str) -> str:
        payload = f"{self.embed_model}|{self.dim}|{text}".encode()
        return hashlib.sha256(payload).hexdigest()

    def get(self, text: str) -> list[float] | None:
        key = self.key_for(text)
        if key in self._mem:
            return self._mem[key]
        with self._lock:
            row = self._conn.execute(
                "SELECT vector FROM embeddings WHERE key = ? AND model = ? AND dim = ?",
                (key, self.embed_model, self.dim),
            ).fetchone()
        if row is None:
            self._mem[key] = None
            return None
        arr = array.array("f")
        arr.frombytes(row[0])
        vector = list(arr)
        self._mem[key] = vector
        return vector

    def put(self, text: str, vector: list[float], tokens: int = 0) -> None:
        if not vector:
            return
        arr = array.array("f", [float(v) for v in vector])
        key = self.key_for(text)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO embeddings(key, model, dim, vector, tokens, created_at)
                VALUES(?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET vector=excluded.vector, tokens=excluded.tokens
                """,
                (key, self.embed_model, self.dim, arr.tobytes(), int(tokens), time.time()),
            )
            self._conn.commit()
        self._mem[key] = list(vector)

    def put_many(self, pairs: list[tuple[str, list[float]]], tokens: int = 0) -> None:
        rows = []
        now = time.time()
        for text, vector in pairs:
            if not vector:
                continue
            arr = array.array("f", [float(v) for v in vector])
            key = self.key_for(text)
            rows.append((key, self.embed_model, self.dim, arr.tobytes(), int(tokens), now))
        if not rows:
            return
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO embeddings(key, model, dim, vector, tokens, created_at)
                VALUES(?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET vector=excluded.vector, tokens=excluded.tokens
                """,
                rows,
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class CachedEmbeddingClient:
    """包装 LlmClient：按文本级缓存 embedding，并累计 token/命中统计。

    暴露属性：chat_model、embed_model；方法：embed()（与 LlmClient 兼容）。
    """

    def __init__(
        self,
        llm: Any,
        *,
        cache: EmbeddingCache,
        stats: dict[str, int] | None = None,
    ) -> None:
        self._llm = llm
        self._cache = cache
        self._stats = stats if stats is not None else {}
        for key in ("calls", "hits", "misses", "tokens", "embed_ms"):
            self._stats.setdefault(key, 0)
        self.chat_model = str(getattr(llm, "chat_model", "") or "")
        self.embed_model = str(getattr(llm, "embed_model", "") or cache.embed_model)

    @property
    def stats(self) -> dict[str, int]:
        return self._stats

    def reset_stats(self) -> None:
        for key in ("calls", "hits", "misses", "tokens", "embed_ms"):
            self._stats[key] = 0

    async def embed(self, input: str | list[str]) -> list[list[float]]:
        batch = [input] if isinstance(input, str) else list(input)
        if not batch:
            return []
        self._stats["calls"] += 1
        vectors: list[list[float] | None] = [self._cache.get(text) for text in batch]
        missing_positions = [idx for idx, vec in enumerate(vectors) if vec is None]
        hits = len(batch) - len(missing_positions)
        self._stats["hits"] += hits
        if not missing_positions:
            return [vec or [] for vec in vectors]
        self._stats["misses"] += len(missing_positions)
        missing_texts = [batch[idx] for idx in missing_positions]
        start = time.perf_counter()
        tokens = 0
        embed_with_usage = getattr(self._llm, "embed_with_usage", None)
        if callable(embed_with_usage):
            new_vectors, tokens = await embed_with_usage(missing_texts)
        else:
            new_vectors = await self._llm.embed(missing_texts)
            tokens = sum(_estimate_tokens(text) for text in missing_texts)
        self._stats["embed_ms"] += int((time.perf_counter() - start) * 1000)
        self._stats["tokens"] += int(tokens or 0)
        if len(new_vectors) != len(missing_texts):
            raise RuntimeError(
                f"embedding 返回数量不一致: expected={len(missing_texts)} actual={len(new_vectors)}"
            )
        self._cache.put_many(
            [(text, vec) for text, vec in zip(missing_texts, new_vectors, strict=True)],
            tokens=int(tokens or 0),
        )
        for position, vec in zip(missing_positions, new_vectors, strict=True):
            vectors[position] = vec
        return [vec or [] for vec in vectors]

    async def chat(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover - 透传兜底
        return await self._llm.chat(*args, **kwargs)

    async def chat_with_usage(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover
        fn = getattr(self._llm, "chat_with_usage", None)
        if callable(fn):
            return await fn(*args, **kwargs)
        return await self._llm.chat(*args, **kwargs)


def write_cache_meta(path: Path, meta: dict[str, Any]) -> None:
    try:
        path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:  # pragma: no cover
        logger.debug("写缓存元数据失败 path=%s", path, exc_info=True)
