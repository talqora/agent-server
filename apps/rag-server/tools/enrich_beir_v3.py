# ruff: noqa: RUF002
"""把 BEIR SciFact 数据集补齐为 schema 3.0（slices / gold_evidence / primary_metric）。

一次性/可重复运行的数据准备脚本：
- slices（由问题文本确定性规则派生）：
  entity_abbr（大写缩写/实体）、negation_polarity（否定/反义/增减极性）、multi_gold（多 gold 文档）
- gold_evidence：按生产同款 split_text(800,100) 切分每个 gold 文档，登记其全部 chunk 作为证据级金标
- dataset.yaml：schema_version=3.0、primary_metric=ndcg@10、retrieval_cutoff=10 等
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml
from rag_server.modules.knowledge.splitter import SplitOptions, split_text

DATASET_DIR = Path(__file__).resolve().parents[1] / "eval_datasets" / "beir-scifact"

_ENTITY_RE = re.compile(r"\b[A-Z][A-Z0-9/-]{2,}\b")
_POLARITY_RE = re.compile(
    r"\b(not|no|never|without|inhibit|inhibits|prevent|prevents|decrease|decreases|"
    r"reduce|reduces|impair|impairs|fail|fails|absent|loss|thinner|thicker|larger|"
    r"smaller|higher|lower|greater|less|increase|increases|activate|activates|"
    r"repress|represses)\b",
    re.I,
)


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


def _read_qrels(path: Path) -> dict[str, list[str]]:
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    qrels: dict[str, list[str]] = {}
    for line in lines[1:]:
        qid, doc_id, score = line.split("\t")
        if float(score) > 0:
            qrels.setdefault(qid, []).append(doc_id)
    return qrels


def main() -> None:
    manifest_path = DATASET_DIR / "dataset.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    corpus = {str(row["id"]): row for row in _read_jsonl(DATASET_DIR / "corpus.jsonl")}
    qrels = _read_qrels(DATASET_DIR / "qrels.tsv")
    cases = _read_jsonl(DATASET_DIR / "cases.jsonl")
    opts = SplitOptions(chunk_size=800, chunk_overlap=100)

    unknown_gold: list[str] = []
    for case in cases:
        question = str(case.get("question") or "")
        gold_doc_ids = qrels.get(str(case["case_key"]), [])
        slices: list[str] = []
        if _ENTITY_RE.search(question):
            slices.append("entity_abbr")
        if _POLARITY_RE.search(question):
            slices.append("negation_polarity")
        if len(gold_doc_ids) > 1:
            slices.append("multi_gold")
        case["slices"] = slices
        case["expected_behavior"] = "answer"
        evidence = []
        for doc_id in gold_doc_ids:
            doc = corpus.get(doc_id)
            if doc is None:
                unknown_gold.append(f"{case['case_key']}:{doc_id}")
                continue
            pieces = split_text(str(doc.get("text") or ""), opts)
            for idx, piece in enumerate(pieces):
                evidence.append(
                    {
                        "doc_id": doc_id,
                        "chunk_index": idx,
                        "context_id": f"{doc_id}#{idx}",
                        "quote": piece[:80],
                        "page": None,
                    }
                )
        case["ground_truth"] = {"gold_evidence": evidence}
    if unknown_gold:
        raise SystemExit(f"qrels 引用不存在 corpus 文档: {unknown_gold[:5]}")
    _write_jsonl(DATASET_DIR / "cases.jsonl", cases)

    manifest["schema_version"] = "3.0"
    manifest["version"] = "1.1"
    manifest["primary_metric"] = "ndcg@10"
    manifest["slices"] = ["entity_abbr", "negation_polarity", "multi_gold"]
    manifest["target_kinds"] = ["sandbox_baseline", "production_knowledge"]
    manifest["retrieval"] = {"k_values": [1, 3, 5, 10], "retrieval_cutoff": 10}
    manifest["quality"] = {"min_cases": 100, "min_slice_cases": 20}
    tags = list(manifest.get("tags") or [])
    if "v3" not in tags:
        tags.append("v3")
    manifest["tags"] = tags
    manifest_path.write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    counts: dict[str, int] = {}
    for case in cases:
        for tag in case["slices"]:
            counts[tag] = counts.get(tag, 0) + 1
    print(f"updated {len(cases)} cases; slice counts={counts}; evidence={sum(len(c['ground_truth']['gold_evidence']) for c in cases)}")


if __name__ == "__main__":
    main()
