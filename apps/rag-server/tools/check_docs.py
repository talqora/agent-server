#!/usr/bin/env python3
"""校验 apps/rag-server/docs 的文档元数据、目录归类与相对链接。

用法：
    python apps/rag-server/tools/check_docs.py

规则来源：apps/rag-server/docs/文档规范.md。
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
import urllib.parse
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
DOCS_ROOT = REPO_ROOT / "apps/rag-server/docs"

LEGACY_DIRS = {"评测"}
ALLOWED_DOC_TYPES = {
    "index",
    "standard",
    "architecture",
    "adr",
    "design",
    "reference",
    "guide",
    "research",
    "postmortem",
}
ALLOWED_STATUS = {"draft", "proposed", "accepted", "superseded", "deprecated", "archived"}
ARCHIVE_STATUS = {"superseded", "deprecated", "archived"}
# 顶层目录名 -> 允许的 doc_type
DIR_DOC_TYPES = {
    "architecture": {"architecture"},
    "adr": {"adr"},
    "design": {"design"},
    "reference": {"reference"},
    "guides": {"guide"},
    "research": {"research"},
    "postmortems": {"postmortem"},
    "archive": {"architecture", "adr", "design", "reference", "guide", "research", "postmortem"},
}
ALLOWED_TOP = set(DIR_DOC_TYPES) | LEGACY_DIRS
LEGACY_TOPLEVEL_DIRS = {
    "架构",
    "检索",
    "存储与检索",
    "记忆",
    "契约与规范",
    "技术选型",
    "推理",
    "工具使用",
    "执行引擎",
    "模型服务",
    "鉴权与安全",
    "debug",
}
REQUIRED_FIELDS = ("title", "doc_type", "status", "owner", "created", "updated", "tags")

SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
FM_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)
INLINE_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
REF_LINK_RE = re.compile(r"^\s*\[[^\]]+\]:\s*(\S+)\s*$")


def parse_front_matter(text: str) -> tuple[dict | None, str]:
    m = FM_RE.match(text)
    if not m:
        return None, text
    data: dict = {}
    for raw in m.group(1).splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("- "):
            # 兼容块状列表；归属上一个 key，这里只做存在性收集
            key = data.get("__last_key__")
            if key:
                data.setdefault(key, [])
                if isinstance(data[key], list):
                    data[key].append(_scalar(line[2:].strip()))
            continue
        if ":" not in raw:
            return None, text
        k, v = raw.split(":", 1)
        k, v = k.strip(), v.strip()
        data["__last_key__"] = k
        if v.startswith("[") and v.endswith("]"):
            inner = v[1:-1].strip()
            if not inner:
                data[k] = []
            else:
                data[k] = [_scalar(x.strip()) for x in inner.split(",")]
        elif v in ("", "|", ">"):
            data[k] = []
        else:
            data[k] = _scalar(v)
    data.pop("__last_key__", None)
    return data, text[m.end():]


def _scalar(v: str) -> str:
    if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            return v.strip('"')
    if len(v) >= 2 and v[0] == "'" and v[-1] == "'":
        return v[1:-1]
    return v


def iter_link_targets(content: str):
    """提取正文中的相对链接目标（跳过 fenced code block 与 inline code）。"""
    in_fence = False
    fence_char = ""
    for lineno, line in enumerate(content.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            ch = stripped[0]
            if not in_fence:
                in_fence, fence_char = True, ch
            elif ch == fence_char:
                in_fence = False
            continue
        if in_fence:
            continue
        clean = re.sub(r"`[^`\n]*`", "", line)
        for m in INLINE_LINK_RE.finditer(clean):
            yield lineno, m.group(1).strip()
        m = REF_LINK_RE.match(clean)
        if m:
            yield lineno, m.group(1).strip()


def resolved_doc_path(value: str) -> Path | None:
    if not isinstance(value, str) or value.startswith("#") or SCHEME_RE.match(value):
        return None
    path, _, _ = value.partition("#")
    path = path.split("?", 1)[0].strip()
    if not path:
        return None
    path = urllib.parse.unquote(path)
    if path.startswith("<") and path.endswith(">"):
        path = path[1:-1]
    return path


def main() -> int:
    errors: list[str] = []
    checked = 0
    link_count = 0

    if not DOCS_ROOT.is_dir():
        print(f"docs 目录不存在: {DOCS_ROOT}")
        return 2

    # 顶层目录检查
    for child in sorted(DOCS_ROOT.iterdir()):
        if child.is_dir() and child.name not in ALLOWED_TOP:
            errors.append(
                f"{child.relative_to(REPO_ROOT)}: 非法顶层目录（允许：{', '.join(sorted(ALLOWED_TOP))}）"
            )
        if child.is_dir() and child.name in LEGACY_TOPLEVEL_DIRS:
            errors.append(f"{child.relative_to(REPO_ROOT)}: 旧顶层目录应已迁移")
        if child.is_file() and child.suffix == ".md" and child.name not in {"文档索引.md", "文档规范.md"}:
            errors.append(f"{child.relative_to(REPO_ROOT)}: docs 根目录只允许 文档索引.md 与 文档规范.md")

    for md in sorted(DOCS_ROOT.rglob("*.md")):
        rel = md.relative_to(DOCS_ROOT)
        if rel.parts[0] in LEGACY_DIRS:
            continue
        checked += 1
        fail_prefix = str(md.relative_to(REPO_ROOT))
        text = md.read_text(encoding="utf-8")
        if not re.search(r"[\u4e00-\u9fff]", md.name):
            errors.append(f"{fail_prefix}: 文档文件名必须包含中文（当前为 {md.name!r}）")
        fm, body = parse_front_matter(text)
        if fm is None:
            errors.append(f"{fail_prefix}: 缺少合法 front matter")
            content = text
        else:
            content = body
            missing = [k for k in REQUIRED_FIELDS if k not in fm or fm[k] in ("", [])]
            if missing:
                errors.append(f"{fail_prefix}: front matter 缺少必填字段 {missing}")
            doc_type = fm.get("doc_type")
            status = fm.get("status")
            if doc_type not in ALLOWED_DOC_TYPES:
                errors.append(f"{fail_prefix}: doc_type 非法: {doc_type!r}")
            if status not in ALLOWED_STATUS:
                errors.append(f"{fail_prefix}: status 非法: {status!r}")
            for k in ("created", "updated"):
                v = fm.get(k)
                if isinstance(v, str):
                    try:
                        dt.date.fromisoformat(v)
                    except ValueError:
                        errors.append(f"{fail_prefix}: {k} 不是 YYYY-MM-DD: {v!r}")
            if isinstance(fm.get("tags"), list) and len(fm["tags"]) == 0:
                errors.append(f"{fail_prefix}: tags 不能为空")

            # title 与正文 H1 一致性
            h1 = ""
            for line in body.splitlines():
                if line.startswith("# "):
                    h1 = line[2:].strip()
                    break
            title = fm.get("title")
            if not h1:
                errors.append(f"{fail_prefix}: 正文缺少一级标题 H1")
            elif isinstance(title, str) and title.strip() != h1:
                errors.append(f"{fail_prefix}: front matter title 与 H1 不一致: {title!r} != {h1!r}")

            # 目录与 doc_type 一致性
            if len(rel.parts) == 1:
                if md.name == "文档索引.md":
                    if doc_type != "index":
                        errors.append(f"{fail_prefix}: 文档索引的 doc_type 应为 index")
                elif md.name == "文档规范.md":
                    if doc_type != "standard":
                        errors.append(f"{fail_prefix}: 文档规范的 doc_type 应为 standard")
            else:
                top = rel.parts[0]
                if rel.as_posix() == "archive/归档说明与迁移映射.md":
                    if doc_type != "index":
                        errors.append(f"{fail_prefix}: 归档说明的 doc_type 应为 index")
                elif doc_type == "index" and md.name.endswith("索引.md"):
                    pass
                elif top in DIR_DOC_TYPES and doc_type not in DIR_DOC_TYPES[top]:
                    errors.append(f"{fail_prefix}: {top}/ 下 doc_type={doc_type!r} 不符合目录类型")
            # archive 状态约束
            if rel.parts[0] == "archive" and rel.as_posix() != "archive/归档说明与迁移映射.md":
                if status not in ARCHIVE_STATUS:
                    errors.append(f"{fail_prefix}: archive/ 下 status 必须为 {sorted(ARCHIVE_STATUS)}")
            elif status in {"superseded", "archived", "deprecated"}:
                errors.append(f"{fail_prefix}: status={status} 的文档必须位于 archive/")

            # 路径类字段校验
            for field in ("superseded_by",):
                val = fm.get(field)
                if val:
                    p = DOCS_ROOT / resolved_doc_path(str(val))
                    if not p.exists():
                        errors.append(f"{fail_prefix}: {field} 指向不存在的文档: {val}")
            sup = fm.get("supersedes")
            if isinstance(sup, str):
                sup = [sup]
            for val in sup or []:
                p = DOCS_ROOT / resolved_doc_path(str(val))
                if not p.exists():
                    errors.append(f"{fail_prefix}: supersedes 指向不存在的文档: {val}")
            code = fm.get("code")
            if isinstance(code, str):
                code = [code]
            for val in code or []:
                p = REPO_ROOT / str(val)
                if not p.exists():
                    errors.append(f"{fail_prefix}: code 指向不存在的路径: {val}")
            # source 仅作来源记录（原路径可能在评测目录整理后不存在），不做存在性校验

        # 相对链接检查
        for lineno, raw_target in iter_link_targets(content):
            target = resolved_doc_path(raw_target)
            if not target or raw_target.startswith("/") or SCHEME_RE.match(raw_target):
                continue
            link_count += 1
            dest = (md.parent / target).resolve()
            if not dest.exists():
                errors.append(f"{fail_prefix}:{lineno}: 链接目标不存在: {raw_target}")

    if errors:
        print(f"docs 校验失败：{len(errors)} 个问题（扫描 {checked} 篇）")
        for e in errors:
            print(f"  - {e}")
        return 1
    print(f"docs 校验通过：{checked} 篇文档、{link_count} 个相对链接")
    return 0


if __name__ == "__main__":
    sys.exit(main())
