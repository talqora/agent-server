#!/usr/bin/env python3
"""抓取 Stack Overflow 后端主题 Top Q&A，构建评测数据集与知识库上传文档。

设计目标（对应评测规范 docs/评测/评测记录/prompt.md）：
- 数据来源：Stack Exchange API 2.3（公开数据，内容许可 CC BY-SA 4.0），可复现；
- 主题：后端工程（postgresql / redis / docker / kubernetes / nginx / rabbitmq /
  apache-kafka / microservices / rest / grpc / http / sql 共 12 个标签，每标签 10 篇）；
- 输出（符合 eval_datasets README schema 2.0 的语料部分）：
  * corpus.jsonl              每行一篇文档 {id,title,text,metadata}
  * documents/so-*.txt        可直接上传到 our-chat 知识库的原始文档（共 120 篇）
  * provenance/stackoverflow-fetch.json  抓取清单（question/answer id、许可证、得分、作者）
  * LICENSE-NOTICE.md         许可证与署名声明
- 可选 --upload-cos：把 dataset 目录镜像到 COS/S3 兼容桶（本地 LocalStack）的
  eval-datasets/<slug>/ 前缀下。

用法（在 apps/rag-server 目录）：
  uv run python tools/fetch_backend_expert_so.py \
      --out-dir eval_datasets/backend-expert-so-v1 --per-tag 10 --upload-cos

脚本只依赖 Python 标准库；--upload-cos 需要 boto3（rag-server 虚拟环境已安装）。
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

API_BASE = "https://api.stackexchange.com/2.3"
SITE = "stackoverflow"
SLUG = "backend-expert-so-v1"
LICENSE = "CC BY-SA 4.0"

# 每个标签选取的文档数（默认 10，共 12 标签 = 120 篇，满足 ≥100 篇要求）
TAGS: list[tuple[str, str]] = [
    ("postgresql", "PostgreSQL"),
    ("redis", "Redis"),
    ("docker", "Docker"),
    ("kubernetes", "Kubernetes"),
    ("nginx", "Nginx"),
    ("rabbitmq", "RabbitMQ"),
    ("apache-kafka", "Kafka"),
    ("microservices", "微服务"),
    ("rest", "REST API"),
    ("grpc", "gRPC"),
    ("http", "HTTP"),
    ("sql", "SQL"),
]


class _HtmlToText(HTMLParser):
    """把 Stack Overflow HTML 正文转为可读纯文本，保留代码块与段落边界。"""

    BLOCK_TAGS = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "blockquote",
                  "pre", "table", "tr", "hr"}
    SKIP_TAGS = {"script", "style"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0
        self._in_pre = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "pre":
            self._in_pre += 1
            self.parts.append("\n\n```\n")
            return
        if tag == "code" and self._in_pre == 0:
            self.parts.append("`")
            return
        if tag in self.BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag == "pre":
            self._in_pre = max(0, self._in_pre - 1)
            self.parts.append("\n```\n\n")
            return
        if tag == "code" and self._in_pre == 0:
            self.parts.append("`")
            return
        if tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_pre:
            self.parts.append(data)
        else:
            self.parts.append(re.sub(r"[ \t\r\f\v]+", " ", data))

    def text(self) -> str:
        raw = "".join(self.parts)
        raw = re.sub(r"[ \t]+\n", "\n", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


def html_to_text(raw_html: str) -> str:
    parser = _HtmlToText()
    parser.feed(raw_html or "")
    parser.close()
    text = html.unescape(parser.text())
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def _cache_path(path: str, params: dict[str, str]) -> Path:
    cache_dir = Path(os.environ.get("SO_CACHE_DIR", "/tmp/talqora-so-cache"))
    cache_dir.mkdir(parents=True, exist_ok=True)
    ordered = {k: v for k, v in sorted({**params, "site": SITE}.items())}
    key = path + "?" + urllib.parse.urlencode(ordered)
    return cache_dir / (_sha256_bytes(key.encode("utf-8")) + ".json")


def _api_get(path: str, params: dict[str, str], *, retries: int = 4) -> dict[str, Any]:
    """Stack Exchange API GET（处理 gzip / backoff / 配额错误，并落盘缓存避免重复消耗配额）。"""
    query = urllib.parse.urlencode({**params, "site": SITE})
    url = f"{API_BASE}/{path}?{query}"
    cache_file = _cache_path(path, params)
    if cache_file.exists():
        return json.loads(cache_file.read_text(encoding="utf-8"))
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip",
                                                       "User-Agent": "talqora-eval-dataset/1.0"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            data = json.loads(raw)
            if "error_id" in data:
                raise RuntimeError(f"StackExchange error: {data.get('error_message')}")
            cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            if data.get("backoff"):
                time.sleep(float(data["backoff"]))
            return data
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"StackExchange API 调用失败 {url}: {last_err}")


def _slugify_title(title: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", title.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:60].strip("-") or "question"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_doc_text(
    *,
    title: str,
    tags: list[str],
    url: str,
    question_author: str,
    question_text: str,
    answer_author: str,
    answer_score: int,
    answer_text: str,
) -> str:
    footer = (
        f"Title: {title}\n"
        f"Tags: {', '.join(tags)}\n"
        f"Source: {url}\n"
        f"License: {LICENSE}\n"
        f"Question author: {question_author}\n\n"
        f"Question:\n{question_text}\n\n"
        f"Accepted answer (score {answer_score}, author {answer_author}, license {LICENSE}):\n"
        f"{answer_text}\n"
    )
    return footer


def fetch_docs(per_tag: int) -> list[dict[str, Any]]:
    """按标签抓取 Top 问题与已采纳答案，过滤后每个标签取 per_tag 篇。"""
    seen_qids: set[int] = set()
    # 1) 先拉各标签候选问题
    tag_candidates: dict[str, list[dict[str, Any]]] = {}
    for tag, _label in TAGS:
        data = _api_get(
            "questions",
            {
                "tagged": tag,
                "sort": "votes",
                "order": "desc",
                "pagesize": "60",
                "filter": "withbody",
            },
        )
        items = data.get("items") or []
        tag_candidates[tag] = items
        print(f"[fetch] tag={tag} candidates={len(items)} quota_remaining={data.get('quota_remaining')}")

    # 2) 收集所有候选的 accepted_answer_id 并批量抓答案
    all_q: dict[int, dict[str, Any]] = {}
    answer_ids: list[int] = []
    for tag, items in tag_candidates.items():
        for q in items:
            qid = int(q["question_id"])
            if qid in all_q:
                continue
            if q.get("accepted_answer_id"):
                all_q[qid] = q
                answer_ids.append(int(q["accepted_answer_id"]))

    answer_by_id: dict[int, dict[str, Any]] = {}
    for start in range(0, len(answer_ids), 100):
        batch = answer_ids[start : start + 100]
        data = _api_get(
            "answers/" + ";".join(str(i) for i in batch),
            {"filter": "withbody", "pagesize": "100"},
        )
        for a in data.get("items") or []:
            answer_by_id[int(a["answer_id"])] = a
        print(
            f"[fetch] answers batch={len(batch)} got={len(data.get('items') or [])} "
            f"quota_remaining={data.get('quota_remaining')}"
        )

    # 3) 过滤并构建文档（每标签取前 per_tag 篇不重复问题）
    docs: list[dict[str, Any]] = []
    selected_per_tag: dict[str, int] = {tag: 0 for tag, _ in TAGS}
    for tag, _label in TAGS:
        for q in tag_candidates[tag]:
            if selected_per_tag[tag] >= per_tag:
                break
            qid = int(q["question_id"])
            if qid in seen_qids:
                continue
            accepted_id = q.get("accepted_answer_id")
            if not accepted_id:
                continue
            a = answer_by_id.get(int(accepted_id))
            if not a or not a.get("body"):
                continue
            # 许可证统一为 CC BY-SA 4.0（便于署名声明与合规）
            if q.get("content_license") != LICENSE or a.get("content_license") != LICENSE:
                continue
            q_text = html_to_text(str(q.get("body") or ""))
            a_text = html_to_text(str(a.get("body") or ""))
            # 长度过滤：保证有足够上下文，同时控制单文档切片规模
            if not (100 <= len(q_text) <= 4500):
                continue
            if not (100 <= len(a_text) <= 8000):
                continue
            title = html.unescape(str(q.get("title") or "")).strip()
            if not title:
                continue
            url = str(q.get("link") or f"https://stackoverflow.com/questions/{qid}")
            q_author = str((q.get("owner") or {}).get("display_name") or "unknown")
            a_author = str((a.get("owner") or {}).get("display_name") or "unknown")
            tags = [str(t) for t in (q.get("tags") or [])]
            doc_id = f"so-{qid}"
            filename = f"{doc_id}-{_slugify_title(title)}.txt"
            metadata = {
                "source": "stackoverflow",
                "question_id": qid,
                "answer_id": int(a["answer_id"]),
                "url": url,
                "tags": tags,
                "primary_tag": tag,
                "question_score": int(q.get("score") or 0),
                "answer_score": int(a.get("score") or 0),
                "question_author": q_author,
                "answer_author": a_author,
                "content_license": LICENSE,
                "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
                "fetched_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            text = _build_doc_text(
                title=title,
                tags=tags,
                url=url,
                question_author=q_author,
                question_text=q_text,
                answer_author=a_author,
                answer_score=int(a.get("score") or 0),
                answer_text=a_text,
            )
            docs.append(
                {
                    "id": doc_id,
                    "title": f"[{tag}] {title}",
                    "text": text,
                    "metadata": metadata,
                    "filename": filename,
                    "primary_tag": tag,
                }
            )
            seen_qids.add(qid)
            selected_per_tag[tag] += 1

    short = {k: v for k, v in selected_per_tag.items() if v < per_tag}
    if short:
        print(f"[warn] 部分标签文档数不足（目标 {per_tag}）: {short}; 实际总数={len(docs)}")
        if len(docs) < 100:
            raise RuntimeError(f"文档总数不足 100（当前 {len(docs)}），请调整过滤条件或标签")
    return docs


def write_dataset_files(out_dir: Path, docs: list[dict[str, Any]]) -> None:
    docs_dir = out_dir / "documents"
    prov_dir = out_dir / "provenance"
    docs_dir.mkdir(parents=True, exist_ok=True)
    prov_dir.mkdir(parents=True, exist_ok=True)

    # 清理旧 documents/*.txt（避免重跑残留）
    for old in docs_dir.glob("so-*.txt"):
        old.unlink()

    corpus_lines: list[str] = []
    manifest_rows: list[dict[str, Any]] = []
    for doc in docs:
        text = doc["text"].strip() + "\n"
        file_bytes = text.encode("utf-8")
        file_path = docs_dir / doc["filename"]
        file_path.write_bytes(file_bytes)
        row = {
            "id": doc["id"],
            "title": doc["title"],
            "text": text,
            "metadata": {**doc["metadata"], "filename": doc["filename"]},
        }
        corpus_lines.append(json.dumps(row, ensure_ascii=False))
        manifest_rows.append(
            {
                "id": doc["id"],
                "title": doc["title"],
                "filename": doc["filename"],
                "size_bytes": len(file_bytes),
                "sha256": _sha256_bytes(file_bytes),
                **doc["metadata"],
            }
        )
    (out_dir / "corpus.jsonl").write_text("\n".join(corpus_lines) + "\n", encoding="utf-8")

    fetched_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    summary = {
        "slug": SLUG,
        "fetched_at": fetched_at,
        "source": "Stack Exchange API 2.3 (stackoverflow.com)",
        "api_base": API_BASE,
        "license": LICENSE,
        "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
        "tags": [{"tag": tag, "label": label} for tag, label in TAGS],
        "doc_count": len(manifest_rows),
        "total_bytes": sum(r["size_bytes"] for r in manifest_rows),
        "documents": manifest_rows,
    }
    (prov_dir / "stackoverflow-fetch.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    notice = f"""# 数据来源与许可证声明（{SLUG}）

- 来源：Stack Overflow 公开问答，经 Stack Exchange API 2.3 抓取（`{API_BASE}`），抓取时间见 `provenance/stackoverflow-fetch.json`。
- 许可证：本数据集中的所有问答内容均来自内容许可证为 **{LICENSE}** 的帖子（CC BY-SA 4.0）。
  - 许可证全文：https://creativecommons.org/licenses/by-sa/4.0/
  - 署名：每篇文档（`documents/*.txt` 及 `corpus.jsonl` 的 metadata）保留原问题链接、提问者与回答者显示名、内容许可证。
- 再分发约束：CC BY-SA 4.0 要求署名（BY）且衍生作品以相同许可证共享（SA）；内部评测/研究使用时需保留本声明与来源信息，不得去除署名。
- 转换说明：HTML 正文经 `tools/fetch_backend_expert_so.py` 的 `_HtmlToText` 转为纯文本，保留代码块围栏与段落；未改动问答语义。筛选条件：有已采纳答案、问题与答案均为 CC BY-SA 4.0、问题正文 100–4500 字符、答案正文 100–8000 字符、按各标签票数排序每标签最多取 10 篇（12 标签，满足过滤条件者共 {len(docs)} 篇）。
- 免责声明：问答内容为 Stack Overflow 社区成员观点，可能存在过时信息；仅作为 RAG 知识库检索与群聊 Agent 端到端实验语料。
"""
    (out_dir / "LICENSE-NOTICE.md").write_text(notice, encoding="utf-8")

    print(f"[write] docs={len(manifest_rows)} total_bytes={summary['total_bytes']} out={out_dir}")


def upload_cos(out_dir: Path, *, endpoint: str, bucket: str, prefix: str,
               access_key: str, secret_key: str, region: str) -> None:
    """把 dataset 目录镜像上传到 S3/COS 兼容桶（本地 LocalStack）。"""
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:  # pragma: no cover
        raise SystemExit("--upload-cos 需要 boto3（请使用 rag-server 虚拟环境运行）") from exc

    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                      connect_timeout=10, read_timeout=60),
    )
    try:
        client.head_bucket(Bucket=bucket)
    except Exception:
        client.create_bucket(Bucket=bucket)

    base_prefix = prefix.strip("/")
    uploaded: list[dict[str, Any]] = []
    for path in sorted(out_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(out_dir).as_posix()
        key = f"{base_prefix}/{rel}" if base_prefix else rel
        data = path.read_bytes()
        content_type = "application/json; charset=utf-8" if path.suffix == ".jsonl" else (
            "application/json; charset=utf-8" if path.suffix == ".json" else
            "text/markdown; charset=utf-8" if path.suffix == ".md" else
            "text/plain; charset=utf-8"
        )
        client.put_object(Bucket=bucket, Key=key, Body=data, ContentType=content_type)
        uploaded.append(
            {
                "key": key,
                "size_bytes": len(data),
                "sha256": _sha256_bytes(data),
                "etag": "",
            }
        )
    # 写入 COS 侧清单（带上传时间与校验和）
    manifest = {
        "slug": SLUG,
        "uploaded_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bucket": bucket,
        "prefix": base_prefix,
        "endpoint": endpoint,
        "object_count": len(uploaded),
        "objects": uploaded,
    }
    manifest_key = f"{base_prefix}/_cos-manifest.json" if base_prefix else "_cos-manifest.json"
    client.put_object(
        Bucket=bucket,
        Key=manifest_key,
        Body=json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        ContentType="application/json; charset=utf-8",
    )
    print(f"[cos] uploaded={len(uploaded)} bucket={bucket} prefix={base_prefix} -> {manifest_key}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", required=True, help="数据集输出目录（如 eval_datasets/backend-expert-so-v1）")
    parser.add_argument("--per-tag", type=int, default=10)
    parser.add_argument("--upload-cos", action="store_true")
    parser.add_argument("--upload-only", action="store_true",
                        help="不重新抓取，仅把现有 out-dir 镜像上传到 COS")
    parser.add_argument("--endpoint", default=os.environ.get("DOCUMENT_S3_ENDPOINT", "http://localhost:4566"))
    parser.add_argument("--bucket", default=os.environ.get("DOCUMENT_S3_BUCKET", "agent-documents"))
    parser.add_argument("--prefix", default=f"eval-datasets/{SLUG}")
    parser.add_argument("--access-key", default=os.environ.get("DOCUMENT_S3_ACCESS_KEY", "minioadmin"))
    parser.add_argument("--secret-key", default=os.environ.get("DOCUMENT_S3_SECRET_KEY", "minioadmin"))
    parser.add_argument("--region", default=os.environ.get("DOCUMENT_S3_REGION", "us-east-1"))
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    if not args.upload_only:
        docs = fetch_docs(args.per_tag)
        docs.sort(key=lambda d: (d["metadata"]["primary_tag"], -d["metadata"]["question_score"]))
        write_dataset_files(out_dir, docs)

    if args.upload_cos or args.upload_only:
        upload_cos(
            out_dir,
            endpoint=args.endpoint,
            bucket=args.bucket,
            prefix=args.prefix,
            access_key=args.access_key,
            secret_key=args.secret_key,
            region=args.region,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
