"""Rerank 精排模块(261219 优化方向 02):可插拔 Reranker + 超时/fail-open/限流处理。

【RAG-340】对已授权候选分片做精排打分,输出新顺序与可观测耗时/错误/用量。
【执行流程】把候选转为纯文本(标题+章节+正文,截断上限)→ 按 provider 选择
DashScope rerank HTTP 或本地 lexical 规则打分 → 校验返回下标与分数 → 按分数降序
取 top_n → 记录 latency_ms/tokens/fallback;HTTP 429/5xx 退避重试,欠费/额度错误
立即抛出(由调用方 fail-open 或上报),绝不在此修改 embedding 模型。
【潜在问题/优化方向】DashScope rerank 会把 query+文档片段发往外部端点,生产启用前
需做数据分级合规评估;当前重试最多 3 次,持续限流时应降低并发或错峰调用。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, Protocol

import httpx

logger = logging.getLogger("rag_server.knowledge.rerank")

_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_NEG_RE = re.compile(r"\b(?:not|no|never|without|inhibit\w*|prevent\w*|decrease\w*|increase\w*|suppress\w*|block\w*)\b|不|没有|禁止|抑制|减少|增加", re.IGNORECASE)
_NUM_RE = re.compile(r"\d+(?:\.\d+)?%?")
_QUOTA_MARKERS = (
    "arrearage",
    "free allocated quota",
    "budgetlimitexceeded",
    "insufficient_balance",
    "余额不足",
    "欠费",
    "access denied",
)


class RerankError(RuntimeError):
    """rerank 调用/解析失败(可由调用方 fail-open 回退原序)。"""


class RerankQuotaError(RerankError):
    """欠费/额度耗尽,不得静默重试掩盖,需上报并停止调用。"""


@dataclass(frozen=True)
class RerankConfig:
    enabled: bool = False
    provider: str = "dashscope"  # dashscope | local | lexical
    model: str = "qwen3-rerank"
    base_url: str = (
        "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    )
    api_key: str = ""
    top_n: int = 50
    timeout_ms: int = 2000
    fail_open: bool = True
    concurrency: int = 4
    doc_max_chars: int = 2000
    max_attempts: int = 3

    def to_spec(self) -> dict[str, Any]:
        """写入 eval_spec/trace 的脱敏配置(不含 api_key)。"""
        return {
            "enabled": bool(self.enabled),
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "top_n": int(self.top_n),
            "timeout_ms": int(self.timeout_ms),
            "fail_open": bool(self.fail_open),
            "concurrency": int(self.concurrency),
            "doc_max_chars": int(self.doc_max_chars),
        }


@dataclass
class RerankItem:
    """进入 rerank 的候选:仅传授权并回查后的 chunk 文本(不传评测题面/答案)。"""

    chunk_id: int
    doc_id: str
    title: str
    content: str
    section_path: str = ""

    def text_for_rerank(self, max_chars: int = 2000) -> str:
        parts = [p.strip() for p in (self.title, self.section_path, self.content) if p and p.strip()]
        raw = "\n".join(parts)
        return raw[:max_chars] if max_chars > 0 else raw


@dataclass
class RerankOutcome:
    """rerank 结果:有序 chunk_id + 分数 + 调用审计(失败时 fallback=True)。"""

    ordered_chunk_ids: list[int]
    scores: dict[int, float] = field(default_factory=dict)
    used: bool = False
    fallback: bool = False
    error: str | None = None
    provider: str = ""
    model: str = ""
    latency_ms: int = 0
    tokens: int = 0
    calls: int = 0
    attempts: int = 0
    cache_hits: int = 0
    computed_docs: int = 0

    def to_trace(self) -> dict[str, Any]:
        return {
            "used": bool(self.used),
            "fallback": bool(self.fallback),
            "error": self.error,
            "provider": self.provider,
            "model": self.model,
            "latency_ms": int(self.latency_ms),
            "tokens": int(self.tokens),
            "calls": int(self.calls),
            "attempts": int(self.attempts),
            "scored_count": len(self.scores),
            "cache_hits": int(self.cache_hits),
            "computed_docs": int(self.computed_docs),
        }


class Reranker(Protocol):
    config: RerankConfig

    async def rerank(
        self, query: str, items: Sequence[RerankItem], *, top_n: int | None = None
    ) -> RerankOutcome: ...


def _tokenize(text: str) -> set[str]:
    low = str(text or "").lower()
    terms: set[str] = set()
    for m in _ASCII_TOKEN_RE.findall(low):
        if len(m) >= 2:
            terms.add(m)
    for run in _CJK_RUN_RE.findall(low):
        if len(run) >= 2:
            terms.update(run[i : i + 2] for i in range(len(run) - 1))
        else:
            terms.add(run)
    return terms


class LexicalReranker:
    """本地确定性规则重排(测试/无外部依赖兜底):词面 + 标题 + 否定/数字一致性。"""

    def __init__(self, config: RerankConfig) -> None:
        self.config = config

    async def rerank(
        self, query: str, items: Sequence[RerankItem], *, top_n: int | None = None
    ) -> RerankOutcome:
        started = time.perf_counter()
        limit = max(1, int(top_n or self.config.top_n or len(items)))
        q_terms = _tokenize(query)
        q_neg = {m.group(0).lower() for m in _NEG_RE.finditer(query)}
        q_nums = set(_NUM_RE.findall(query))
        scored: list[tuple[float, int]] = []
        for idx, item in enumerate(items):
            content_terms = _tokenize(item.content)
            title_terms = _tokenize(item.title)
            content_hits = len(q_terms & content_terms)
            title_hits = len(q_terms & title_terms)
            score = 1.0 * content_hits + 2.0 * title_hits
            if q_terms:
                score = score / max(1.0, len(q_terms) ** 0.5)
            if q_neg:
                doc_neg = {m.group(0).lower() for m in _NEG_RE.finditer(item.content)}
                if q_neg & doc_neg:
                    score += 1.5
                elif doc_neg:
                    score -= 0.5
            if q_nums:
                doc_text = item.text_for_rerank(self.config.doc_max_chars)
                score += 0.8 * sum(1 for num in q_nums if num in doc_text)
            scored.append((score, idx))
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        ordered_ids = [items[idx].chunk_id for _, idx in scored[:limit]]
        scores = {items[idx].chunk_id: round(float(score), 6) for score, idx in scored}
        return RerankOutcome(
            ordered_chunk_ids=ordered_ids,
            scores=scores,
            used=True,
            fallback=False,
            provider="lexical",
            model="lexical-rule-v1",
            latency_ms=int((time.perf_counter() - started) * 1000),
            tokens=0,
            calls=0,
            attempts=1,
        )


class DashScopeReranker:
    """DashScope 文本 rerank HTTP 适配器(支持 qwen3-rerank / gte-rerank-v2)。"""

    provider_name = "dashscope"

    def __init__(self, config: RerankConfig, *, client: httpx.AsyncClient | None = None) -> None:
        self.config = config
        self._semaphore = asyncio.Semaphore(max(1, int(config.concurrency or 4)))
        self._client = client
        self._owns_client = client is None
        # 欠费熔断:一旦收到 Arrearage/额度耗尽,后续请求直接抛出不再发 HTTP(避免继续烧/刷接口)
        self._quota_error: str | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(max(0.2, self.config.timeout_ms / 1000.0) + 1.0)
            )
        return self._client

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    @staticmethod
    def _classify_http_error(status_code: int, body: str) -> tuple[bool, RerankError]:
        low = (body or "").lower()
        if any(marker in low for marker in _QUOTA_MARKERS):
            return False, RerankQuotaError(f"rerank quota/arrearage: status={status_code} body={body[:200]}")
        if status_code in (429, 500, 502, 503, 504) or any(
            marker in low for marker in ("throttl", "rate limit", "too many requests", "overloaded")
        ):
            return True, RerankError(f"rerank transient error: status={status_code} body={body[:200]}")
        return False, RerankError(f"rerank http error: status={status_code} body={body[:200]}")

    def _request_payload(self, query: str, docs: list[str], limit: int) -> dict[str, Any]:
        return {
            "model": self.config.model,
            "input": {"query": str(query or ""), "documents": docs},
            "parameters": {"top_n": limit, "return_documents": False},
        }

    def _request_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _extract_results(body: Any) -> Any:
        return ((body.get("output") or {}).get("results")) if isinstance(body, dict) else None

    async def rerank(
        self, query: str, items: Sequence[RerankItem], *, top_n: int | None = None
    ) -> RerankOutcome:
        started = time.perf_counter()
        if self._quota_error:
            raise RerankQuotaError(self._quota_error)
        if not items:
            return RerankOutcome(
                ordered_chunk_ids=[],
                used=True,
                provider=self.provider_name,
                model=self.config.model,
                latency_ms=0,
                calls=0,
            )
        limit = max(1, min(int(top_n or self.config.top_n or len(items)), len(items)))
        docs = [item.text_for_rerank(self.config.doc_max_chars) for item in items]
        payload = self._request_payload(query, docs, limit)
        headers = self._request_headers()
        attempts = 0
        tokens = 0
        last_error: RerankError | None = None
        timeout_s = max(0.2, self.config.timeout_ms / 1000.0)
        async with self._semaphore:
            for attempt in range(1, max(1, int(self.config.max_attempts)) + 1):
                attempts = attempt
                try:
                    client = self._get_client()
                    resp = await asyncio.wait_for(
                        client.post(self.config.base_url, headers=headers, json=payload),
                        timeout=timeout_s,
                    )
                except TimeoutError:
                    last_error = RerankError(f"rerank timeout after {self.config.timeout_ms}ms")
                    if attempt < self.config.max_attempts:
                        await asyncio.sleep(min(1.5, 0.3 * attempt))
                        continue
                    break
                except Exception as exc:
                    last_error = RerankError(f"rerank network error: {exc.__class__.__name__}: {exc}")
                    if attempt < self.config.max_attempts:
                        await asyncio.sleep(min(1.5, 0.3 * attempt))
                        continue
                    break
                if resp.status_code != 200:
                    retryable, err = self._classify_http_error(resp.status_code, resp.text)
                    last_error = err
                    if not retryable:
                        # 欠费/鉴权错误立即抛出并熔断,不做重试掩盖
                        if isinstance(err, RerankQuotaError):
                            self._quota_error = str(err)
                        raise err
                    if attempt < self.config.max_attempts:
                        await asyncio.sleep(min(2.0, 0.5 * attempt))
                        continue
                    break
                try:
                    body = resp.json()
                except ValueError as exc:
                    last_error = RerankError(f"rerank invalid json: {exc}")
                    break
                usage = body.get("usage") if isinstance(body, dict) else None
                if isinstance(usage, dict):
                    tokens += int(usage.get("total_tokens", 0) or 0)
                raw_results = self._extract_results(body)
                if not isinstance(raw_results, list) or not raw_results:
                    last_error = RerankError("rerank empty results")
                    break
                scores: dict[int, float] = {}
                valid = 0
                for entry in raw_results:
                    if not isinstance(entry, dict):
                        continue
                    raw_index = entry.get("index")
                    if not isinstance(raw_index, (int, str)):
                        continue
                    try:
                        idx = int(raw_index)
                    except (TypeError, ValueError):
                        continue
                    if idx < 0 or idx >= len(items):
                        continue
                    raw_score = entry.get("relevance_score")
                    if not isinstance(raw_score, (int, float)):
                        continue
                    score = float(raw_score)
                    if not math.isfinite(score):
                        continue
                    valid += 1
                    prev = scores.get(items[idx].chunk_id)
                    scores[items[idx].chunk_id] = score if prev is None else max(prev, score)
                if valid == 0:
                    last_error = RerankError("rerank no valid scores")
                    break
                # 未返回的候选视为最低分并保持原相对顺序
                order = sorted(
                    range(len(items)),
                    key=lambda i: (
                        -(scores.get(items[i].chunk_id, float("-inf"))),
                        i,
                    ),
                )
                ordered_ids = [items[i].chunk_id for i in order[:limit]]
                return RerankOutcome(
                    ordered_chunk_ids=ordered_ids,
                    scores=scores,
                    used=True,
                    fallback=False,
                    provider=self.provider_name,
                    model=self.config.model,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    tokens=tokens,
                    calls=1,
                    attempts=attempts,
                )
        raise last_error or RerankError("rerank failed")


class LocalReranker(DashScopeReranker):
    """本地 OpenAI/`llama.cpp` 风格 `/v1/rerank` 适配器(如 Qwen3-Reranker-0.6B)。

    请求: `{"model", "query", "documents", "top_n"}`;
    响应兼容 `{"results":[{"index","relevance_score"}], "usage":{...}}`(llama-server `/v1/rerank`)。
    本地进程内按 (base_url, model, query, doc_text) 缓存确定性打分, 跨 run 复用同一 query/doc
    时只对未缓存文档调用 llama-server; trace 记录 cache_hits/computed_docs 以便审计。
    """

    provider_name = "local"
    _score_cache: ClassVar[dict[str, float]] = {}
    _CACHE_LIMIT = 500_000

    def _cache_key(self, query: str, doc: str) -> str:
        return hashlib.sha256(
            f"{self.config.base_url}|{self.config.model}|{query}|{doc}".encode()
        ).hexdigest()

    def _request_payload(self, query: str, docs: list[str], limit: int) -> dict[str, Any]:
        return {
            "model": self.config.model,
            "query": str(query or ""),
            "documents": docs,
            "top_n": limit,
        }

    def _request_headers(self) -> dict[str, str]:
        return {"Content-Type": "application/json"}

    @staticmethod
    def _extract_results(body: Any) -> Any:
        if not isinstance(body, dict):
            return None
        return body.get("results") or ((body.get("output") or {}).get("results"))

    async def rerank(
        self, query: str, items: Sequence[RerankItem], *, top_n: int | None = None
    ) -> RerankOutcome:
        started = time.perf_counter()
        if not items:
            return RerankOutcome(
                ordered_chunk_ids=[],
                used=True,
                provider=self.provider_name,
                model=self.config.model,
                latency_ms=0,
                calls=0,
            )
        limit = max(1, min(int(top_n or self.config.top_n or len(items)), len(items)))
        docs = [item.text_for_rerank(self.config.doc_max_chars) for item in items]
        cached: dict[int, float] = {}
        missing_positions: list[int] = []
        missing_items: list[RerankItem] = []
        for pos, (item, doc) in enumerate(zip(items, docs, strict=True)):
            key = self._cache_key(str(query or ""), doc)
            val = self._score_cache.get(key)
            if val is None:
                missing_positions.append(pos)
                missing_items.append(
                    RerankItem(
                        chunk_id=pos,
                        doc_id=item.doc_id,
                        title=item.title,
                        content=item.content,
                        section_path=item.section_path,
                    )
                )
            else:
                cached[pos] = val
        tokens = calls = attempts = 0
        if missing_items:
            outcome = await super().rerank(query, missing_items, top_n=limit)
            tokens = int(outcome.tokens or 0)
            calls = int(outcome.calls or 0)
            attempts = int(outcome.attempts or 0)
            for pos, score in outcome.scores.items():
                if 0 <= int(pos) < len(docs):
                    cached[int(pos)] = float(score)
                self._score_cache[self._cache_key(str(query or ""), docs[int(pos)])] = float(score)
            if len(self._score_cache) > self._CACHE_LIMIT:
                # simple truncation: keep latter half to avoid unbounded memory
                for k in list(self._score_cache.keys())[: self._CACHE_LIMIT // 2]:
                    self._score_cache.pop(k, None)
        scores: dict[int, float] = {}
        valid = 0
        for pos, item in enumerate(items):
            score = cached.get(pos)
            if score is None:
                continue
            valid += 1
            scores[item.chunk_id] = float(score)
        if valid == 0:
            raise RerankError("rerank no valid scores")
        order = sorted(
            range(len(items)),
            key=lambda i: (
                -(cached.get(i, float("-inf"))),
                i,
            ),
        )
        ordered_ids = [items[i].chunk_id for i in order[:limit]]
        return RerankOutcome(
            ordered_chunk_ids=ordered_ids,
            scores=scores,
            used=True,
            fallback=False,
            provider=self.provider_name,
            model=self.config.model,
            latency_ms=int((time.perf_counter() - started) * 1000),
            tokens=tokens,
            calls=calls,
            attempts=attempts,
            cache_hits=len(docs) - len(missing_items),
            computed_docs=len(missing_items),
        )


def build_reranker(config: RerankConfig) -> Reranker | None:
    """按配置构造 reranker;未启用返回 None。"""
    if not config.enabled:
        return None
    provider = str(config.provider or "dashscope").lower()
    if provider == "lexical":
        return LexicalReranker(config)
    if provider == "local":
        return LocalReranker(config)
    if provider == "dashscope":
        return DashScopeReranker(config)
    raise ValueError(f"不支持的 rerank provider: {provider}")


def rerank_config_from_settings(settings: Any, *, overrides: dict[str, Any] | None = None) -> RerankConfig:
    """从 Settings 构造 RerankConfig,allow overrides(评测 options.rerank)。"""
    opts = dict(overrides or {})
    api_key = str(
        opts.get("api_key")
        or getattr(settings, "knowledge_rerank_api_key", "")
        or getattr(settings, "llm_embed_api_key", "")
        or getattr(settings, "llm_api_key", "")
        or ""
    )
    return RerankConfig(
        enabled=bool(opts.get("enabled", getattr(settings, "knowledge_rerank_enabled", False))),
        provider=str(opts.get("provider") or getattr(settings, "knowledge_rerank_provider", "dashscope")),
        model=str(opts.get("model") or getattr(settings, "knowledge_rerank_model", "qwen3-rerank")),
        base_url=str(opts.get("base_url") or getattr(settings, "knowledge_rerank_base_url", "")),
        api_key=api_key,
        top_n=int(opts.get("top_n") or getattr(settings, "knowledge_rerank_top_n", 50) or 50),
        timeout_ms=int(opts.get("timeout_ms") or getattr(settings, "knowledge_rerank_timeout_ms", 2000) or 2000),
        fail_open=bool(opts.get("fail_open", getattr(settings, "knowledge_rerank_fail_open", True))),
        concurrency=int(opts.get("concurrency") or getattr(settings, "knowledge_rerank_concurrency", 4) or 4),
        doc_max_chars=int(
            opts.get("doc_max_chars") or getattr(settings, "knowledge_rerank_doc_max_chars", 2000) or 2000
        ),
        max_attempts=int(opts.get("max_attempts") or 3),
    )


def rerank_items_from_chunks(chunks: Sequence[Any]) -> list[RerankItem]:
    """把 RetrievedChunk/沙盒 chunk 统一转成 RerankItem。"""
    items: list[RerankItem] = []
    for chunk in chunks:
        items.append(
            RerankItem(
                chunk_id=int(getattr(chunk, "chunk_id", 0) or 0),
                doc_id=str(getattr(chunk, "doc_id", "") or ""),
                title=str(getattr(chunk, "title", "") or ""),
                content=str(getattr(chunk, "content", "") or ""),
                section_path=str(getattr(chunk, "section_path", "") or ""),
            )
        )
    return items
