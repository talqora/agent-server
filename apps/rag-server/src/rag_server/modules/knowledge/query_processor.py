# ruff: noqa: RUF001
"""查询理解与受控改写(query_processor,261219 优化方向 05/11)。

【RAG-300】把用户原始消息转成可检索 query,并做类型识别/守卫/回退。
【执行流程】去掉 @mention 与控制符并压缩空白 → 长消息抽取尾部问题句 → 按规则识别
查询类型(多轮/否定/多目标/实体缩写/口语/跨语言) → 规则或可选 LLM 受控改写 →
守卫校验(否定/数字/实体/引号必须保留、长度上限) → 守卫失败或异常回退原 query。
【潜在问题/优化方向】规则词表覆盖有限(CJK 指代/否定),后续可在中文 golden set 上补
词典并灰度开启 LLM 改写;LLM 改写缓存目前为进程内字典,多副本部署需换共享缓存。
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

LLM_REWRITE_SYSTEM_PROMPT = (
    "你是检索查询改写器。只输出 JSON,不要解释。规则:保留否定词/数字/实体/引号;"
    "不得引入原文没有的事实;仅当需要消解指代/口语/错别字/跨语言时改写;"
    '输出格式:{"query_type":"...","standalone_query":"...","variants":[],'
    '"constraints":{"negations":[],"entities":[],"numbers":[]},"reason":"...","confidence":0.0}'
)

_MENTION_RE = re.compile(r"(?:^|\s)@[\w\u4e00-\u9fff][\w\u4e00-\u9fff.\-]*")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WS_RE = re.compile(r"\s+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,}")
_SENTENCE_RE = re.compile(r"[^。！？!?.\n]+[。！？!?.]?")
_QUESTION_CUE_RE = re.compile(
    r"(什么|怎么|如何|为什么|为何|哪些|哪个|哪里|多少|是否|能否|可否|区别|对比|比较|含义|定义|"
    r"吗|呢|？|\?|what|how|why|which|when|where|who|does|do|is|are|can|compare|difference)",
    re.IGNORECASE,
)
_PRONOUN_RE = re.compile(
    r"(它|这个|那个|该|上面|上述|刚才|前面|这份|此|其|they|them|their|it|this|that|those|these)",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(
    r"(\b(?:not|no|never|without|none|neither|nor|absent|inhibit\w*|prevent\w*|lack\w*|"
    r"fail\w*|block\w*|suppress\w*|decrease\w*|reduce\w*|increase\w*)\b|"
    r"不|没有|并非|不是|无法|不能|不会|禁止|避免|除外|缺少|抑制|阻止|减少|降低|增加|升高)",
    re.IGNORECASE,
)
_NEG_CORE_RE = re.compile(
    r"(\b(?:not|no|never|without|none|neither|nor|absent|lack\w*|fail\w*|n't)\b|"
    r"不|没有|并非|不是|无法|不能|不会|禁止|避免|除外|缺少)",
    re.IGNORECASE,
)
_POLARITY_RE = re.compile(
    r"(\b(?:inhibit\w*|prevent\w*|block\w*|suppress\w*|decrease\w*|reduce\w*|increase\w*)\b|"
    r"抑制|阻止|减少|降低|增加|升高)",
    re.IGNORECASE,
)
_COMPARE_RE = re.compile(
    r"(\b(?:vs\.?|versus|compare|comparison|difference|differences|both|between)\b|"
    r"区别|对比|比较|差异|不同|两者|分别)",
    re.IGNORECASE,
)
_ENTITY_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,}\b|\b[A-Za-z]+\d+[A-Za-z0-9-]*\b|[α-ωΑ-Ω]+(?:[-/][A-Za-z0-9α-ωΑ-Ω]+)*")
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?%?")
_QUOTED_RE = re.compile(r"[\"“”'‘’]([^\"“”'‘’]+)[\"“”'‘’]")
_COLLOQUIAL_RE = re.compile(r"(啥|咋|咋样|咋办|咋回事|咋整|能不能|可不可以|那个啥|那啥|咋说|嘛|呗|哈)")
_TYPO_RE = re.compile(r"(.)\1{2,}")
_INTERROGATIVE_STRIP_RE = re.compile(
    r"(请问|请帮我|帮我|我想知道|告诉我|有哪些|是什么|什么意思|什么|怎么|如何|为什么|为何|哪些|哪个|哪里|"
    r"多少|是否|能否|可以|吗|呢|区别|对比|比较|\?|？|。|！|!|,|，)"
)

# 进程内改写缓存:{key: (expires_at, ProcessedQuery)}
_REWRITE_CACHE: dict[str, tuple[float, ProcessedQuery]] = {}
_REWRITE_CACHE_MAX = 2048


@dataclass
class ProcessedQuery:
    original: str
    normalized: str
    retrieval_query: str
    query_type: str
    tags: list[str] = field(default_factory=list)
    variants: list[str] = field(default_factory=list)
    constraints: dict[str, Any] = field(default_factory=dict)
    guard_result: dict[str, Any] = field(default_factory=dict)
    fallback_used: bool = False
    mode: str = "rule"
    reason: str = ""
    latency_ms: int = 0
    tokens: int = 0
    rewrite_calls: int = 0
    history_used: int = 0
    llm_used: bool = False
    llm_model: str = ""

    @property
    def query_hash(self) -> str:
        return hashlib.sha256(self.normalized.encode("utf-8")).hexdigest()[:16]

    def to_trace(self, *, include_text: bool = False) -> dict[str, Any]:
        """返回可写日志/评测 trace 字段(默认不落原文,只留 hash 与长度)。"""
        trace: dict[str, Any] = {
            "query_hash": self.query_hash,
            "query_chars": len(self.retrieval_query),
            "original_chars": len(self.original),
            "query_type": self.query_type,
            "tags": list(self.tags),
            "rewrite_mode": self.mode,
            "rewrite_reason": self.reason,
            "guard_result": dict(self.guard_result),
            "fallback_used": bool(self.fallback_used),
            "changed": bool(self.retrieval_query != self.original),
            "variants_count": len(self.variants),
            "rewrite_latency_ms": int(self.latency_ms),
            "rewrite_tokens": int(self.tokens),
            "rewrite_calls": int(self.rewrite_calls),
            "history_used": int(self.history_used),
            "llm_used": bool(self.llm_used),
            "llm_model": self.llm_model,
            "constraints": dict(self.constraints),
        }
        if include_text:
            trace["original_query"] = self.original
            trace["normalized_query"] = self.normalized
            trace["retrieval_query"] = self.retrieval_query
            trace["variants"] = list(self.variants)
        return trace


def normalize_query(text: str, *, max_chars: int = 2000) -> str:
    """L0 规范化:去 @mention/控制符、压缩空白;不删除否定、数字、引号与实体。"""
    raw = str(text or "")
    raw = _MENTION_RE.sub("", raw)
    raw = _CONTROL_RE.sub("", raw)
    normalized = _WS_RE.sub(" ", raw).strip()
    if len(normalized) > max_chars:
        normalized = normalized[-max_chars:].strip()
    return normalized


def extract_question_segment(text: str, *, max_chars: int = 300) -> tuple[str, bool]:
    """从长消息里抽取真正的问题句(返回 片段, 是否抽取简化);短消息原样返回。"""
    normalized = normalize_query(text)
    if not normalized or len(normalized) <= max_chars:
        return normalized, False
    sentences = [s.strip() for s in _SENTENCE_RE.findall(normalized) if s.strip()]
    if not sentences:
        return normalized[-max_chars:].strip(), True
    # 从尾部向前找带问号/疑问词的句子;最多保留尾部 2 句且不超 max_chars
    picked: list[str] = []
    for sentence in reversed(sentences):
        if picked and len(" ".join([sentence, *picked])) > max_chars:
            break
        if _QUESTION_CUE_RE.search(sentence) or len(picked) < 2:
            picked.append(sentence)
        if len(picked) >= 2:
            break
    if not picked:
        picked = [sentences[-1]]
    candidate = " ".join(reversed(picked)).strip()
    if not candidate:
        candidate = normalized[-max_chars:].strip()
    if len(candidate) > max_chars:
        candidate = candidate[-max_chars:].strip()
    return candidate, candidate != normalized


def detect_query_types(query: str, *, history: Sequence[dict[str, Any]] | None = None) -> tuple[str, list[str]]:
    """规则识别查询类型;返回 (主类型, 全部命中标签)。"""
    text = str(query or "").strip()
    low = text.lower()
    tags: list[str] = []
    has_history = bool(history)
    if has_history and _PRONOUN_RE.search(text):
        tags.append("multi_turn")
    if _NEGATION_RE.search(text):
        tags.append("negation_polarity")
    if _COMPARE_RE.search(text):
        tags.append("multi_gold")
    if _ENTITY_RE.search(text):
        tags.append("entity_abbr")
    cjk_count = len(_CJK_RE.findall(text))
    latin_words = len(_LATIN_WORD_RE.findall(text))
    if cjk_count > 0 and latin_words >= 1 and cjk_count <= 4:
        tags.append("cross_language")
    if _COLLOQUIAL_RE.search(text) or _TYPO_RE.search(text) or (cjk_count and len(text) <= 4):
        tags.append("short_query_typo")
    if (
        any(token in low for token in (" vs ", "versus"))
        or ("和" in text and "区别" in text)
    ) and "multi_gold" not in tags:
        tags.append("multi_gold")
    # 主类型优先级:多轮 > 否定 > 多目标 > 实体 > 口语 > 跨语言 > fact_lookup
    priority = (
        "multi_turn",
        "negation_polarity",
        "multi_gold",
        "entity_abbr",
        "short_query_typo",
        "cross_language",
    )
    for name in priority:
        if name in tags:
            return name, tags
    return "fact_lookup", tags


def extract_constraints(text: str) -> dict[str, list[str]]:
    """抽取改写必须保留的约束:否定词、数字、实体/缩写、引号内容。"""
    raw = str(text or "")
    negations = sorted({m.group(0).lower() for m in _NEGATION_RE.finditer(raw)})
    numbers = sorted({m.group(0) for m in _NUMBER_RE.finditer(raw)})
    entities = sorted({m.group(0) for m in _ENTITY_RE.finditer(raw)})
    quoted = sorted({m.group(1).strip() for m in _QUOTED_RE.finditer(raw) if m.group(1).strip()})
    return {
        "negations": negations,
        "numbers": numbers,
        "entities": entities,
        "quoted": quoted,
    }


def check_guard(original: str, rewritten: str, *, max_chars: int = 300) -> dict[str, Any]:
    """确定性守卫:否定/数字/实体/引号保留 + 长度上限 + 非空。"""
    src = extract_constraints(original)
    dst = extract_constraints(rewritten)
    failures: list[str] = []
    if not rewritten.strip():
        failures.append("empty")
    limit = max(max_chars, len(original) * 2)
    if len(rewritten) > limit:
        failures.append(f"too_long({len(rewritten)}>{limit})")
    rewritten_low = rewritten.lower()
    src_core = {m.group(0).lower() for m in _NEG_CORE_RE.finditer(original)}
    dst_core = {m.group(0).lower() for m in _NEG_CORE_RE.finditer(rewritten)}
    src_polarity = {m.group(0).lower() for m in _POLARITY_RE.finditer(original)}
    dst_polarity = {m.group(0).lower() for m in _POLARITY_RE.finditer(rewritten)}
    if not src_core and dst_core:
        # 原文没有逻辑否定,改写不得新增否定以免翻转极性
        failures.append("negation_added")
    for token in sorted(src_core):
        # 逻辑否定词必须逐个保留(不能因同句出现 inhibit 等极性词就放行丢失 not)
        if token not in rewritten_low and token not in dst_core:
            failures.append(f"negation_lost:{token}")
    for token in sorted(src_polarity):
        if token not in rewritten_low and token not in dst_polarity:
            failures.append(f"polarity_lost:{token}")
    if not src_polarity and dst_polarity:
        failures.append("polarity_added")
    for key, label in (("numbers", "number"), ("entities", "entity"), ("quoted", "quoted")):
        target_norm = {v.lower() for v in dst[key]}
        for item in src[key]:
            if item.lower() not in target_norm and item.lower() not in rewritten.lower():
                failures.append(f"{label}_lost:{item}")
    ok = not failures
    return {
        "ok": ok,
        "failures": failures,
        "negations_source": src["negations"],
        "negations_rewritten": dst["negations"],
        "numbers_source": src["numbers"],
        "entities_source": src["entities"],
        "quoted_source": src["quoted"],
        "length_source": len(original),
        "length_rewritten": len(rewritten),
    }


def _topic_from_history(history: Sequence[dict[str, Any]], turns: int) -> str:
    """规则 standalone:从最近用户消息提取主题词(去疑问短语/标点),最多 40 字。"""
    for item in reversed(list(history)[-max(1, turns) :]):
        role = str(item.get("role") or "user")
        if role not in ("user", "assistant"):
            continue
        content = normalize_query(str(item.get("content") or ""))
        if not content:
            continue
        topic = _INTERROGATIVE_STRIP_RE.sub(" ", content)
        topic = _WS_RE.sub(" ", topic).strip(" ,;；")
        # 优先保留英文/数字实体,再补中文主题
        entities = [m.group(0) for m in _ENTITY_RE.finditer(content)]
        pieces = list(dict.fromkeys([*entities, topic])) if topic else entities
        merged = " ".join(p for p in pieces if p).strip()
        if merged:
            return merged[:40].strip()
    return ""


def rule_rewrite(
    query: str,
    *,
    history: Sequence[dict[str, Any]] | None = None,
    history_turns: int = 4,
) -> tuple[str, str, list[str]]:
    """L1 规则改写:多轮指代补主题;其余保持原 query;返回 (改写, 原因, 变体)。"""
    text = query.strip()
    if not text or not history:
        return text, "no_rewrite_rule_matched", []
    if not _PRONOUN_RE.search(text):
        return text, "no_rewrite_rule_matched", []
    topic = _topic_from_history(history, history_turns)
    if not topic:
        return text, "history_topic_missing", []
    if topic.lower() in text.lower():
        return text, "topic_already_present", []
    rewritten = f"{topic} {text}".strip()
    return rewritten, "standalone_topic_prepend", []


def _parse_llm_json(content: str) -> dict[str, Any] | None:
    raw = str(content or "").strip()
    if not raw:
        return None
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _filter_chat_kwargs(chat_fn: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """只传目标 chat 函数支持的参数(兼容测试 FakeLLM 只接受 messages)。"""
    if not kwargs:
        return {}
    try:
        sig = inspect.signature(chat_fn)
    except (TypeError, ValueError):
        return kwargs
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kwargs
    return {k: v for k, v in kwargs.items() if k in params}


async def llm_rewrite(
    query: str,
    *,
    history: Sequence[dict[str, Any]] | None,
    llm: Any,
    timeout_ms: int = 1500,
    max_chars: int = 300,
    model: str = "",
    temperature: float = 0.0,
    max_tokens: int = 512,
    disable_thinking: bool = True,
) -> tuple[str, str, list[str], int, int]:
    """L1 受控 LLM 改写:严格 JSON 输出 + 超时 + 守卫;返回 (改写, 原因, 变体, tokens, calls)。"""
    if llm is None:
        return query, "llm_unavailable", [], 0, 0
    system = LLM_REWRITE_SYSTEM_PROMPT
    history_text = "\n".join(
        f"{item.get('role', 'user')}: {str(item.get('content') or '')[:300]}"
        for item in list(history or [])[-6:]
    )
    user = f"历史:\n{history_text or '(无)'}\n当前问题:\n{query}"
    chat_options: dict[str, Any] = {
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
    }
    if model:
        chat_options["model"] = str(model)
    if disable_thinking:
        # Ollama OpenAI 兼容端点: reasoning_effort=none 关闭 qwen3.5 默认思考模式
        # (实测 top-level think=false 在 /v1/chat/completions 不生效;非 Ollama 服务忽略此字段)
        chat_options["extra_body"] = {"reasoning_effort": "none"}
    chat_target = getattr(llm, "chat_with_usage", None)
    if not callable(chat_target):
        chat_target = llm.chat
    call_kwargs = _filter_chat_kwargs(chat_target, chat_options)
    try:
        chat_out = await asyncio.wait_for(
            chat_target(
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                **call_kwargs,
            ),
            timeout=max(0.1, timeout_ms / 1000.0),
        )
        content = str(getattr(chat_out, "content", chat_out) or "")
        tokens = int(getattr(chat_out, "prompt_tokens", 0) or 0) + int(
            getattr(chat_out, "completion_tokens", 0) or 0
        )
    except TimeoutError:
        return query, "llm_timeout", [], 0, 1
    except Exception as exc:
        return query, f"llm_error:{exc.__class__.__name__}", [], 0, 1
    parsed = _parse_llm_json(content)
    if parsed is None:
        return query, "llm_parse_failed", [], tokens, 1
    rewritten = normalize_query(str(parsed.get("standalone_query") or ""))
    variants_raw = parsed.get("variants") or []
    variants = [
        normalize_query(str(v))
        for v in variants_raw[:3]
        if isinstance(v, str) and normalize_query(str(v)) and normalize_query(str(v)) != rewritten
    ]
    if not rewritten:
        return query, "llm_empty_query", [], tokens, 1
    if len(rewritten) > max_chars and len(rewritten) > len(query):
        return query, "llm_too_long", [], tokens, 1
    return rewritten, str(parsed.get("reason") or "llm_rewrite")[:120], variants, tokens, 1


def _prepare(
    query: str,
    *,
    history: Sequence[dict[str, Any]] | None,
    mode: str,
    max_chars: int,
    history_turns: int,
) -> tuple[str, str, str, bool, list[dict[str, Any]], str, list[str], dict[str, list[str]]]:
    """同步公共前置:规范化(off 保持原文) → 问题段抽取 → 类型识别与约束抽取。"""
    original = str(query or "").strip()
    effective_mode = str(mode or "off").lower()
    normalized = normalize_query(original) if effective_mode != "off" else original
    if effective_mode == "off":
        segment, extracted = normalized, False
    else:
        segment, extracted = extract_question_segment(normalized, max_chars=max(max_chars, 80))
    history_list = list(history or [])[-max(0, history_turns) :] if history else []
    query_type, tags = detect_query_types(segment, history=history_list)
    constraints = extract_constraints(segment)
    return original, normalized, segment, extracted, history_list, query_type, tags, constraints


def process_query(
    query: str,
    *,
    history: Sequence[dict[str, Any]] | None = None,
    mode: str = "rule",
    llm: Any = None,
    timeout_ms: int = 1500,
    max_chars: int = 300,
    history_turns: int = 4,
    cache_ttl_s: int = 3600,
    llm_model: str = "",
) -> ProcessedQuery:
    """同步查询处理入口:规范化 → 问题段抽取 → 类型识别 → 规则改写 → 守卫/回退。

    LLM 改写是异步的,请调用 `aprocess_query`;同步入口遇到 mode=llm 时降级为规则处理。
    """
    started = time.perf_counter()
    effective_mode = str(mode or "off").lower()
    if effective_mode == "llm":
        effective_mode = "rule"
    original, normalized, segment, extracted, history_list, query_type, tags, constraints = _prepare(
        query, history=history, mode=effective_mode, max_chars=max_chars, history_turns=history_turns
    )
    if not normalized:
        return ProcessedQuery(
            original=original,
            normalized="",
            retrieval_query="",
            query_type="fact_lookup",
            mode=effective_mode,
            reason="empty_query",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    retrieval_query = segment
    reason = "off_passthrough" if effective_mode == "off" else (
        "question_segment_extracted" if extracted else "normalized_only"
    )
    variants: list[str] = []
    fallback_used = False
    if effective_mode == "rule":
        rewritten, rewrite_reason, variants = rule_rewrite(
            segment, history=history_list, history_turns=history_turns
        )
        if rewritten != segment:
            guard = check_guard(segment, rewritten, max_chars=max(max_chars, len(segment) * 2))
            if guard["ok"]:
                retrieval_query = rewritten
                reason = f"{reason}+rule:{rewrite_reason}"
            else:
                fallback_used = True
                reason = f"{reason}+rule_guard_failed"
    guard_result = check_guard(
        retrieval_query, retrieval_query, max_chars=max(max_chars, len(retrieval_query) * 2)
    )
    return ProcessedQuery(
        original=original,
        normalized=normalized,
        retrieval_query=retrieval_query,
        query_type=query_type,
        tags=tags,
        variants=[v for v in variants if v != retrieval_query],
        constraints=constraints,
        guard_result=guard_result,
        fallback_used=fallback_used,
        mode=effective_mode,
        reason=reason,
        latency_ms=int((time.perf_counter() - started) * 1000),
        history_used=len(history_list) if _PRONOUN_RE.search(segment) else 0,
    )


def _rewrite_cache_key(
    segment: str, history_list: Sequence[dict[str, Any]], llm_model: str, max_chars: int
) -> str:
    return hashlib.sha256(
        json.dumps(
            {
                "q": segment,
                "history": [str(h.get("content") or "") for h in history_list],
                "mode": "llm",
                "model": llm_model,
                "max": max_chars,
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


async def aprocess_query(
    query: str,
    *,
    history: Sequence[dict[str, Any]] | None = None,
    mode: str = "rule",
    llm: Any = None,
    timeout_ms: int = 1500,
    max_chars: int = 300,
    history_turns: int = 4,
    cache_ttl_s: int = 3600,
    llm_model: str = "",
    temperature: float = 0.0,
    max_tokens: int = 512,
    disable_thinking: bool = True,
) -> ProcessedQuery:
    """异步查询处理入口:支持 mode=llm 的受控改写 + 缓存 + 守卫回退。"""
    started = time.perf_counter()
    effective_mode = str(mode or "off").lower()
    if effective_mode != "llm":
        return process_query(
            query,
            history=history,
            mode=effective_mode,
            llm=llm,
            timeout_ms=timeout_ms,
            max_chars=max_chars,
            history_turns=history_turns,
            cache_ttl_s=cache_ttl_s,
            llm_model=llm_model,
        )
    original, normalized, segment, extracted, history_list, query_type, tags, constraints = _prepare(
        query, history=history, mode="llm", max_chars=max_chars, history_turns=history_turns
    )
    if not normalized:
        return ProcessedQuery(
            original=original,
            normalized="",
            retrieval_query="",
            query_type="fact_lookup",
            mode="llm",
            reason="empty_query",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    base_reason = "question_segment_extracted" if extracted else "normalized_only"
    effective_model = str(llm_model or getattr(llm, "chat_model", "") or "")
    cache_key = _rewrite_cache_key(segment, history_list, effective_model, max_chars)
    now = time.time()
    cached = _REWRITE_CACHE.get(cache_key)
    if cached and cached[0] > now:
        cached_result = cached[1]
        return ProcessedQuery(
            original=original,
            normalized=normalized,
            retrieval_query=cached_result.retrieval_query,
            query_type=cached_result.query_type,
            tags=list(cached_result.tags),
            variants=list(cached_result.variants),
            constraints=dict(cached_result.constraints),
            guard_result=dict(cached_result.guard_result),
            fallback_used=cached_result.fallback_used,
            mode="llm",
            reason=f"{base_reason}+cache_hit",
            latency_ms=int((time.perf_counter() - started) * 1000),
            tokens=0,
            rewrite_calls=0,
            history_used=len(history_list) if _PRONOUN_RE.search(segment) else 0,
            llm_used=cached_result.llm_used,
            llm_model=cached_result.llm_model,
        )
    rewritten, rewrite_reason, variants, tokens, calls = await llm_rewrite(
        segment,
        history=history_list,
        llm=llm,
        timeout_ms=timeout_ms,
        max_chars=max_chars,
        model=effective_model,
        temperature=temperature,
        max_tokens=max_tokens,
        disable_thinking=disable_thinking,
    )
    llm_used = calls > 0 and rewrite_reason != "llm_timeout" and not rewrite_reason.startswith("llm_error")
    retrieval_query = segment
    reason = base_reason
    fallback_used = False
    error_markers = ("llm_timeout", "llm_unavailable", "llm_parse_failed", "llm_empty_query", "llm_too_long")
    if rewritten != segment:
        guard = check_guard(segment, rewritten, max_chars=max(max_chars, len(segment) * 2))
        if guard["ok"]:
            retrieval_query = rewritten
            reason = f"{base_reason}+llm:{rewrite_reason}"
        else:
            fallback_used = True
            variants = []
            reason = f"{base_reason}+llm_guard_failed:{','.join(guard['failures'][:3])}"
    elif rewrite_reason in error_markers or rewrite_reason.startswith("llm_error"):
        fallback_used = True
        reason = f"{base_reason}+llm:{rewrite_reason}"
    else:
        # LLM 正常返回且判定无需改写(standalone_query 与原 query 相同)不算回退
        reason = f"{base_reason}+llm:unchanged:{rewrite_reason}"
    guard_result = check_guard(
        retrieval_query, retrieval_query, max_chars=max(max_chars, len(retrieval_query) * 2)
    )
    result = ProcessedQuery(
        original=original,
        normalized=normalized,
        retrieval_query=retrieval_query,
        query_type=query_type,
        tags=tags,
        variants=[v for v in variants if v != retrieval_query],
        constraints=constraints,
        guard_result=guard_result,
        fallback_used=fallback_used,
        mode="llm",
        reason=reason,
        latency_ms=int((time.perf_counter() - started) * 1000),
        tokens=tokens,
        rewrite_calls=calls,
        history_used=len(history_list) if _PRONOUN_RE.search(segment) else 0,
        llm_used=llm_used,
        llm_model=effective_model,
    )
    if calls > 0 and cache_ttl_s > 0:
        if len(_REWRITE_CACHE) >= _REWRITE_CACHE_MAX:
            for old_key in sorted(_REWRITE_CACHE, key=lambda k: _REWRITE_CACHE[k][0])[:256]:
                _REWRITE_CACHE.pop(old_key, None)
        _REWRITE_CACHE[cache_key] = (time.time() + cache_ttl_s, result)
    return result
