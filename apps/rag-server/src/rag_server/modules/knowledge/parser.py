# ruff: noqa: RUF001, RUF003
"""文档解析:pdf / docx / md / txt → 纯文本 + 结构化 DocumentIR。

解析是 CPU 活(尤其 PDF):调用方(AgentKnowledgeIngestion)用 asyncio.to_thread 包住,
不阻塞 worker 事件循环。

docx 的坑(实测踩到):简历类文档常把全部内容放在**文本框**(w:txbxContent)里,
python-docx 的 paragraphs/tables 完全读不到(10k 字文本 → 0 字 → 静默摄取出 0 分片)。
故 docx 走 XML 级提取:递归收集所有 w:p(含文本框内),并剔除 mc:Fallback
(与 mc:Choice 重复的兼容副本,不去重会把内容抄两遍);同时覆盖页眉/页脚。

DocumentIR(261219 优化方向 10):
- 纯文本入口保留不变(parse_to_text 向后兼容);
- parse_to_document 另外产出有序 block(heading/paragraph/list/table/code/quote/faq),
  供结构感知切分与标题/章节路径富化使用。
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from typing import Any

SUPPORTED_EXTENSIONS = frozenset({"pdf", "docx", "md", "markdown", "txt"})
SUPPORTED_HINT = "仅支持 pdf / docx / md / txt"

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_LIST_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)")
_QUOTE_RE = re.compile(r"^\s*>\s?")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")
_FAQ_Q_RE = re.compile(r"^\s*(?:Q|q|问|问题)\s*[:：]\s*(.*)$")
_FAQ_A_RE = re.compile(r"^\s*(?:A|a|答|回答)\s*[:：]\s*(.*)$")


@dataclass
class DocumentBlock:
    """DocumentIR 的有序内容块(标题层级、段落、列表、表格、代码、引用、FAQ)。"""

    block_id: int
    type: str
    text: str
    level: int = 0
    section_path: str = ""
    page_start: int | None = None
    page_end: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class DocumentIR:
    """解析中间产物:doc_meta + 有序 blocks(不直接落库,供切分/富化消费)。"""

    title: str
    blocks: list[DocumentBlock] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


def extname(filename: str) -> str:
    dot = filename.rfind(".")
    return filename[dot + 1 :].lower() if dot >= 0 else ""


def is_supported(filename: str) -> bool:
    return extname(filename) in SUPPORTED_EXTENSIONS


def parse_to_text(data: bytes, filename: str) -> str:
    """把上传文件的字节解析成纯文本。pdf/docx 走对应解析器,其余按 UTF-8 文本读。"""
    ext = extname(filename)
    if ext == "pdf":
        import pymupdf  # 延迟 import:进程启动不被重库拖慢

        doc = pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call]
        try:
            text = "\n".join(
                doc.load_page(i).get_text()  # type: ignore[no-untyped-call]
                for i in range(doc.page_count)
            )
        finally:
            doc.close()  # type: ignore[no-untyped-call]
    elif ext == "docx":
        text = _parse_docx(data)
    else:
        text = data.decode("utf-8", errors="replace")

    if not text.strip():
        # 空文本不静默通过:摄取会以明确错误失败(而不是 ready + 0 分片)
        raise ValueError("未能从文档中提取到文本(可能是纯图片/扫描件或空文档)")
    return text


def parse_to_document(
    data: bytes,
    filename: str,
    *,
    title: str = "",
) -> DocumentIR:
    """把上传文件解析为 DocumentIR(blocks + 标题层级/表格/代码/FAQ 结构)。"""
    ext = extname(filename)
    doc_title = (title or filename.rsplit("/", 1)[-1]).strip()
    if ext == "pdf":
        import pymupdf

        doc = pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call]
        blocks: list[DocumentBlock] = []
        page_count = int(doc.page_count)
        try:
            for page_idx in range(page_count):
                page_text = doc.load_page(page_idx).get_text()  # type: ignore[no-untyped-call]
                for block in text_to_blocks(page_text, page_start=page_idx + 1, page_end=page_idx + 1):
                    block.block_id = len(blocks)
                    blocks.append(block)
        finally:
            doc.close()  # type: ignore[no-untyped-call]
        if not any(b.text.strip() for b in blocks):
            raise ValueError("未能从文档中提取到文本(可能是纯图片/扫描件或空文档)")
        return DocumentIR(
            title=doc_title,
            blocks=blocks,
            meta={"parser_version": "document-ir-v2", "ext": ext, "pages": page_count},
        )
    text = parse_to_text(data, filename)
    blocks = text_to_blocks(text)
    return DocumentIR(
        title=doc_title,
        blocks=blocks,
        meta={"parser_version": "document-ir-v2", "ext": ext},
    )


def text_to_blocks(
    text: str,
    *,
    page_start: int | None = None,
    page_end: int | None = None,
) -> list[DocumentBlock]:
    """把 Markdown/纯文本切成结构 block(标题/代码块/表格/FAQ/列表/引用/段落)。"""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[DocumentBlock] = []
    i = 0
    total = len(lines)

    def _add(block_type: str, text_value: str, *, level: int = 0, meta: dict[str, Any] | None = None) -> None:
        cleaned = text_value.strip("\n")
        if not cleaned.strip():
            return
        blocks.append(
            DocumentBlock(
                block_id=len(blocks),
                type=block_type,
                text=cleaned.strip(),
                level=level,
                page_start=page_start,
                page_end=page_end,
                meta=meta or {},
            )
        )

    while i < total:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        # 围栏代码块:整体保留,不按空行/标记拆散
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fence = stripped[:3]
            j = i + 1
            while j < total and not lines[j].strip().startswith(fence):
                j += 1
            j = min(j, total - 1)
            _add("code", "\n".join(lines[i : j + 1]), meta={"fence": fence})
            i = j + 1
            continue
        heading = _HEADING_RE.match(stripped)
        if heading:
            level = len(heading.group(1))
            _add("heading", heading.group(2).strip(), level=level)
            i += 1
            continue
        # Markdown pipe 表格:连续含 | 的行(含分隔行)作为一个 table block
        if "|" in line and i + 1 < total and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            j = i
            while j < total and lines[j].strip() and "|" in lines[j]:
                j += 1
            table_lines = [ln for ln in lines[i:j] if ln.strip()]
            _add("table", "\n".join(table_lines), meta={"lines": len(table_lines)})
            i = j
            continue
        # 纯文本表格兜底:连续两行以上含多个 | 且下一行存在对齐特征
        if line.count("|") >= 2 and i + 1 < total and lines[i + 1].count("|") >= 2:
            j = i
            while j < total and lines[j].strip() and lines[j].count("|") >= 2:
                j += 1
            if j - i >= 2:
                _add("table", "\n".join(lines[i:j]), meta={"lines": j - i})
                i = j
                continue
        # FAQ:Q/A 成对(支持中文 问：/答：)
        q_match = _FAQ_Q_RE.match(line)
        if q_match:
            j = i + 1
            while j < total and not lines[j].strip():
                j += 1
            if j < total and _FAQ_A_RE.match(lines[j]):
                j += 1
                while j < total:
                    nxt = lines[j].strip()
                    if not nxt:
                        # 空行后若还是回答段落则继续,遇到新的 Q 或标题/表格停止
                        k = j + 1
                        while k < total and not lines[k].strip():
                            k += 1
                        if k < total and _FAQ_Q_RE.match(lines[k]):
                            break
                        if k < total and (not lines[k].strip().startswith(("Q", "q", "问", "#", "|", "```"))):
                            j = k
                            continue
                        break
                    if _FAQ_Q_RE.match(lines[j]) or _HEADING_RE.match(nxt):
                        break
                    j += 1
                _add("faq", "\n".join(lines[i:j]), meta={"question": q_match.group(1).strip()})
                i = j
                continue
        # 引用
        if _QUOTE_RE.match(line):
            j = i
            quote_lines: list[str] = []
            while j < total and (_QUOTE_RE.match(lines[j]) or (quote_lines and lines[j].strip())):
                if not lines[j].strip():
                    break
                quote_lines.append(lines[j].strip())
                j += 1
            _add("quote", "\n".join(quote_lines))
            i = j
            continue
        # 列表:连续列表项(允许缩进续行)
        if _LIST_RE.match(line):
            j = i
            list_lines: list[str] = []
            while j < total:
                cur = lines[j]
                if _LIST_RE.match(cur):
                    list_lines.append(cur.strip())
                    j += 1
                elif cur.strip() and list_lines and (cur.startswith((" ", "\t"))):
                    list_lines[-1] = list_lines[-1] + " " + cur.strip()
                    j += 1
                else:
                    break
            _add("list", "\n".join(list_lines))
            i = j
            continue
        # 段落:一直读到空行或下一个结构边界
        j = i
        para_lines: list[str] = []
        while j < total:
            cur = lines[j]
            s = cur.strip()
            if not s:
                break
            if para_lines and (
                _HEADING_RE.match(s)
                or s.startswith(("```", "~~~"))
                or _LIST_RE.match(cur)
                or _QUOTE_RE.match(cur)
                or _FAQ_Q_RE.match(cur)
                or ("|" in cur and j + 1 < total and _TABLE_SEP_RE.match(lines[j + 1].strip()))
            ):
                break
            para_lines.append(s)
            j += 1
        _add("paragraph", " ".join(para_lines) if len(para_lines) > 1 else para_lines[0])
        i = j
    return blocks


def _parse_docx(data: bytes) -> str:
    """提取 docx 全部可见文本(含文本框;覆盖页眉页脚)。"""
    lines: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = ["word/document.xml"]
        names += sorted(
            n for n in zf.namelist() if re.fullmatch(r"word/(header|footer)\d*\.xml", n)
        )
        for name in names:
            try:
                root = ET.fromstring(zf.read(name))
            except (KeyError, ET.ParseError):
                continue
            _drop_fallbacks(root)
            for para in root.iter(f"{_W}p"):
                line = "".join(t.text or "" for t in para.iter(f"{_W}t")).strip()
                if line:
                    lines.append(line)
    return "\n".join(lines)


def _drop_fallbacks(root: ET.Element) -> None:
    """删除 mc:Fallback 子树:它与 mc:Choice 内容重复(不去重会把文本抄两遍)。"""
    for parent in list(root.iter()):
        for child in list(parent):
            if child.tag == f"{_MC}Fallback":
                parent.remove(child)
