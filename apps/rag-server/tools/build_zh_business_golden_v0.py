# ruff: noqa: RUF001, RUF002, RUF003
"""构建中文业务 Golden Set v0（探索性检索集，38 题，schema v3.0）。

来源：复用 `eval_datasets/backend-expert-zh-docs-v1` 的官方中文文档语料（155 篇）与其中
22 条 grounding 用例（含真实口语化提问 chat_message），并补充 8 条人工编写的检索题。
只做数据组装，不调用任何模型 API；文档/出处/许可证沿用源数据集 provenance。

用法：`uv run python apps/rag-server/tools/build_zh_business_golden_v0.py`
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "eval_datasets" / "backend-expert-zh-docs-v1"
DST = ROOT / "eval_datasets" / "zh-business-golden-v0"

_ABBR_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_.-]{1,}\b")
_NEG_RE = re.compile(r"(不|默认|风险|区别|没有|非|禁止|不能|是否|会不会|吗)")


def _slices_for(question: str, gold_docs: list[str], corpus_by_id: dict[str, dict[str, Any]]) -> list[str]:
    slices: list[str] = ["fact_lookup"]
    if _ABBR_RE.search(question):
        slices.append("entity_abbr")
    if _NEG_RE.search(question):
        slices.append("negation_polarity")
    if len(gold_docs) >= 2:
        slices.append("multi_gold")
    max_len = max((len((corpus_by_id.get(d, {}).get("text") or "")) for d in gold_docs), default=0)
    if max_len >= 8000:
        slices.append("long_doc/table")
    if any("faq" in d or "troubleshooting" in d or "best-practice" in d for d in gold_docs):
        slices.append("chunk_boundary/faq")
    return slices


def _make_case(
    case_key: str,
    question: str,
    gold_docs: list[str],
    *,
    name: str,
    source_dataset: str,
    slices: list[str],
    source_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    gold_scores = {doc: 1.0 for doc in gold_docs}
    return {
        "case_key": case_key,
        "name": name,
        "category": "retrieval",
        "difficulty": "medium",
        "split": "dev",
        "question": question,
        "history": [],
        "expected_answer": "",
        "accepted_answers": [],
        "checks": [],
        "retrieval_keywords": [],
        "judge_enabled": False,
        "weight": 1.0,
        "relevant_doc_ids": list(gold_docs),
        "relevant_doc_scores": gold_scores,
        "slices": slices,
        "expected_behavior": "answer",
        "metadata": {
            "source": "zh-business-golden-v0",
            "source_dataset": source_dataset,
            "slices": slices,
            "gold_docs": [{"doc_id": d, "grade": 1.0} for d in gold_docs],
            **(source_meta or {}),
        },
        "ground_truth": {
            "gold_docs": [{"doc_id": d, "grade": 1.0} for d in gold_docs],
        },
    }


def main() -> int:
    corpus = [json.loads(line) for line in (SRC / "corpus.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    corpus_by_id = {str(doc["id"]): doc for doc in corpus}
    src_cases = [json.loads(line) for line in (SRC / "cases.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    cases: list[dict[str, Any]] = []
    # 1) 22 条 grounding 原题（重标 slice,转 retrieval 任务）
    grounding = [c for c in src_cases if c.get("category") == "grounding" and c.get("relevant_doc_ids")]
    for idx, c in enumerate(grounding, start=1):
        gold = [str(d) for d in c["relevant_doc_ids"]]
        q = str(c["question"])
        slices = _slices_for(q, gold, corpus_by_id)
        slices.append("chunk_boundary/faq")
        cases.append(
            _make_case(
                f"ZH-G{idx:02d}",
                q,
                gold,
                name=str(c.get("name") or q[:40]),
                source_dataset="backend-expert-zh-docs-v1:grounding",
                slices=sorted(set(slices)),
                source_meta={"source_question_key": c.get("case_key"), "category": c.get("metadata", {}).get("category")},
            )
        )
    # 2) 前 8 条真实口语化提问（metadata.chat_message）作为口语/短查询切片
    for idx, c in enumerate(grounding[:8], start=1):
        msg = str((c.get("metadata") or {}).get("chat_message") or "").strip()
        if not msg:
            continue
        gold = [str(d) for d in c["relevant_doc_ids"]]
        slices = sorted(set([*_slices_for(msg, gold, corpus_by_id), "short_query_typo"]))
        cases.append(
            _make_case(
                f"ZH-T{idx:02d}",
                msg,
                gold,
                name=f"口语版：{c.get('name')}",
                source_dataset="backend-expert-zh-docs-v1:chat_message",
                slices=slices,
                source_meta={"source_question_key": c.get("case_key"), "derived_from": "metadata.chat_message"},
            )
        )
    # 3) 8 条补充人工题（多文档/否定/长文/FAQ 等）
    extra = [
        (
            "ZH-E01",
            "Kubernetes Secret 有哪些类型？未配置 type 时默认类型是什么？",
            ["k8s-secret"],
            "Secret 类型与默认类型",
        ),
        (
            "ZH-E02",
            "Kubernetes 里 ConfigMap 和 Secret 的使用场景有什么区别？",
            ["k8s-configmap", "k8s-secret"],
            "ConfigMap vs Secret",
        ),
        (
            "ZH-E03",
            "Kubernetes NetworkPolicy 默认情况下允许还是拒绝 Pod 的出入站流量？",
            ["k8s-network-policies"],
            "NetworkPolicy 默认隔离",
        ),
        (
            "ZH-E04",
            "Kubernetes 的存活探针和就绪探针有什么区别？哪个失败会重启容器？",
            ["k8s-probes"],
            "探针区别与重启",
        ),
        (
            "ZH-E05",
            "TiDB 默认的事务隔离级别是什么？支持哪些隔离级别？",
            ["tidb-isolation-levels"],
            "TiDB 隔离级别",
        ),
        (
            "ZH-E06",
            "Kubernetes 污点（Taint）和容忍度（Toleration）的作用是什么？容忍度支持哪几种匹配效果？",
            ["k8s-taint-toleration"],
            "污点与容忍度",
        ),
        (
            "ZH-E07",
            "RocketMQ 的 Producer 和 Consumer 如何通过 NameServer 找到 Broker？",
            ["rocketmq-concept"],
            "RocketMQ 寻址",
        ),
        (
            "ZH-E08",
            "Dubbo 序列化支持哪些协议？triple 协议默认用什么序列化？",
            ["dubbo-serialization", "dubbo-protocol-triple"],
            "Dubbo 序列化",
        ),
    ]
    for key, question, gold, name in extra:
        slices = sorted(set([*_slices_for(question, gold, corpus_by_id), "chunk_boundary/faq"]))
        cases.append(
            _make_case(
                key,
                question,
                gold,
                name=name,
                source_dataset="internal-synthetic-from-official-docs",
                slices=slices,
            )
        )

    DST.mkdir(parents=True, exist_ok=True)
    (DST / "corpus.jsonl").write_text(
        "\n".join(json.dumps(doc, ensure_ascii=False) for doc in corpus) + "\n", encoding="utf-8"
    )
    (DST / "cases.jsonl").write_text(
        "\n".join(json.dumps(case, ensure_ascii=False) for case in cases) + "\n", encoding="utf-8"
    )
    # 许可证/出处声明沿用源数据集,并注明本 batch 的抽样/改写方式
    for name in ("LICENSE-NOTICE.md", "CHANGELOG.md"):
        if (SRC / name).exists():
            shutil.copy2(SRC / name, DST / name)
    (DST / "PROVENANCE.md").write_text(
        "# zh-business-golden-v0 来源与边界\n\n"
        "- 语料：复制自 `eval_datasets/backend-expert-zh-docs-v1/corpus.jsonl`（155 篇官方中文文档，许可证/固定 commit 见 `LICENSE-NOTICE.md`）。\n"
        "- 用例：22 条源 grounding 题 + 8 条源 `metadata.chat_message` 口语化提问 + 8 条基于官方文档内容手写的检索题（共 38 条）。\n"
        "- 标注：v0 只标注 doc 级 gold（无人工证据 span；EvidenceRecall 不适用）；切片分布不足 20 题的仅作趋势。\n"
        "- 状态：探索性 capability 集；后续扩到 100–300 题并补人工证据金标/多轮/越权/注入切片。\n",
        encoding="utf-8",
    )
    (DST / "dataset.yaml").write_text(
        "\n".join(
            [
                "schema_version: '3.0'",
                "slug: zh-business-golden-v0",
                "name: 中文业务 Golden Set v0（后端官方文档 38 题）",
                "version: '0.1'",
                "status: capability",
                "builtin: false",
                "language: zh-CN",
                "license: Apache-2.0 AND CC-BY-4.0 AND CC-BY-SA-3.0",
                "owner: evaluation",
                "created_at: '2026-12-19'",
                "updated_at: '2026-12-19'",
                "description: 探索性中文检索 golden set v0：沿用 backend-expert-zh-docs-v1 的中文官方文档语料与 22 条 grounding 题，另加 8 条口语化提问与 8 条人工检索题，共 38 题；doc 级 gold，无人工证据 span。",
                "tags: [internal, chinese, retrieval, golden-v0]",
                "provenance:",
                "  origin: derived-from backend-expert-zh-docs-v1 + internal-synthetic",
                "  source_dataset: apps/rag-server/eval_datasets/backend-expert-zh-docs-v1",
                "  build_script: apps/rag-server/tools/build_zh_business_golden_v0.py",
                "  license_notes: 语料许可证沿用源数据集 Apache-2.0 / CC-BY-4.0 / CC-BY-SA-3.0",
                "task: retrieval",
                "retrieval:",
                "  k_values: [1, 3, 5, 10]",
                "  retrieval_cutoff: 10",
                "corpus: corpus.jsonl",
                "cases:",
                "  files: [cases.jsonl]",
                f"  count: {len(cases)}",
                "primary_metric: ndcg@10",
                "slices:",
                "  - fact_lookup",
                "  - entity_abbr",
                "  - negation_polarity",
                "  - multi_gold",
                "  - long_doc/table",
                "  - chunk_boundary/faq",
                "  - short_query_typo",
                "target_kinds: [sandbox_baseline, production_knowledge]",
                "quality:",
                "  min_cases: 20",
                "  min_slice_cases: 5",
                "",
            ]
        ),
        encoding="utf-8",
    )
    print(f"built {DST}: cases={len(cases)} corpus={len(corpus)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
