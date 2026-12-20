# ruff: noqa: RUF001
"""递归字符切分:按分隔符层级(段落→行→空格→字符)尽量在自然边界处断开。

即 LangChain RecursiveCharacterTextSplitter 的语义:把长文切成不超过 chunk_size 的块,
相邻块保留 chunk_overlap 重叠,让跨块的句子在检索时仍能命中上下文。
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

# 默认分隔符层级:先按段落分,再行,再空格,最后单字符
DEFAULT_SEPARATORS: list[str] = ["\n\n", "\n", " ", ""]
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?;；])|(?<=\.)\s+|\n+")
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class SplitOptions:
    chunk_size: int
    chunk_overlap: int
    separators: list[str] | None = None


def split_text(text: str, opts: SplitOptions) -> list[str]:
    separators = opts.separators if opts.separators is not None else DEFAULT_SEPARATORS
    return [c for c in _split_recursive(text, separators, opts) if c.strip() != ""]


def estimate_tokens(text: str) -> int:
    """粗估 token 数:英文约 4 字符/token,中文偏 1,折中用 /3,仅用于元数据展示。"""
    return max(1, math.ceil(len(text) / 3))


def _split_recursive(text: str, separators: list[str], opts: SplitOptions) -> list[str]:
    final_chunks: list[str] = []

    # 选定本层分隔符:第一个在文中出现的;都不在则退到末位(通常是 "")
    separator = separators[-1]
    remaining: list[str] = []
    for i, s in enumerate(separators):
        if s == "":
            separator = s
            break
        if s in text:
            separator = s
            remaining = separators[i + 1 :]
            break

    splits = list(text) if separator == "" else text.split(separator)

    good_splits: list[str] = []
    for part in splits:
        if len(part) < opts.chunk_size:
            good_splits.append(part)
            continue
        # 单段已超长:先把攒着的合并出块,再对这段用更细的分隔符递归
        if good_splits:
            final_chunks.extend(_merge_splits(good_splits, separator, opts))
            good_splits = []
        if not remaining:
            final_chunks.append(part)
        else:
            final_chunks.extend(_split_recursive(part, remaining, opts))
    if good_splits:
        final_chunks.extend(_merge_splits(good_splits, separator, opts))
    return final_chunks


def _merge_splits(splits: list[str], separator: str, opts: SplitOptions) -> list[str]:
    """把若干小片用分隔符拼回不超过 chunk_size 的块,跨块滑窗保留 overlap。"""
    sep_len = len(separator)
    docs: list[str] = []
    window: list[str] = []
    total = 0

    def join() -> str:
        return separator.join(window).strip()

    for part in splits:
        add_len = len(part) + (sep_len if window else 0)
        if total + add_len > opts.chunk_size and window:
            doc = join()
            if doc:
                docs.append(doc)
            # 退栈:腾到能放下新片且重叠不超过 chunk_overlap
            while window and (total > opts.chunk_overlap or total + add_len > opts.chunk_size):
                total -= len(window[0]) + (sep_len if len(window) > 1 else 0)
                window.pop(0)
        window.append(part)
        total += len(part) + (sep_len if len(window) > 1 else 0)

    doc = join()
    if doc:
        docs.append(doc)
    return docs


# ── 结构感知/token-aware 切分 v2(DocumentIR → ChunkDraft) ──


@dataclass(frozen=True)
class StructuredSplitOptions:
    """结构切分参数:按估算 token 计长(target/max/overlap)+ 检索文本富化开关。"""

    target_tokens: int = 500
    max_tokens: int = 800
    overlap_tokens: int = 50
    include_title: bool = True
    include_section_path: bool = True
    title_max_chars: int = 200
    section_max_chars: int = 300


@dataclass(frozen=True)
class ChunkDraft:
    """结构切分产物:content 供展示引用,search_text 仅用于 embedding/BM25。"""

    content: str
    search_text: str
    title: str
    section_path: str
    chunk_type: str
    chunk_index: int
    token_count: int
    content_hash: str
    page_start: int | None = None
    page_end: int | None = None
    meta: dict[str, Any] | None = None


def estimate_tokens_precise(text: str) -> int:
    """估算 token:中文/日韩字符按 1,其余按 4 字符 1 token(比 len/3 更贴近 CJK 长文)。"""
    raw = str(text or "")
    if not raw.strip():
        return 0
    cjk = len(_CJK_RE.findall(raw))
    other = len(raw) - cjk
    return max(1, math.ceil(cjk + other / 4.0))


def build_search_text(
    title: str,
    section_path: str,
    content: str,
    *,
    include_title: bool = True,
    include_section_path: bool = True,
    title_max_chars: int = 0,
    section_max_chars: int = 300,
) -> str:
    """构造检索文本: `{title}\\n{section_path}\\n{content}`,空标题/空章节不拼、防重复。

    title_max_chars=0 表示不截断(保留原题名,便于与既有 title 嵌入缓存/口径一致);
    >0 时压缩空白并截断(结构切分 v2 默认 200 字符,防超长题名噪声)。
    """
    body = str(content or "").strip()
    raw_title = str(title or "")
    if title_max_chars and title_max_chars > 0:
        clean_title = _WS_RE.sub(" ", raw_title).strip()[:title_max_chars]
    else:
        clean_title = raw_title
    clean_section = _WS_RE.sub(" ", str(section_path or "")).strip()[:section_max_chars]
    parts: list[str] = []
    if include_title and clean_title and not body.startswith(clean_title):
        parts.append(clean_title)
    if include_section_path and clean_section and clean_section not in body[: max(120, len(clean_section))]:
        parts.append(clean_section)
        # 英文文本无 CJK 时与正文之间保留空格可读;连接统一用换行
    parts.append(body)
    joined = "\n".join(part for part in parts if part)
    return joined if joined.strip() else ""


def _split_sentences(text: str) -> list[str]:
    raw = str(text or "").strip()
    if not raw:
        return []
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(raw) if p and p.strip()]
    return parts or [raw]


def _pack_sentences(sentences: Sequence[str], max_tokens: int) -> list[str]:
    """把句子合并成不超过 max_tokens 的文本片段;单句超长时进一步按长度硬切。"""
    cap = max(50, int(max_tokens))
    out: list[str] = []
    buf: list[str] = []
    buf_tokens = 0
    for sentence in sentences:
        sent_tokens = estimate_tokens_precise(sentence)
        if sent_tokens > cap:
            if buf:
                out.append(" ".join(buf).strip())
                buf, buf_tokens = [], 0
            out.extend(_hard_split(sentence, cap))
            continue
        # 英文句子之间加空格,中文句末标点后不加(保持原样更贴近原文)
        sep = "" if _CJK_RE.search(sentence[-1:]) else " "
        add = sent_tokens + (1 if buf and sep else 0)
        if buf and buf_tokens + add > cap:
            out.append(" ".join(buf).strip())
            buf, buf_tokens = [], 0
            add = sent_tokens
        buf.append(sentence)
        buf_tokens += add
    if buf:
        out.append(" ".join(buf).strip())
    return [p for p in out if p]


def _hard_split(text: str, max_tokens: int) -> list[str]:
    """超长单句按字符硬切上限兜底(优先在空格/标点附近断开)。"""
    cap_chars = max(50, max_tokens * 4)
    pieces: list[str] = []
    remaining = str(text or "").strip()
    while len(remaining) > cap_chars:
        window = remaining[:cap_chars]
        cut = max(window.rfind("。"), window.rfind("."), window.rfind(";"), window.rfind(" "), window.rfind("，"))
        if cut < cap_chars // 2:
            cut = cap_chars - 1
        pieces.append(remaining[: cut + 1].strip())
        remaining = remaining[cut + 1 :].strip()
    if remaining:
        pieces.append(remaining)
    return pieces


def _table_units(text: str, max_tokens: int) -> list[str]:
    """表格按行组切分,每块重复表头与分隔行,避免表头丢失。"""
    lines = [ln.strip() for ln in str(text or "").split("\n") if ln.strip()]
    if not lines:
        return []
    header_rows = [lines[0]]
    data_rows = lines[1:]
    if len(data_rows) >= 1 and len(data_rows[0]) >= 3 and set(data_rows[0]) <= set("|-: "):
        header_rows.append(data_rows[0])
        data_rows = data_rows[1:]
    header = "\n".join(header_rows)
    if not data_rows:
        return [header]
    units: list[str] = []
    current = header
    current_tokens = estimate_tokens_precise(header)
    for row in data_rows:
        row_tokens = estimate_tokens_precise(row)
        if current_tokens + row_tokens > max_tokens and current != header:
            units.append(current)
            current = header
            current_tokens = estimate_tokens_precise(header)
        if estimate_tokens_precise(header + "\n" + row) > max_tokens:
            # 单行已超上限:仍保留表头 + 截断行(防止整表无法入库)
            row = row[: max_tokens * 4]
        current = current + "\n" + row
        current_tokens += row_tokens
    if current != header:
        units.append(current)
    return units


def _faq_units(text: str, max_tokens: int) -> list[str]:
    """FAQ 保持 Q+A 同块;答案过长时按句切并在每块前重复问题。"""
    lines = [ln.strip() for ln in str(text or "").split("\n") if ln.strip()]
    if not lines:
        return []
    question = lines[0]
    answer = "\n".join(lines[1:]) if len(lines) > 1 else ""
    whole = f"{question}\n{answer}".strip()
    if estimate_tokens_precise(whole) <= max_tokens:
        return [whole]
    q_tokens = estimate_tokens_precise(question) + 1
    cap = max(50, max_tokens - q_tokens)
    parts = _pack_sentences(_split_sentences(answer), cap)
    return [f"{question}\n{part}".strip() for part in parts] or [whole]


def _code_units(text: str, max_tokens: int) -> list[str]:
    """代码块优先整块保留;超长时按行切并重复围栏语言标记。"""
    lines = str(text or "").split("\n")
    if not lines:
        return []
    if estimate_tokens_precise("\n".join(lines)) <= max_tokens:
        return ["\n".join(lines).strip()]
    fence = lines[0].strip()[:10] if lines and lines[0].strip().startswith(("```", "~~~")) else "```"
    body = lines[1:-1] if lines and lines[-1].strip().startswith(("```", "~~~")) else lines
    units: list[str] = []
    buf: list[str] = []
    for line in body:
        if buf and estimate_tokens_precise("\n".join([fence, *buf, line, fence.rstrip("`")])) > max_tokens:
            units.append("\n".join([fence, *buf, fence]))
            buf = []
        buf.append(line)
    if buf:
        units.append("\n".join([fence, *buf, fence]))
    return units


def _list_units(text: str, max_tokens: int) -> list[str]:
    lines = [ln.strip() for ln in str(text or "").split("\n") if ln.strip()]
    units: list[str] = []
    buf: list[str] = []
    for line in lines:
        candidate = "\n".join([*buf, line])
        if buf and estimate_tokens_precise(candidate) > max_tokens:
            units.append("\n".join(buf))
            buf = [line]
        else:
            buf.append(line)
    if buf:
        units.append("\n".join(buf))
    return units


def _hash_content(text: str) -> str:
    normalized = _WS_RE.sub(" ", str(text or "").strip())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def split_document(doc: Any, opts: StructuredSplitOptions | None = None) -> list[ChunkDraft]:
    """把 DocumentIR 切成结构感知、无标题孤块、带 section_path/search_text 的 chunks。"""
    options = opts or StructuredSplitOptions()
    max_tokens = max(100, int(options.max_tokens))
    target_tokens = max(50, min(int(options.target_tokens), max_tokens))
    overlap_tokens = max(0, min(int(options.overlap_tokens), target_tokens // 2))
    title = str(getattr(doc, "title", "") or "").strip()
    blocks = list(getattr(doc, "blocks", None) or [])
    # 先由 heading 层级栈生成每个 block 的 section_path;heading 本身不入正文块
    stack: list[tuple[int, str]] = []
    sectioned: list[tuple[Any, str]] = []
    for block in blocks:
        btype = str(getattr(block, "type", "paragraph") or "paragraph")
        text = str(getattr(block, "text", "") or "").strip()
        if not text:
            continue
        if btype == "heading":
            level = max(1, int(getattr(block, "level", 1) or 1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, _WS_RE.sub(" ", text).strip()))
            block.section_path = " > ".join(t for _, t in stack)
            continue
        current_section = " > ".join(t for _, t in stack)
        block.section_path = current_section
        sectioned.append((block, current_section))

    if not sectioned:
        # 只有标题没有正文:保留一个极小标题块并标 heading_only,供质量统计显式识别
        heading_text = " > ".join(t for _, t in stack) or title
        if not heading_text.strip():
            return []
        content = heading_text.strip()
        return [
            ChunkDraft(
                content=content,
                search_text=build_search_text(
                    title,
                    "",
                    content,
                    include_title=options.include_title,
                    include_section_path=options.include_section_path,
                    title_max_chars=options.title_max_chars,
                    section_max_chars=options.section_max_chars,
                ),
                title=title,
                section_path="",
                chunk_type="heading_only",
                chunk_index=0,
                token_count=estimate_tokens_precise(content),
                content_hash=_hash_content(content),
            )
        ]

    drafts: list[ChunkDraft] = []

    def _emit(
        content: str,
        *,
        section_path: str,
        chunk_type: str,
        page_start: int | None,
        page_end: int | None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        text_value = content.strip()
        if not text_value:
            return
        search_text = build_search_text(
            title,
            section_path,
            text_value,
            include_title=options.include_title,
            include_section_path=options.include_section_path,
            title_max_chars=options.title_max_chars,
            section_max_chars=options.section_max_chars,
        )
        drafts.append(
            ChunkDraft(
                content=text_value,
                search_text=search_text,
                title=title,
                section_path=section_path,
                chunk_type=chunk_type,
                chunk_index=len(drafts),
                token_count=estimate_tokens_precise(text_value),
                content_hash=_hash_content(text_value),
                page_start=page_start,
                page_end=page_end,
                meta=meta,
            )
        )

    pending: dict[str, Any] | None = None
    last_tail: dict[tuple[str, str], list[str]] = {}

    def _tail_of(text_value: str) -> list[str]:
        if overlap_tokens <= 0:
            return []
        tail: list[str] = []
        tail_tokens = 0
        for sentence in reversed(_split_sentences(text_value)):
            st = estimate_tokens_precise(sentence)
            if tail_tokens + st > overlap_tokens:
                break
            tail.insert(0, sentence)
            tail_tokens += st
        return tail

    def _flush_pending() -> None:
        nonlocal pending
        if pending is None:
            return
        content = str(pending["content"]).strip()
        section_path = str(pending["section_path"])
        chunk_type = str(pending["chunk_type"])
        if overlap_tokens > 0 and chunk_type in ("paragraph", "list") and content:
            tail = last_tail.get((section_path, chunk_type), [])
            if tail:
                overlap_text = "\n".join(tail).strip()
                if overlap_text and overlap_text not in content:
                    candidate = f"{overlap_text}\n{content}".strip()
                    if estimate_tokens_precise(candidate) <= max_tokens:
                        content = candidate
        _emit(
            content,
            section_path=section_path,
            chunk_type=chunk_type,
            page_start=pending.get("page_start"),
            page_end=pending.get("page_end"),
        )
        if chunk_type in ("paragraph", "list"):
            last_tail[(section_path, chunk_type)] = _tail_of(str(pending["content"]))
        pending = None

    def _add_unit(
        unit: str,
        *,
        section_path: str,
        chunk_type: str,
        page_start: int | None,
        page_end: int | None,
    ) -> None:
        nonlocal pending
        unit_text = unit.strip()
        if not unit_text:
            return
        if pending is not None:
            same_scope = (
                pending["section_path"] == section_path
                and pending["chunk_type"] == chunk_type
            )
            combined = f"{pending['content']}\n{unit_text}".strip()
            if same_scope and estimate_tokens_precise(combined) <= target_tokens:
                pending["content"] = combined
                if page_start is not None:
                    cur_start = pending.get("page_start")
                    pending["page_start"] = page_start if cur_start is None else min(cur_start, page_start)
                if page_end is not None:
                    cur_end = pending.get("page_end")
                    pending["page_end"] = page_end if cur_end is None else max(cur_end, page_end)
                return
            _flush_pending()
        pending = {
            "content": unit_text,
            "section_path": section_path,
            "chunk_type": chunk_type,
            "page_start": page_start,
            "page_end": page_end,
        }

    for block, section_path in sectioned:
        btype = str(getattr(block, "type", "paragraph") or "paragraph")
        text = str(getattr(block, "text", "") or "").strip()
        page_start = getattr(block, "page_start", None)
        page_end = getattr(block, "page_end", None)
        if btype in ("table", "faq", "code"):
            # 结构化块独立成块(表格重复表头/FAQ 保持问答/代码保持围栏),不与段落混拼
            _flush_pending()
            units = (
                _table_units(text, max_tokens)
                if btype == "table"
                else _faq_units(text, max_tokens)
                if btype == "faq"
                else _code_units(text, max_tokens)
            )
            for unit in units:
                _emit(
                    unit,
                    section_path=section_path,
                    chunk_type=btype,
                    page_start=page_start,
                    page_end=page_end,
                )
        elif btype == "list":
            for unit in _list_units(text, target_tokens):
                _add_unit(
                    unit,
                    section_path=section_path,
                    chunk_type="list",
                    page_start=page_start,
                    page_end=page_end,
                )
        else:
            # paragraph / quote:按句切分后跨相邻 block 合并到 target_tokens(避免小段碎片化)
            chunk_type = "quote" if btype == "quote" else "paragraph"
            for unit in _pack_sentences(_split_sentences(text), target_tokens):
                _add_unit(
                    unit,
                    section_path=section_path,
                    chunk_type=chunk_type,
                    page_start=page_start,
                    page_end=page_end,
                )
    _flush_pending()
    # 重新编号(block 内多 unit 时也稳定连续)
    return [
        ChunkDraft(
            content=d.content,
            search_text=d.search_text,
            title=d.title,
            section_path=d.section_path,
            chunk_type=d.chunk_type,
            chunk_index=idx,
            token_count=d.token_count,
            content_hash=d.content_hash,
            page_start=d.page_start,
            page_end=d.page_end,
            meta=d.meta,
        )
        for idx, d in enumerate(drafts)
    ]


def split_text_v2(
    text: str,
    *,
    title: str = "",
    options: StructuredSplitOptions | None = None,
) -> list[ChunkDraft]:
    """便捷入口:纯文本 → DocumentIR → 结构切分(供评测 v2 切分与单元测试使用)。"""
    from rag_server.modules.knowledge.parser import text_to_blocks

    class _Doc:
        pass

    doc = _Doc()
    doc.title = title  # type: ignore[attr-defined]
    doc.blocks = text_to_blocks(text)  # type: ignore[attr-defined]
    return split_document(doc, options)
