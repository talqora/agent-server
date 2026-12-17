"""评测 v2 单测:检索指标、corpus/qrels/fixed-context schema、公开集导入器、runner 新模式."""

from __future__ import annotations

import json
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from agent_core.llm import ChatResult
from agent_fakes import FakeRepo, make_settings
from rag_server.errors import BadRequestError
from rag_server.modules.evals.dataset_loader import (
    DatasetValidationError,
    load_dataset_dir,
)
from rag_server.modules.evals.importers import (
    import_beir,
    import_multihop_rag,
    import_ragas_jsonl,
)
from rag_server.modules.evals.importers import (
    main as importers_main,
)
from rag_server.modules.evals.retrieval_metrics import (
    aggregate_retrieval_metrics,
    compute_retrieval_metrics,
)
from rag_server.modules.evals.runner import AgentEvalRunner
from rag_server.modules.evals.service import EvalService


def _write_jsonl(path: Any, rows: list[dict[str, Any]]) -> None:
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


# ── 检索指标纯函数 ──


def test_retrieval_metrics_known_ranking_and_contexts() -> None:
    retrieved = [
        {"doc_id": "d2", "content": "无关内容"},
        {"doc_id": "d1", "content": "报销截止每周五17点"},
        {"doc_id": "d3", "content": "另一段无关内容"},
    ]
    rm = compute_retrieval_metrics(
        retrieved_contexts=retrieved,
        relevant_doc_ids=["d1", "d4"],
        k_values=[1, 3, 5],
    )
    assert rm["applicable"] is True
    assert rm["gold_count"] == 2
    assert rm["recall"]["1"] == 0.0
    assert rm["recall"]["3"] == 0.5
    assert rm["precision"]["3"] == round(1 / 3, 4)
    assert rm["hit"]["1"] is False
    assert rm["hit"]["3"] is True
    assert rm["mrr"] == 0.5
    # DCG@3: d1 排第2 -> 1/log2(3); IDCG: d1 + d4 -> 1 + 1/log2(3)
    expected_ndcg3 = round((1 / 1.584962500721156) / (1 + 1 / 1.584962500721156), 4)
    assert rm["ndcg"]["3"] == pytest.approx(expected_ndcg3, abs=0.0002)
    assert rm["context_precision"] == round(1 / 3, 4)
    assert rm["context_recall"] == 0.5

    ref_rm = compute_retrieval_metrics(
        retrieved_contexts=[
            {"context_id": "doc-1#0", "content": "报销截止每周五17点"},
            {"context_id": "doc-2#0", "content": "无关"},
        ],
        reference_contexts=[
            {"context_id": "doc-1#0", "content": "报销截止每周五17点"},
            {"context_id": "doc-3#0", "content": "年假满五年15天"},
        ],
        k_values=[1, 5],
    )
    assert ref_rm["context_precision"] == 0.5
    assert ref_rm["context_recall"] == 0.5

    agg = aggregate_retrieval_metrics(
        [{"metrics": {"retrieval_metrics": rm}}, {"metrics": {"retrieval_metrics": ref_rm}}],
        k_values=[1, 3, 5],
        pass_k=3,
    )
    assert agg["count"] == 2
    assert agg["recall"]["3"] == 0.5  # 0.5 与 ref_rm(gold 派生 d1/d3 均 1, recall3=0.5) 平均

    none_rm = compute_retrieval_metrics(
        retrieved_contexts=retrieved, k_values=[1, 3]
    )
    assert none_rm["applicable"] is False
    assert none_rm["mrr"] is None


# ── dataset loader v2(corpus/qrels/fixed contexts) ──


def _make_retrieval_dataset(root: Any, slug: str = "beir-demo") -> Any:
    d = root / slug
    d.mkdir(parents=True)
    _write_jsonl(
        d / "corpus.jsonl",
        [
            {"id": "d1", "title": "报销制度", "text": "报销截止每周五17点", "metadata": {}},
            {"id": "d2", "title": "年假制度", "text": "满五年15天年假", "metadata": {}},
        ],
    )
    _write_jsonl(
        d / "cases.jsonl",
        [
            {
                "case_key": "q1",
                "name": "q1",
                "category": "retrieval",
                "difficulty": "medium",
                "question": "报销截止什么时候?",
                "expected_answer": "",
                "checks": [],
                "retrieval_keywords": [],
                "judge_enabled": False,
            }
        ],
    )
    (d / "qrels.tsv").write_text("query-id\tcorpus-id\tscore\nq1\td1\t2\n", encoding="utf-8")
    (d / "dataset.yaml").write_text(
        f"""schema_version: "2.0"
slug: {slug}
name: "Demo Retrieval"
version: "1.0"
status: capability
builtin: false
language: en
license: external-see-upstream
owner: test
created_at: "2026-12-16"
updated_at: "2026-12-16"
description: "retrieval demo"
task: retrieval
retrieval:
  k_values: [1, 3, 5, 10]
  pass_k: 10
corpus: corpus.jsonl
qrels: qrels.tsv
cases:
  files: [cases.jsonl]
  count: 1
""",
        encoding="utf-8",
    )
    return d


def test_loader_v2_corpus_qrels_and_fixed_contexts(tmp_path: Any) -> None:
    d = tmp_path / "beir-demo"
    _make_retrieval_dataset(tmp_path)
    payload = load_dataset_dir(d)
    assert payload["schema_version"] == "2.0"
    assert payload["task"] == "retrieval"
    assert payload["corpus"][0]["id"] == "d1"
    assert payload["fixture"]["knowledge"] == []
    assert payload["retrieval"] == {"k_values": [1, 3, 5, 10], "pass_k": 10}
    case = payload["cases"][0]
    assert case["relevant_doc_ids"] == ["d1"]
    assert case["relevant_doc_scores"] == {"d1": 2.0}
    assert case["split"] == "test"
    assert case["expected_answer"] == ""

    # fixed-context rag dataset(无 corpus,fixture 有 instructions 但无 knowledge)
    f = tmp_path / "fixed-demo"
    (f / "cases").mkdir(parents=True)
    (f / "fixtures").mkdir()
    (f / "fixtures" / "instructions.txt").write_text("依据资料回答", encoding="utf-8")
    _write_jsonl(
        f / "cases" / "cases.jsonl",
        [
            {
                "case_key": "F1",
                "name": "fixed",
                "category": "grounding",
                "question": "暗号是什么?",
                "expected_answer": "海豚湾",
                "checks": [{"type": "contains_any", "values": ["海豚湾"]}],
                "judge_enabled": True,
                "retrieved_contexts": [{"context_id": "ctx-1", "content": "暗号是海豚湾"}],
                "reference_contexts": [
                    {"context_id": "ref-1", "content": "暗号是海豚湾"}
                ],
                "metadata": {"language": "zh-CN"},
            }
        ],
    )
    (f / "dataset.yaml").write_text(
        """schema_version: "2.0"
slug: fixed-demo
name: "Fixed Demo"
version: "1.0"
status: capability
builtin: false
owner: test
created_at: "2026-12-16"
updated_at: "2026-12-16"
description: "fixed context demo"
fixture:
  description: "fixed"
  instructions: fixtures/instructions.txt
  knowledge: []
cases:
  files: [cases/cases.jsonl]
  count: 1
""",
        encoding="utf-8",
    )
    fixed = load_dataset_dir(f)
    fcase = fixed["cases"][0]
    assert fixed["task"] == "rag"
    assert fcase["retrieved_contexts"][0]["content"] == "暗号是海豚湾"
    assert fcase["metadata"] == {"language": "zh-CN"}
    assert fcase["split"] == "test"

    # qrels 引用不存在的 doc 必须失败
    bad = tmp_path / "bad-qrels"
    _make_retrieval_dataset(tmp_path, "bad-qrels")
    (bad / "qrels.tsv").write_text("query-id\tcorpus-id\tscore\nq1\td999\t1\n", encoding="utf-8")
    with pytest.raises(DatasetValidationError, match="未出现在 corpus"):
        load_dataset_dir(bad)


# ── 导入器 ──


def test_importers_beir_and_ragas_roundtrip(tmp_path: Any) -> None:
    src = tmp_path / "scifact"
    (src / "qrels").mkdir(parents=True)
    _write_jsonl(
        src / "corpus.jsonl",
        [
            {"_id": "d1", "title": "doc1", "text": "alpha beta"},
            {"_id": "d2", "title": "doc2", "text": "gamma delta"},
        ],
    )
    _write_jsonl(
        src / "queries.jsonl",
        [{"_id": "1", "text": "alpha?"}, {"_id": "2", "text": "gamma?"}],
    )
    (src / "qrels" / "test.tsv").write_text(
        "query-id\tcorpus-id\tscore\n1\td1\t1\n2\td2\t2\n", encoding="utf-8"
    )
    out = tmp_path / "beir-scifact"
    summary = import_beir(src, out, name="BEIR SciFact test", language="en")
    assert summary["cases"] == 2
    assert summary["corpus"] == 2
    payload = load_dataset_dir(out)
    assert payload["task"] == "retrieval"
    assert len(payload["corpus"]) == 2
    assert payload["cases"][0]["relevant_doc_ids"] in (["d1"], ["d2"])
    assert all(c["judge_enabled"] is False for c in payload["cases"])

    ragas_file = tmp_path / "amnesty_sample.jsonl"
    _write_jsonl(
        ragas_file,
        [
            {
                "user_input": "What is X?",
                "retrieved_contexts": ["X is Y.", "Other noise."],
                "reference": "X is Y.",
                "response": "old answer",
            }
        ],
    )
    ragas_out = tmp_path / "ragas-amnesty"
    rsummary = import_ragas_jsonl(ragas_file, ragas_out, name="RAGAS sample", language="en")
    assert rsummary["cases"] == 1
    rpayload = load_dataset_dir(ragas_out)
    rcase = rpayload["cases"][0]
    assert rcase["retrieved_contexts"][0]["content"] == "X is Y."
    assert rcase["expected_answer"] == "X is Y."
    assert rcase["judge_enabled"] is True
    assert rpayload["fixture"]["knowledge"] == []

    # CLI 基本可用
    cli_out = tmp_path / "beir-cli"
    code = importers_main(
        ["beir", "--input", str(src), "--output", str(cli_out), "--name", "CLI"]
    )
    assert code == 0
    assert load_dataset_dir(cli_out)["cases"][0]["case_key"] == "1"


def test_importer_multihop_corpus_and_fixed_context(tmp_path: Any) -> None:
    src = tmp_path / "mh-src"
    src.mkdir()
    (src / "corpus.json").write_text(
        json.dumps(
            [
                {
                    "title": "Doc A",
                    "author": "a",
                    "source": "The Verge",
                    "published_at": "2023-09-28T12:00:00+00:00",
                    "category": "tech",
                    "url": "https://example.com/a",
                    "body": "Alpha body.",
                },
                {
                    "title": "Doc B",
                    "author": "b",
                    "source": "TechCrunch",
                    "published_at": "2023-10-01T12:00:00+00:00",
                    "category": "tech",
                    "url": "https://example.com/b",
                    "body": "Beta body.",
                },
            ]
        ),
        encoding="utf-8",
    )
    (src / "MultiHopRAG.json").write_text(
        json.dumps(
            [
                {
                    "query": "Did both outlets report X?",
                    "answer": "Yes",
                    "question_type": "comparison_query",
                    "evidence_list": [
                        {
                            "title": "Doc A",
                            "source": "The Verge",
                            "url": "https://example.com/a",
                            "published_at": "2023-09-28T12:00:00+00:00",
                            "fact": "The Verge reported X.",
                        },
                        {
                            "title": "Doc B",
                            "source": "TechCrunch",
                            "url": "https://example.com/b",
                            "published_at": "2023-10-01T12:00:00+00:00",
                            "fact": "TechCrunch reported X.",
                        },
                    ],
                },
                {
                    "query": "Unanswerable?",
                    "answer": "Insufficient information.",
                    "question_type": "null_query",
                    "evidence_list": [],
                },
            ]
        ),
        encoding="utf-8",
    )
    fixed_out = tmp_path / "multihop-fixed"
    summary = import_multihop_rag(src, fixed_out, fixed_context=True, date="2026-12-16")
    assert summary["cases"] == 2
    payload = load_dataset_dir(fixed_out)
    assert payload["task"] == "rag"
    assert len(payload["corpus"]) == 2
    c0 = payload["cases"][0]
    assert c0["expected_answer"] == "Yes"
    assert len(c0["relevant_doc_ids"]) == 2
    assert len(c0["retrieved_contexts"]) == 2
    assert "Source: The Verge" in c0["retrieved_contexts"][0]["content"]
    assert "Published: 2023-09-28" in c0["retrieved_contexts"][0]["content"]
    null_case = payload["cases"][1]
    assert null_case["category"] == "unknown"
    assert null_case["retrieved_contexts"] == []

    corpus_out = tmp_path / "multihop-corpus"
    import_multihop_rag(src, corpus_out, fixed_context=False, date="2026-12-16")
    payload2 = load_dataset_dir(corpus_out)
    assert payload2["cases"][0].get("retrieved_contexts") is None
    assert "Source: The Verge" in payload2["corpus"][0]["text"]


# ── Runner v2 模式 ──


class _EvalRepoFake:
    def __init__(self, *, run: Any, dataset: Any, cases: list[Any], corpus: list[dict[str, Any]] | None = None) -> None:
        self.run = run
        self.dataset = dataset
        self.cases = cases
        self.corpus = corpus or []
        self.results: list[dict[str, Any]] = []
        self.finished: dict[str, Any] | None = None
        self.failed: str | None = None

    async def claim_run(self, run_id: int) -> Any:
        self.run.status = "running"
        return self.run

    async def get_dataset(self, dataset_id: int) -> Any:
        return self.dataset

    async def list_cases(self, dataset_id: int) -> list[Any]:
        return self.cases

    async def list_corpus(self, dataset_id: int) -> list[dict[str, Any]]:
        return self.corpus

    async def insert_result(self, **values: Any) -> Any:
        self.results.append(values)
        return SimpleNamespace(**values)

    async def increment_progress(self, run_id: int) -> None:
        return None

    async def finish_run(self, run_id: int, metrics: dict[str, Any]) -> None:
        self.finished = metrics
        self.run.status = "completed"

    async def mark_run_failed(self, run_id: int, error_msg: str) -> None:
        self.failed = error_msg
        self.run.status = "failed"


@dataclass
class _FakeLlm:
    answer: str = "暗号是海豚湾。"
    chat_model: str = "fake-answer"
    chat_calls: int = 0
    embed_calls: int = 0
    fail_query_embed: bool = False

    async def embed(self, input: str | list[str]) -> list[list[float]]:
        self.embed_calls += 1
        batch = [input] if isinstance(input, str) else list(input)
        if self.fail_query_embed and self.embed_calls > 1:
            raise RuntimeError("embed down")
        vectors = []
        for t in batch:
            if "暗号" in t or "会议室" in t:
                vectors.append([1.0, 0.0])
            else:
                vectors.append([0.0, 1.0])
        return vectors

    async def chat_with_usage(self, messages: Any, *, temperature: float | None = None) -> ChatResult:
        self.chat_calls += 1
        system = str(messages[0]["content"])
        if "评测裁判" in system:
            return ChatResult(
                content='{"reason":"ok","correctness":1,"faithfulness":1,"relevance":1,"instruction_following":1}',
                prompt_tokens=11,
                completion_tokens=4,
                latency_ms=7,
            )
        return ChatResult(content=self.answer, prompt_tokens=30, completion_tokens=10, latency_ms=12)


def _make_case(**overrides: Any) -> Any:
    base = {
        "id": 1,
        "dataset_id": 1,
        "case_key": "C1",
        "name": "case",
        "category": "retrieval",
        "difficulty": "easy",
        "question": "会议室暗号是什么?",
        "history": [],
        "expected_answer": "",
        "accepted_answers": [],
        "checks": [],
        "retrieval_keywords": [],
        "judge_enabled": False,
        "weight": 1.0,
        "order_index": 0,
        "split": "test",
        "relevant_doc_ids": [],
        "relevant_doc_scores": {},
        "reference_contexts": [],
        "retrieved_contexts": None,
        "metadata": {},
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _make_run(**overrides: Any) -> Any:
    base = {
        "id": 1,
        "dataset_id": 1,
        "dataset_name": "demo",
        "dataset_version": "1.0",
        "target_type": "sandbox",
        "target_agent_id": None,
        "target_agent_name": "内置基准沙盒",
        "status": "queued",
        "trials": 1,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


async def test_runner_retrieval_task_uses_ir_metrics_without_llm() -> None:
    dataset = SimpleNamespace(
        id=1,
        schema_version="2.0",
        task="retrieval",
        corpus_hash="h",
        fixture={
            "instructions": "",
            "knowledge": [],
            "corpus_hash": "h",
            "retrieval": {"k_values": [1, 3, 5, 10], "pass_k": 3},
            "seed_hash": "seed",
        },
    )
    corpus = [
        {"id": "d1", "title": "会议室规则", "text": "会议室暗号是海豚湾"},
        {"id": "d2", "title": "报销制度", "text": "报销截止每周五17点"},
    ]
    cases = [
        _make_case(
            case_key="q1",
            expected_answer="",
            judge_enabled=False,
            relevant_doc_ids=["d1"],
            relevant_doc_scores={"d1": 1.0},
        )
    ]
    run = _make_run()
    repo = _EvalRepoFake(run=run, dataset=dataset, cases=cases, corpus=corpus)
    llm = _FakeLlm()
    runner = AgentEvalRunner(
        repo=repo,
        agent_repo=FakeRepo(),
        llm=llm,
        settings=make_settings(rag_top_k=2),
    )
    await runner.run(1)
    assert run.status == "completed"
    assert llm.chat_calls == 0
    result = repo.results[0]
    assert result["passed"] is True
    assert result["score"] == 1.0
    assert result["metrics"]["retrieval_metrics"]["recall"]["3"] == 1.0
    assert result["metrics"]["retrieval_metrics"]["mrr"] == 1.0
    assert repo.finished is not None
    assert repo.finished["dataset_task"] == "retrieval"
    assert repo.finished["retrieval"]["count"] == 1
    assert repo.finished["retrieval"]["recall"]["3"] == 1.0
    assert repo.finished["retrieval"]["ndcg"]["10"] == 1.0


async def test_runner_fixed_contexts_skips_retrieval_and_uses_case_contexts() -> None:
    dataset = SimpleNamespace(
        id=1,
        schema_version="2.0",
        task="rag",
        fixture={"instructions": "只依据资料回答", "knowledge": []},
    )
    cases = [
        _make_case(
            case_key="F1",
            category="grounding",
            question="暗号是什么?",
            expected_answer="海豚湾",
            checks=[{"type": "contains_any", "values": ["海豚湾"]}],
            judge_enabled=True,
            retrieved_contexts=[
                {"context_id": "ctx-1", "title": "资料1", "content": "会议室暗号是海豚湾"}
            ],
            reference_contexts=[{"context_id": "ctx-1", "content": "会议室暗号是海豚湾"}],
        )
    ]
    run = _make_run()
    repo = _EvalRepoFake(run=run, dataset=dataset, cases=cases)
    llm = _FakeLlm(answer="暗号是海豚湾。")
    runner = AgentEvalRunner(
        repo=repo,
        agent_repo=FakeRepo(),
        llm=llm,
        settings=make_settings(rag_top_k=1),
    )
    await runner.run(1)
    assert run.status == "completed"
    # 固定上下文模式不需要为查询做 embed(fixture/corpus 为空,build_index 返回 0)
    assert llm.embed_calls == 0
    result = repo.results[0]
    assert result["passed"] is True
    assert result["metrics"]["fixed_context"] is True
    assert result["metrics"]["retrieval_mode"] == "fixed"
    assert result["retrieved_contexts"][0]["context_id"] == "ctx-1"
    assert result["retrieved_contexts"][0]["rank"] == 1
    assert result["metrics"]["retrieval_metrics"]["context_precision"] == 1.0
    assert result["metrics"]["judge_prompt_tokens"] == 11
    assert result["metrics"]["judge_tokens"] == 15
    assert repo.finished is not None
    assert repo.finished["judge_independent"] is False
    assert repo.finished["judge_tokens"] == 15


async def test_runner_retrieval_error_is_explicit_and_counted() -> None:
    dataset = SimpleNamespace(
        id=1,
        schema_version="1.0",
        task="rag",
        fixture={"instructions": "x", "knowledge": [{"title": "会议室", "content": "暗号是海豚湾"}]},
    )
    cases = [
        _make_case(
            case_key="E1",
            question="会议室暗号是什么?",
            expected_answer="海豚湾",
            checks=[{"type": "contains_any", "values": ["海豚湾"]}],
            judge_enabled=False,
            retrieval_keywords=[["海豚湾"]],
        )
    ]
    run = _make_run()
    repo = _EvalRepoFake(run=run, dataset=dataset, cases=cases)
    llm = _FakeLlm(fail_query_embed=True)
    runner = AgentEvalRunner(
        repo=repo,
        agent_repo=FakeRepo(),
        llm=llm,
        settings=make_settings(rag_top_k=2),
    )
    await runner.run(1)
    assert run.status == "completed"
    result = repo.results[0]
    assert result["passed"] is False
    assert result["error_msg"] and "检索失败" in result["error_msg"]
    assert result["metrics"]["error_type"] == "retrieval"
    assert result["metrics"]["retrieval_error"]
    assert llm.chat_calls == 0  # 检索失败后不假装生成/裁判
    assert repo.finished is not None
    assert repo.finished["error_count"] == 1
    assert repo.finished["retrieval_error_count"] == 1
    assert repo.finished["error_rate"] == 1.0


class _ServiceRepoFake:
    def __init__(self) -> None:
        self.datasets: dict[int, Any] = {}
        self.cases: dict[int, list[Any]] = {}
        self.corpus: dict[int, list[dict[str, Any]]] = {}
        self.runs: dict[int, Any] = {}
        self.next_id = 1

    async def get_dataset_by_slug(self, slug: str) -> Any:
        return next((d for d in self.datasets.values() if d.slug == slug), None)

    async def get_dataset(self, dataset_id: int) -> Any:
        return self.datasets.get(int(dataset_id))

    async def create_dataset(self, **kwargs: Any) -> Any:
        row = SimpleNamespace(id=self.next_id, metrics={}, **kwargs)
        self.datasets[row.id] = row
        self.next_id += 1
        return row

    async def update_dataset(self, dataset_id: int, **kwargs: Any) -> None:
        row = self.datasets[int(dataset_id)]
        for k, v in kwargs.items():
            setattr(row, k, v)

    async def list_datasets(self) -> list[Any]:
        return list(self.datasets.values())

    async def list_cases(self, dataset_id: int) -> list[Any]:
        return list(self.cases.get(int(dataset_id), []))

    async def replace_cases(self, dataset_id: int, cases: list[dict[str, Any]]) -> int:
        self.cases[int(dataset_id)] = [
            SimpleNamespace(id=i + 1, dataset_id=dataset_id, order_index=i, **c)
            for i, c in enumerate(cases)
        ]
        return len(cases)

    async def replace_corpus(self, dataset_id: int, docs: list[dict[str, Any]]) -> int:
        self.corpus[int(dataset_id)] = list(docs)
        return len(docs)

    async def list_corpus(self, dataset_id: int) -> list[dict[str, Any]]:
        return list(self.corpus.get(int(dataset_id), []))

    async def list_agents_for_eval(self) -> list[dict[str, Any]]:
        return []

    async def list_runs(self, limit: int = 20) -> list[Any]:
        return list(self.runs.values())

    async def create_run(self, **kwargs: Any) -> Any:
        row = SimpleNamespace(
            id=len(self.runs) + 1,
            status="queued",
            completed_cases=0,
            error_msg=None,
            metrics={},
            created_at=None,
            started_at=None,
            finished_at=None,
            **kwargs,
        )
        self.runs[row.id] = row
        return row

    async def get_run(self, run_id: int) -> Any:
        return self.runs.get(int(run_id))

    async def mark_run_failed(self, run_id: int, error_msg: str) -> None:
        self.runs[int(run_id)].status = "failed"


async def test_service_syncs_multiple_datasets_and_blocks_agent_for_retrieval(
    tmp_path: Any,
) -> None:
    beir_dir = tmp_path / "beir-scifact"
    src = tmp_path / "src-beir"
    (src / "qrels").mkdir(parents=True)
    _write_jsonl(src / "corpus.jsonl", [{"_id": "d1", "title": "", "text": "hello"}])
    _write_jsonl(src / "queries.jsonl", [{"_id": "1", "text": "hi?"}])
    (src / "qrels" / "test.tsv").write_text("query-id\tcorpus-id\tscore\n1\td1\t1\n", encoding="utf-8")
    import_beir(src, beir_dir, name="BEIR demo")

    # 复制内置集到临时 root,确认 sync 同时同步 builtin + external
    import shutil

    from rag_server.modules.evals.dataset_loader import datasets_root

    root = tmp_path / "datasets"
    root.mkdir()
    shutil.copytree(datasets_root() / "user-agent-quality-v1", root / "user-agent-quality-v1")
    shutil.copytree(beir_dir, root / "beir-scifact")
    repo = _ServiceRepoFake()
    service = EvalService(
        repo=repo,
        agent_repo=FakeRepo(),
        settings=make_settings(eval_datasets_dir=str(root)),
    )
    datasets = await service.list_datasets()
    by_slug = {d["slug"]: d for d in datasets}
    assert "user-agent-quality-v1" in by_slug
    assert "beir-scifact" in by_slug
    assert by_slug["beir-scifact"]["task"] == "retrieval"
    assert by_slug["beir-scifact"]["corpusCount"] == 1
    beir_row = next(d for d in repo.datasets.values() if d.slug == "beir-scifact")
    with pytest.raises(BadRequestError, match="检索任务仅支持内置沙盒"):
        await service.create_run(
            dataset_id=int(beir_row.id), target_type="agent", target_agent_id=1, trials=1
        )
