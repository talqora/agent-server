"""文档解析与文件名归一化单测(从旧 documents 模块迁移到 agents)。"""

from __future__ import annotations

import io
import zipfile

import pytest
from rag_server.modules.agents.parser import extname, is_supported, parse_to_text
from rag_server.modules.agents.service import normalize_filename


def test_normalize_filename_ascii_noop() -> None:
    assert normalize_filename("report.pdf") == "report.pdf"


def test_normalize_filename_utf8_kept() -> None:
    assert normalize_filename("端到端测试文档.md") == "端到端测试文档.md"


def test_normalize_filename_latin1_mojibake_recovered() -> None:
    mojibake = "端到端测试文档.md".encode().decode("latin-1")
    assert normalize_filename(mojibake) == "端到端测试文档.md"


def test_parser_support_set() -> None:
    assert is_supported("a.PDF") and is_supported("b.docx") and is_supported("c.md")
    assert is_supported("d.markdown") and is_supported("e.txt")
    assert not is_supported("f.exe") and not is_supported("noext")
    assert extname("dir/文件.TXT") == "txt"


def test_parse_markdown_and_txt() -> None:
    data = "# 标题\n\n正文内容".encode()
    assert parse_to_text(data, "x.md") == "# 标题\n\n正文内容"
    assert parse_to_text(data, "x.txt") == "# 标题\n\n正文内容"


def test_empty_text_rejected() -> None:
    with pytest.raises(ValueError, match="未能从文档中提取到文本"):
        parse_to_text(b"   \n  ", "empty.txt")


def test_docx_textbox_extraction_and_fallback_dedup() -> None:
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
    document_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<w:document xmlns:w="{W}" xmlns:mc="{MC}">
  <w:body>
    <w:p><w:r><w:t>普通段落文本</w:t></w:r></w:p>
    <mc:AlternateContent>
      <mc:Choice>
        <w:txbxContent><w:p><w:r><w:t>文本框里的简历内容</w:t></w:r></w:p></w:txbxContent>
      </mc:Choice>
      <mc:Fallback>
        <w:txbxContent><w:p><w:r><w:t>文本框里的简历内容</w:t></w:r></w:p></w:txbxContent>
      </mc:Fallback>
    </mc:AlternateContent>
  </w:body>
</w:document>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", document_xml)
    text = parse_to_text(buf.getvalue(), "简历.docx")
    assert "普通段落文本" in text
    assert "文本框里的简历内容" in text
    assert text.count("文本框里的简历内容") == 1
