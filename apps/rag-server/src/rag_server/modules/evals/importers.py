"""外部公开 RAG 评测集 -> canonical schema 2.0 数据集目录转换器(CLI).

首批支持:
1. beir: BEIR 风格目录(corpus.jsonl + queries.jsonl + qrels TSV) -> task=retrieval 数据集;
2. ragas-jsonl: RAGAS SingleTurnSample JSONL(user_input/retrieved_contexts/reference)
   -> task=rag + per-case fixed contexts 数据集.

用法示例:
  uv run python -m rag_server.modules.evals.importers beir \\
      --input /tmp/scifact --slug beir-scifact --name "BEIR SciFact" --language en
  uv run python -m rag_server.modules.evals.importers ragas-jsonl \\
      --input /tmp/amnesty_qa.jsonl --slug ragas-amnesty --name "RAGAS Amnesty QA"
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

_ALLOWED_KEY_RE = re.compile(r"[^A-Za-z0-9_.:-]+")
_VALID_CATEGORIES = {"retrieval", "grounding", "unknown", "instruction", "multi_turn", "safety"}


def _today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _slug_for_dir(output_dir: Path, slug: str | None) -> str:
    value = slug or output_dir.name
    if value != output_dir.name:
        raise ValueError(f"slug={value!r} 必须与输出目录名 {output_dir.name!r} 一致")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,63}", value):
        raise ValueError(f"slug={value!r} 不符合 ^[a-z0-9][a-z0-9-]{{2,63}}$")
    return value


def _safe_case_key(original: str, *, prefix: str = "Q") -> str:
    raw = str(original).strip() or prefix
    cleaned = _ALLOWED_KEY_RE.sub("_", raw)
    if not cleaned or not re.match(r"[A-Za-z0-9]", cleaned):
        cleaned = f"{prefix}_{cleaned}"
    if len(cleaned) > 64:
        digest = hashlib.sha1(cleaned.encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned[:55]}_{digest}"
    return cleaned


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _write_manifest(output_dir: Path, payload: dict[str, Any]) -> None:
    (output_dir / "dataset.yaml").write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _read_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        text = line.strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{lineno} JSON 解析失败: {exc}") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"{path}:{lineno} 必须是 JSON 对象")
        rows.append(obj)
    if not rows:
        raise ValueError(f"{path} 不能为空")
    return rows


def _parse_qrels(path: Path) -> dict[str, dict[str, float]]:
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines:
        raise ValueError(f"{path} 不能为空")
    qrels: dict[str, dict[str, float]] = {}
    start = 0
    header = [part.strip() for part in lines[0].split("\t")]
    if header == ["query-id", "corpus-id", "score"]:
        start = 1
    elif len(header) != 3:
        raise ValueError(f"{path} 需要 3 列(query-id/corpus-id/score)或表头")
    for lineno, line in enumerate(lines[start:], start + 1):
        parts = [part.strip() for part in line.split("\t")]
        if len(parts) != 3:
            raise ValueError(f"{path}:{lineno} 需要 3 列, 实际 {len(parts)} 列")
        qid, doc_id, raw_score = parts
        try:
            score = float(raw_score)
        except ValueError as exc:
            raise ValueError(f"{path}:{lineno} score 非法: {raw_score!r}") from exc
        if score < 0:
            raise ValueError(f"{path}:{lineno} score 不能为负")
        if score > 0:
            existing = qrels.setdefault(qid, {})
            existing[doc_id] = max(existing.get(doc_id, 0.0), score)
    return qrels


def _find_default_qrels(input_dir: Path) -> Path:
    candidates = [
        input_dir / "qrels" / "test.tsv",
        input_dir / "qrels" / "dev.tsv",
        input_dir / "qrels.tsv",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise ValueError(f"未找到 qrels 文件(查找过 {', '.join(str(c.relative_to(input_dir)) for c in candidates)})")


def import_beir(
    input_dir: str | Path,
    output_dir: str | Path,
    *,
    slug: str | None = None,
    name: str | None = None,
    version: str = "1.0",
    language: str = "en",
    license_name: str = "external-see-upstream",
    status: str = "capability",
    qrels_path: str | Path | None = None,
    split: str = "test",
    max_queries: int | None = None,
    date: str | None = None,
) -> dict[str, Any]:
    """把 BEIR 目录转换为 canonical v2 retrieval 数据集."""
    src = Path(input_dir)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    slug_value = _slug_for_dir(out, slug)
    qrels_file = Path(qrels_path) if qrels_path else _find_default_qrels(src)

    # corpus
    corpus_rows: list[dict[str, Any]] = []
    corpus_ids: set[str] = set()
    for lineno, row in enumerate(_read_jsonl_rows(src / "corpus.jsonl"), 1):
        doc_id = str(row.get("_id") if row.get("_id") is not None else row.get("id") or "").strip()
        text = str(row.get("text") or "").strip()
        title = str(row.get("title") or "")
        if not doc_id or not text:
            raise ValueError(f"corpus.jsonl 第 {lineno} 行缺少 id/text")
        if doc_id in corpus_ids:
            raise ValueError(f"corpus.jsonl 第 {lineno} 行 id 重复: {doc_id!r}")
        corpus_ids.add(doc_id)
        corpus_rows.append(
            {"id": doc_id, "title": title, "text": text, "metadata": {"source": "beir"}}
        )

    # queries
    query_rows: list[dict[str, Any]] = []
    query_ids: set[str] = set()
    for lineno, row in enumerate(_read_jsonl_rows(src / "queries.jsonl"), 1):
        qid = str(row.get("_id") if row.get("_id") is not None else row.get("id") or "").strip()
        text = str(row.get("text") or "").strip()
        if not qid or not text:
            raise ValueError(f"queries.jsonl 第 {lineno} 行缺少 id/text")
        if qid in query_ids:
            raise ValueError(f"queries.jsonl 第 {lineno} 行 id 重复: {qid!r}")
        query_ids.add(qid)
        query_rows.append({"_id": qid, "text": text})

    qrels = _parse_qrels(qrels_file)
    known_queries = {q for q in qrels if q in query_ids}
    if not known_queries:
        raise ValueError("qrels 中没有任何 query 出现在 queries.jsonl")
    unknown_docs = sorted({doc for scores in qrels.values() for doc in scores if doc not in corpus_ids})
    if unknown_docs:
        raise ValueError(f"qrels 引用了不存在于 corpus 的 doc_id: {unknown_docs[:5]}")

    query_rows.sort(key=lambda item: item["_id"])
    if max_queries is not None:
        kept_ids = {item["_id"] for item in query_rows if item["_id"] in known_queries}
        kept_ids = set(sorted(kept_ids)[: max(1, max_queries)])
        query_rows = [item for item in query_rows if item["_id"] in kept_ids]

    cases: list[dict[str, Any]] = []
    qrel_lines: list[str] = ["query-id\tcorpus-id\tscore"]
    used_keys: set[str] = set()
    key_by_qid: dict[str, str] = {}
    for row in query_rows:
        qid = row["_id"]
        if qid not in qrels or not qrels[qid]:
            continue
        case_key = _safe_case_key(qid)
        suffix = 2
        while case_key in used_keys:
            case_key = f"{_safe_case_key(qid)[:56]}_{suffix}"
            suffix += 1
        used_keys.add(case_key)
        key_by_qid[qid] = case_key
        question = row["text"]
        cases.append(
            {
                "case_key": case_key,
                "name": question[:160],
                "category": "retrieval",
                "difficulty": "medium",
                "split": split,
                "question": question,
                "history": [],
                "expected_answer": "",
                "accepted_answers": [],
                "checks": [],
                "retrieval_keywords": [],
                "judge_enabled": False,
                "weight": 1.0,
                "metadata": {"source": "beir", "source_query_id": qid},
            }
        )
        for doc_id, score in sorted(qrels[qid].items()):
            score_text = str(int(score)) if float(score).is_integer() else str(score)
            qrel_lines.append(f"{case_key}\t{doc_id}\t{score_text}")

    if not cases:
        raise ValueError("没有包含 qrels 的可评测 query")

    _write_jsonl(out / "corpus.jsonl", corpus_rows)
    _write_jsonl(out / "cases.jsonl", cases)
    (out / "qrels.tsv").write_text("\n".join(qrel_lines) + "\n", encoding="utf-8")

    day = date or _today()
    manifest = {
        "schema_version": "2.0",
        "slug": slug_value,
        "name": name or f"BEIR {slug_value}",
        "version": version,
        "status": status,
        "builtin": False,
        "language": language,
        "license": license_name,
        "owner": "imported",
        "created_at": day,
        "updated_at": day,
        "description": f"Imported from BEIR-format dataset ({src.name}); corpus + qrels + retrieval task.",
        "tags": ["external", "beir", "retrieval"],
        "design_docs": ["docs/评测/评测记录/261216/最终开发方案-数据模型与RAG评测适配.md"],
        "provenance": {
            "origin": "beir",
            "source": str(src),
            "qrels": str(qrels_file),
            "split": split,
        },
        "task": "retrieval",
        "retrieval": {"k_values": [1, 3, 5, 10], "pass_k": 10},
        "corpus": "corpus.jsonl",
        "qrels": "qrels.tsv",
        "cases": {"files": ["cases.jsonl"], "count": len(cases)},
    }
    _write_manifest(out, manifest)
    return {
        "slug": slug_value,
        "output": str(out),
        "cases": len(cases),
        "corpus": len(corpus_rows),
        "qrels_rows": len(qrel_lines) - 1,
    }


def _load_ragas_rows(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"{path} 不能为空")
    if text.startswith("["):
        data = json.loads(text)
        if not isinstance(data, list) or any(not isinstance(x, dict) for x in data):
            raise ValueError(f"{path} 顶层数组元素必须都是 JSON 对象")
        return data
    return _read_jsonl_rows(path)


def _load_json_array(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise ValueError(f"文件不存在: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} JSON 解析失败: {exc}") from exc
    if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
        raise ValueError(f"{path} 顶层必须是 JSON 对象数组")
    return data


def _to_context_items(
    raw: Any,
    *,
    id_prefix: str,
    ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for idx, item in enumerate(raw or []):
        ctx_id = str(ids[idx]) if ids and idx < len(ids) and ids[idx] else f"{id_prefix}-{idx + 1}"
        if isinstance(item, dict):
            content = str(item.get("content") or item.get("text") or "")
            title = str(item.get("title") or "")
            doc_id = str(item.get("doc_id") or item.get("id") or "").strip() or None
            score = item.get("score")
            out: dict[str, Any] = {
                "context_id": str(item.get("context_id") or ctx_id),
                "title": title,
                "content": content,
                "metadata": dict(item.get("metadata") or {}),
            }
            if doc_id:
                out["doc_id"] = doc_id
            if isinstance(score, (int, float)):
                out["score"] = float(score)
            items.append(out)
        else:
            items.append({"context_id": ctx_id, "content": str(item), "title": ""})
    return items


def import_ragas_jsonl(
    input_path: str | Path,
    output_dir: str | Path,
    *,
    slug: str | None = None,
    name: str | None = None,
    version: str = "1.0",
    language: str = "zh-CN",
    license_name: str = "external-see-upstream",
    status: str = "capability",
    max_cases: int | None = None,
    category: str = "grounding",
) -> dict[str, Any]:
    """把 RAGAS SingleTurnSample JSONL(user_input/retrieved_contexts/reference) 转为 fixed-context 数据集."""
    src = Path(input_path)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    slug_value = _slug_for_dir(out, slug)
    if category not in _VALID_CATEGORIES:
        raise ValueError(f"不支持的 category={category!r}")
    rows = _load_ragas_rows(src)
    if max_cases is not None:
        rows = rows[: max(1, max_cases)]

    cases: list[dict[str, Any]] = []
    for idx, row in enumerate(rows, 1):
        question = str(row.get("user_input") or row.get("question") or "").strip()
        if not question:
            raise ValueError(f"{src} 第 {idx} 条缺少 user_input/question")
        if "retrieved_contexts" not in row:
            raise ValueError(f"{src} 第 {idx} 条缺少 retrieved_contexts")
        reference = row.get("reference")
        if reference is None:
            reference = row.get("expected_answer", "")
        if isinstance(reference, list):
            expected_answer = str(reference[0]) if reference else ""
            accepted_answers = [str(x) for x in reference[1:]]
        else:
            expected_answer = str(reference or "")
            accepted_answers = []
        contexts = _to_context_items(
            row.get("retrieved_contexts") or [],
            id_prefix=f"c{idx}",
        )
        reference_contexts = _to_context_items(
            row.get("reference_contexts") or [],
            id_prefix=f"r{idx}",
        )
        raw_key = str(row.get("id") or f"RAGAS-{idx:04d}")
        case_key = _safe_case_key(raw_key, prefix="RAGAS")
        if len(case_key) < 2 or case_key.startswith("-"):
            case_key = f"RAGAS-{idx:04d}"
        metadata: dict[str, Any] = {
            "source": "ragas",
            "source_id": raw_key,
        }
        if row.get("response") is not None:
            metadata["source_response_present"] = True
        if row.get("rubric") is not None:
            metadata["rubric"] = row.get("rubric")
        cases.append(
            {
                "case_key": case_key,
                "name": question[:160],
                "category": category,
                "difficulty": "medium",
                "split": str(row.get("split") or "test"),
                "question": question,
                "history": [],
                "expected_answer": expected_answer,
                "accepted_answers": accepted_answers,
                "checks": [],
                "retrieval_keywords": [],
                "judge_enabled": True,
                "weight": 1.0,
                "retrieved_contexts": contexts,
                "reference_contexts": reference_contexts,
                "metadata": metadata,
            }
        )
    if not cases:
        raise ValueError("没有可用的 RAGAS 样本")

    fixtures_dir = out / "fixtures"
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    (fixtures_dir / "instructions.txt").write_text(
        "只依据提供的参考资料回答; 先给结论再给依据; 资料没有的信息直接说明无法确认, 不要编造。\n",
        encoding="utf-8",
    )
    _write_jsonl(out / "cases.jsonl", cases)
    day = _today()
    manifest = {
        "schema_version": "2.0",
        "slug": slug_value,
        "name": name or f"RAGAS {slug_value}",
        "version": version,
        "status": status,
        "builtin": False,
        "language": language,
        "license": license_name,
        "owner": "imported",
        "created_at": day,
        "updated_at": day,
        "description": "Imported RAGAS SingleTurnSample JSONL; per-case retrieved_contexts fixed-context task.",
        "tags": ["external", "ragas", "fixed-context"],
        "design_docs": ["docs/评测/评测记录/261216/最终开发方案-数据模型与RAG评测适配.md"],
        "provenance": {"origin": "ragas-jsonl", "source": str(src)},
        "task": "rag",
        "retrieval": {"k_values": [1, 3, 5, 10], "pass_k": 10},
        "fixture": {
            "description": "RAGAS fixed-context fixture (no global knowledge)",
            "instructions": "fixtures/instructions.txt",
            "knowledge": [],
        },
        "cases": {"files": ["cases.jsonl"], "count": len(cases)},
    }
    _write_manifest(out, manifest)
    return {"slug": slug_value, "output": str(out), "cases": len(cases)}


def import_multihop_rag(
    input_dir: str | Path,
    output_dir: str | Path,
    *,
    slug: str | None = None,
    name: str | None = None,
    version: str = "1.0",
    language: str = "en",
    license_name: str = "ODC-By-1.0",
    status: str = "capability",
    per_type: int | None = None,
    max_cases: int | None = None,
    fixed_context: bool = False,
    date: str | None = None,
) -> dict[str, Any]:
    """把 MultiHop-RAG 目录(MultiHopRAG.json + corpus.json)转为 canonical v2 RAG 数据集.

    - doc_id 由 url 的 sha1 生成稳定 ID; case 携带 answer + evidence facts + relevant_doc_ids;
    - 默认 task=rag + corpus(沙盒检索端到端); --fixed-context 则把 evidence facts 注入
      retrieved_contexts(只评生成/忠实性,跳过检索).
    """
    src = Path(input_dir)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    slug_value = _slug_for_dir(out, slug)
    queries = _load_json_array(src / "MultiHopRAG.json")
    corpus_raw = _load_json_array(src / "corpus.json")

    corpus_rows: list[dict[str, Any]] = []
    url_to_doc_id: dict[str, str] = {}
    url_to_doc: dict[str, dict[str, Any]] = {}
    for idx, doc in enumerate(corpus_raw):
        url = str(doc.get("url") or "").strip()
        body = str(doc.get("body") or "").strip()
        if not url or not body:
            raise ValueError(f"corpus.json 第 {idx + 1} 条缺少 url/body")
        doc_id = "mh-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
        if doc_id in url_to_doc_id.values():
            continue
        title = str(doc.get("title") or "")
        publisher = str(doc.get("source") or "")
        published_at = str(doc.get("published_at") or "")
        header = "\n".join(
            part
            for part in (
                f"Source: {publisher}" if publisher else "",
                f"Published: {published_at}" if published_at else "",
                f"Title: {title}" if title else "",
            )
            if part
        )
        url_to_doc_id[url] = doc_id
        url_to_doc[url] = {
            "id": doc_id,
            "title": title,
            "publisher": publisher,
            "published_at": published_at,
            "url": url,
        }
        corpus_rows.append(
            {
                "id": doc_id,
                "title": title,
                "text": f"{header}\n\n{body}" if header else body,
                "metadata": {
                    "source": "multihop-rag",
                    "url": url,
                    "author": doc.get("author"),
                    "publisher": doc.get("source"),
                    "published_at": doc.get("published_at"),
                    "category": doc.get("category"),
                },
            }
        )

    selected: list[tuple[int, dict[str, Any]]] = []
    per_type_counts: dict[str, int] = {}
    for idx, row in enumerate(queries):
        qtype = str(row.get("question_type") or "unknown")
        if per_type is not None and per_type_counts.get(qtype, 0) >= per_type:
            continue
        question = str(row.get("query") or "").strip()
        answer = str(row.get("answer") or "").strip()
        if not question or not answer:
            raise ValueError(f"MultiHopRAG.json 第 {idx + 1} 条缺少 query/answer")
        if max_cases is not None and len(selected) >= max_cases:
            break
        per_type_counts[qtype] = per_type_counts.get(qtype, 0) + 1
        selected.append((idx, row))
    if not selected:
        raise ValueError("没有可用的 MultiHop-RAG 样本")

    cases: list[dict[str, Any]] = []
    for idx, row in selected:
        question = str(row["query"]).strip()
        answer = str(row["answer"]).strip()
        qtype = str(row.get("question_type") or "unknown")
        evidence_list = [e for e in (row.get("evidence_list") or []) if isinstance(e, dict)]
        fact_contexts: list[dict[str, Any]] = []
        relevant_ids: list[str] = []
        seen_urls: set[str] = set()
        for ev in evidence_list:
            url = str(ev.get("url") or "").strip()
            doc_id = url_to_doc_id.get(url, "")
            if not doc_id:
                continue
            if url not in seen_urls:
                seen_urls.add(url)
                relevant_ids.append(doc_id)
            fact = str(ev.get("fact") or "").strip()
            if fact:
                doc_meta = url_to_doc.get(url) or {}
                title = str(ev.get("title") or doc_meta.get("title") or "")
                publisher = str(ev.get("source") or doc_meta.get("publisher") or "")
                published_at = str(ev.get("published_at") or doc_meta.get("published_at") or "")
                header = "\n".join(
                    part
                    for part in (
                        f"Source: {publisher}" if publisher else "",
                        f"Published: {published_at}" if published_at else "",
                        f"Title: {title}" if title else "",
                    )
                    if part
                )
                fact_contexts.append(
                    {
                        "context_id": f"{doc_id}#fact-{len(fact_contexts)}",
                        "doc_id": doc_id,
                        "title": title,
                        "content": f"{header}\nFact: {fact}" if header else fact,
                        "metadata": {
                            "url": url,
                            "publisher": publisher,
                            "published_at": published_at,
                        },
                    }
                )
        is_null = qtype == "null_query"
        case: dict[str, Any] = {
            "case_key": f"MH-{idx + 1:04d}",
            "name": question[:160],
            "category": "unknown" if is_null else "grounding",
            "difficulty": "medium" if is_null else "hard",
            "split": "test",
            "question": question,
            "history": [],
            "expected_answer": answer,
            "accepted_answers": [],
            "checks": [],
            "retrieval_keywords": [],
            "judge_enabled": True,
            "weight": 1.0,
            "relevant_doc_ids": relevant_ids,
            "relevant_doc_scores": {doc_id: 1.0 for doc_id in relevant_ids},
            "reference_contexts": fact_contexts,
            "metadata": {
                "source": "multihop-rag",
                "question_type": qtype,
                "source_index": idx,
                "evidence_count": len(evidence_list),
            },
        }
        if fixed_context:
            case["retrieved_contexts"] = list(fact_contexts)
        cases.append(case)

    fixtures_dir = out / "fixtures"
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    (fixtures_dir / "instructions.txt").write_text(
        "Answer the question using only the provided reference materials; give a concise answer. "
        "If the materials do not contain enough information, say that there is insufficient information. "
        "Do not fabricate facts or citations.\n",
        encoding="utf-8",
    )
    _write_jsonl(out / "corpus.jsonl", corpus_rows)
    _write_jsonl(out / "cases.jsonl", cases)
    day = date or _today()
    manifest = {
        "schema_version": "2.0",
        "slug": slug_value,
        "name": name or f"MultiHop-RAG {slug_value}",
        "version": version,
        "status": status,
        "builtin": False,
        "language": language,
        "license": license_name,
        "owner": "imported",
        "created_at": day,
        "updated_at": day,
        "description": (
            "Imported MultiHop-RAG "
            + ("fixed-context answer evaluation" if fixed_context else "end-to-end RAG evaluation")
            + f" ({len(cases)} cases, {len(corpus_rows)} corpus docs, license ODC-By-1.0)."
        ),
        "tags": ["external", "multihop-rag", "fixed-context" if fixed_context else "rag"],
        "design_docs": ["docs/评测/评测记录/261216/最终开发方案-数据模型与RAG评测适配.md"],
        "provenance": {
            "origin": "multihop-rag",
            "source": str(src),
            "license": "ODC-By-1.0",
            "license_url": "https://opendatacommons.org/licenses/by/1-0/",
            "fixed_context": fixed_context,
        },
        "task": "rag",
        "retrieval": {"k_values": [1, 3, 5, 10], "pass_k": 10},
        "corpus": "corpus.jsonl",
        "fixture": {
            "description": "MultiHop-RAG reference instructions (corpus retrieval / fixed-context)",
            "instructions": "fixtures/instructions.txt",
            "knowledge": [],
        },
        "cases": {"files": ["cases.jsonl"], "count": len(cases)},
    }
    _write_manifest(out, manifest)
    return {
        "slug": slug_value,
        "output": str(out),
        "cases": len(cases),
        "corpus": len(corpus_rows),
        "per_type": per_type_counts,
        "fixed_context": fixed_context,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把外部公开 RAG 数据集转换为 canonical schema 2.0 目录")
    sub = parser.add_subparsers(dest="command", required=True)

    p_beir = sub.add_parser("beir", help="导入 BEIR 格式目录(corpus.jsonl/queries.jsonl/qrels)")
    p_beir.add_argument("--input", required=True)
    p_beir.add_argument("--output", required=True)
    p_beir.add_argument("--slug", default=None)
    p_beir.add_argument("--name", default=None)
    p_beir.add_argument("--version", default="1.0")
    p_beir.add_argument("--language", default="en")
    p_beir.add_argument("--license", dest="license_name", default="external-see-upstream")
    p_beir.add_argument("--status", default="capability")
    p_beir.add_argument("--qrels", default=None)
    p_beir.add_argument("--split", default="test")
    p_beir.add_argument("--max-queries", type=int, default=None)
    p_beir.add_argument("--date", default=None)

    p_ragas = sub.add_parser("ragas-jsonl", help="导入 RAGAS SingleTurnSample JSONL(fixed-context)")
    p_ragas.add_argument("--input", required=True)
    p_ragas.add_argument("--output", required=True)
    p_ragas.add_argument("--slug", default=None)
    p_ragas.add_argument("--name", default=None)
    p_ragas.add_argument("--version", default="1.0")
    p_ragas.add_argument("--language", default="zh-CN")
    p_ragas.add_argument("--license", dest="license_name", default="external-see-upstream")
    p_ragas.add_argument("--status", default="capability")
    p_ragas.add_argument("--category", default="grounding")
    p_ragas.add_argument("--max-cases", type=int, default=None)

    p_multihop = sub.add_parser("multihop", help="导入 MultiHop-RAG(MultiHopRAG.json + corpus.json)")
    p_multihop.add_argument("--input", required=True, help="包含 MultiHopRAG.json 与 corpus.json 的目录")
    p_multihop.add_argument("--output", required=True)
    p_multihop.add_argument("--slug", default=None)
    p_multihop.add_argument("--name", default=None)
    p_multihop.add_argument("--version", default="1.0")
    p_multihop.add_argument("--language", default="en")
    p_multihop.add_argument("--license", dest="license_name", default="ODC-By-1.0")
    p_multihop.add_argument("--status", default="capability")
    p_multihop.add_argument("--per-type", type=int, default=None, help="每种 question_type 最多取 N 条(分层子集)")
    p_multihop.add_argument("--max-cases", type=int, default=None)
    p_multihop.add_argument("--fixed-context", action="store_true", help="用 evidence facts 作为固定上下文(跳过检索)")
    p_multihop.add_argument("--date", default=None)

    args = parser.parse_args(argv)
    try:
        if args.command == "beir":
            summary = import_beir(
                args.input,
                args.output,
                slug=args.slug,
                name=args.name,
                version=args.version,
                language=args.language,
                license_name=args.license_name,
                status=args.status,
                qrels_path=args.qrels,
                split=args.split,
                max_queries=args.max_queries,
                date=args.date,
            )
        elif args.command == "ragas-jsonl":
            summary = import_ragas_jsonl(
                args.input,
                args.output,
                slug=args.slug,
                name=args.name,
                version=args.version,
                language=args.language,
                license_name=args.license_name,
                status=args.status,
                max_cases=args.max_cases,
                category=args.category,
            )
        else:
            summary = import_multihop_rag(
                args.input,
                args.output,
                slug=args.slug,
                name=args.name,
                version=args.version,
                language=args.language,
                license_name=args.license_name,
                status=args.status,
                per_type=args.per_type,
                max_cases=args.max_cases,
                fixed_context=args.fixed_context,
                date=args.date,
            )
    except (ValueError, OSError, yaml.YAMLError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
