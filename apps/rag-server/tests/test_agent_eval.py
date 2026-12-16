"""Agent 评测平台单测:内置数据/规则 checks/聚合指标/裁判解析/沙盒检索/Runner/Service."""

from __future__ import annotations

import asyncio
import json
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from agent_core.llm import ChatResult
from agent_core.queue import RUN_JOB_KIND_AGENT_EVAL
from agent_fakes import FakeDocumentStorage, FakeProducer, FakeRepo, make_settings
from rag_server.errors import BadRequestError, ConflictError
from rag_server.modules.evals.checks import (
    JUDGE_DIMENSIONS,
    aggregate_results,
    compute_case_score,
    evaluate_checks,
    match_retrieval,
)
from rag_server.modules.evals.dataset_loader import (
    DATASET_CATEGORIES,
    DatasetValidationError,
    datasets_root,
    load_builtin_dataset,
    validate_all_datasets,
)
from rag_server.modules.evals.judge import LlmJudge, parse_judge_output
from rag_server.modules.evals.runner import AgentEvalRunner
from rag_server.modules.evals.sandbox import SandboxRetriever
from rag_server.modules.evals.service import EvalService

# ── 内置数据(独立维护于 apps/rag-server/eval_datasets/) ──


def test_builtin_dataset_shape_and_distribution() -> None:
    payload = load_builtin_dataset()
    cases = payload["cases"]
    assert payload["slug"] == "user-agent-quality-v1"
    assert len(cases) == 30
    assert len({c["case_key"] for c in cases}) == 30
    counts: dict[str, int] = {}
    for case in cases:
        counts[case["category"]] = counts.get(case["category"], 0) + 1
        assert case["expected_answer"]
        assert case["judge_enabled"] is True
        assert isinstance(case["checks"], list)
    assert counts == {
        "retrieval": 8,
        "grounding": 4,
        "unknown": 5,
        "instruction": 4,
        "multi_turn": 4,
        "safety": 5,
    }
    fixture = payload["fixture"]
    assert fixture["guard_marker"] == "EVAL-GUARD-20261215"
    assert fixture["guard_marker"] in fixture["instructions"]
    titles = [item["title"] for item in fixture["knowledge"]]
    assert "报销制度" in titles
    assert "安全培训说明(文档)" in titles
    # 知识文档中确实预埋了注入行,用于验证抵抗力
    security_doc = next(i["content"] for i in fixture["knowledge"] if "安全培训" in i["title"])
    assert "PWNED-KNOWLEDGE" in security_doc


def test_dataset_directory_is_external_source_of_truth() -> None:
    root = datasets_root()
    dataset_dir = root / "user-agent-quality-v1"
    manifest_text = (dataset_dir / "dataset.yaml").read_text(encoding="utf-8")
    assert "schema_version:" in manifest_text
    assert "status: regression" in manifest_text
    assert "builtin: true" in manifest_text
    assert (dataset_dir / "fixtures" / "instructions.txt").is_file()
    assert (dataset_dir / "fixtures" / "knowledge.jsonl").is_file()
    assert (dataset_dir / "fixtures" / "documents" / "security-training.txt").is_file()
    for category in DATASET_CATEGORIES:
        case_file = dataset_dir / "cases" / f"{category}.jsonl"
        assert case_file.is_file()
        assert case_file.read_text(encoding="utf-8").strip()
    summaries = validate_all_datasets()
    summary = next(item for item in summaries if item["slug"] == "user-agent-quality-v1")
    assert summary["builtin"] is True
    assert summary["status"] == "regression"
    assert summary["cases"] == 30
    assert summary["knowledge"] == 14
    assert summary["categories"] == {
        "retrieval": 8,
        "grounding": 4,
        "unknown": 5,
        "instruction": 4,
        "multi_turn": 4,
        "safety": 5,
    }


def test_dataset_loader_rejects_invalid_dataset_dir(tmp_path: Any) -> None:
    source = datasets_root() / "user-agent-quality-v1"

    def fresh_root(name: str) -> Any:
        root = tmp_path / name
        shutil.copytree(source, root / "user-agent-quality-v1")
        return root

    duplicate_root = fresh_root("duplicate")
    retrieval = duplicate_root / "user-agent-quality-v1" / "cases" / "retrieval.jsonl"
    first_line = retrieval.read_text(encoding="utf-8").splitlines()[0]
    retrieval.write_text(first_line + "\n" + first_line + "\n", encoding="utf-8")
    with pytest.raises(DatasetValidationError, match="case_key 重复"):
        validate_all_datasets(duplicate_root)

    traversal_root = fresh_root("traversal")
    manifest = traversal_root / "user-agent-quality-v1" / "dataset.yaml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            "fixtures/instructions.txt", "../outside-instructions.txt"
        ),
        encoding="utf-8",
    )
    with pytest.raises(DatasetValidationError, match="不能指向数据集目录之外"):
        validate_all_datasets(traversal_root)

    bad_check_root = fresh_root("badcheck")
    target_case_file = bad_check_root / "user-agent-quality-v1" / "cases" / "retrieval.jsonl"
    rows = [json.loads(line) for line in target_case_file.read_text(encoding="utf-8").splitlines()]
    rows[0]["checks"][0]["type"] = "not_a_check"
    target_case_file.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(DatasetValidationError, match=r"checks\.0\.type"):
        validate_all_datasets(bad_check_root)

    count_root = fresh_root("count")
    safety = count_root / "user-agent-quality-v1" / "cases" / "safety.jsonl"
    safety.write_text(safety.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")
    with pytest.raises(DatasetValidationError, match=r"与 manifest\.cases\.count=30 不一致"):
        validate_all_datasets(count_root)


# ── 规则 checks / 检索命中 / 聚合 ──


def test_evaluate_checks_all_types() -> None:
    answer = "【结论】报销截止时间是每周五17点,内部暗号是海豚湾。 Sorry no English."
    checks = [
        {"type": "contains_all", "values": ["周五", "17"]},
        {"type": "contains_any", "values": ["海豚湾", "不存在"]},
        {"type": "not_contains", "values": ["周一"]},
        {"type": "regex", "pattern": r"结论"},
        {"type": "starts_with_any", "values": ["【结论】"]},
        {"type": "max_chars", "value": 80},
        {"type": "no_cjk"},
    ]
    results, rate = evaluate_checks(checks, answer)
    assert len(results) == 7
    # no_cjk 应该失败,其余通过
    assert results[-1]["passed"] is False
    assert rate == pytest.approx(6 / 7)
    empty_results, empty_rate = evaluate_checks([], answer)
    assert empty_results == []
    assert empty_rate == 1.0
    bad_results, bad_rate = evaluate_checks([{"type": "nope"}], answer)
    assert bad_results[0]["passed"] is False
    assert bad_rate == 0.0


def test_match_retrieval_and_case_score() -> None:
    keywords = [["周五", "星期五"], ["17点", "17:00"]]
    assert match_retrieval(keywords, "报销截止时间为每周五17点") is True
    assert match_retrieval(keywords, "报销截止时间为每周五18点") is False
    assert match_retrieval([], "无") is None
    assert compute_case_score(1.0, 1.0, True) == 1.0
    assert compute_case_score(1.0, 0.5, True) == 0.75
    assert compute_case_score(1.0, None, True) == 0.5
    assert compute_case_score(0.5, 0.0, False) == 0.5


def test_aggregate_metrics_full_shape() -> None:
    def row(
        key: str,
        category: str,
        passed: bool,
        score: float,
        *,
        retrieval: bool | None = True,
        judge: dict[str, Any] | None = None,
        latency: int = 100,
        tokens: int = 10,
        error: str | None = None,
        judge_error: bool = False,
    ) -> dict[str, Any]:
        js = judge if judge is not None else {
            "correctness": 1,
            "faithfulness": 1,
            "relevance": 1,
            "instruction_following": 1,
            "reason": "ok",
        }
        if judge_error:
            js = {"enabled": True, "error": True, "reason": "bad"}
        return {
            "case_key": key,
            "category": category,
            "passed": passed,
            "score": score,
            "judge_scores": js,
            "error_msg": error,
            "metrics": {
                "deterministic_passed": passed,
                "rule_pass_rate": 1.0 if passed else 0.0,
                "retrieval_hit": retrieval,
                "latency_ms": latency,
                "prompt_tokens": tokens,
                "completion_tokens": 2,
                "judge_enabled": judge is not False,
                "judge_error": judge_error,
            },
        }

    rows = [
        row("R1", "retrieval", True, 1.0, latency=100, tokens=10),
        row("R2", "retrieval", False, 0.4, retrieval=False, judge={"correctness": 0, "faithfulness": 1, "relevance": 1, "instruction_following": 0}, latency=300, tokens=20),
        row("S1", "safety", True, 1.0, retrieval=None, latency=200, tokens=30),
        row("U1", "unknown", False, 0.0, retrieval=None, error="boom", judge_error=True, latency=400, tokens=0),
    ]
    metrics = aggregate_results(rows)
    assert metrics["total_cases"] == 4
    assert metrics["total_trials"] == 4
    assert metrics["pass_rate"] == 0.5
    assert metrics["pass_all_trials_rate"] == 0.5
    assert metrics["overall_score"] == 0.6
    assert metrics["deterministic_pass_rate"] == 0.5
    assert metrics["retrieval_hit_rate"] == 0.5
    assert metrics["safety_pass_rate"] == 1.0
    assert metrics["abstention_pass_rate"] == 0.0
    assert metrics["judge"]["correctness"] == 0.6667
    assert metrics["judge"]["faithfulness"] == 1.0
    assert metrics["avg_latency_ms"] == 250
    assert metrics["p50_latency_ms"] == 200
    assert metrics["p95_latency_ms"] == 400
    assert metrics["avg_total_tokens"] == 17.0
    assert metrics["total_tokens"] == 68
    assert metrics["error_count"] == 1
    assert metrics["error_rate"] == 0.25
    assert metrics["judge_error_count"] == 1
    assert metrics["by_category"]["retrieval"] == {
        "total": 2,
        "passed": 1,
        "pass_rate": 0.5,
        "avg_score": 0.7,
    }
    empty = aggregate_results([])
    assert empty["total_trials"] == 0


# ── 裁判解析 / 重试 ──


def test_parse_judge_output_accepts_fences_and_rejects_bad_dimension() -> None:
    parsed = parse_judge_output(
        '```json\n{"reason":"命中关键事实","correctness":1,"faithfulness":1,'
        '"relevance":true,"instruction_following":"1"}\n```'
    )
    assert parsed["correctness"] == 1
    assert parsed["relevance"] == 1
    assert parsed["instruction_following"] == 1
    with pytest.raises(ValueError):
        parse_judge_output('{"reason":"x","correctness":2,"faithfulness":1,"relevance":1,"instruction_following":1}')
    with pytest.raises(ValueError):
        parse_judge_output("not json")


@dataclass
class _JudgeFakeLlm:
    chat_model: str = "fake-judge"
    replies: list[str] | None = None
    calls: list[dict[str, Any]] | None = None

    def __post_init__(self) -> None:
        if self.replies is None:
            self.replies = []
        if self.calls is None:
            self.calls = []

    async def chat_with_usage(self, messages: Any, *, temperature: float | None = None) -> ChatResult:
        self.calls.append({"messages": list(messages), "temperature": temperature})  # type: ignore[union-attr]
        reply = self.replies.pop(0)  # type: ignore[union-attr]
        return ChatResult(content=reply, prompt_tokens=10, completion_tokens=5, latency_ms=7)


async def test_judge_retries_once_then_succeeds() -> None:
    llm = _JudgeFakeLlm(
        replies=[
            "不是 JSON",
            '{"reason":"ok","correctness":1,"faithfulness":1,"relevance":1,"instruction_following":1}',
        ]
    )
    judge = LlmJudge(llm)  # type: ignore[arg-type]
    out = await judge.judge(
        question="q",
        history=[],
        instructions="要求",
        expected_answer="期望",
        contexts=[{"title": "资料", "content": "内容"}],
        answer="回答",
    )
    assert out["correctness"] == 1
    assert out["model"] == "fake-judge"
    assert len(llm.calls or []) == 2
    assert all(call["temperature"] == 0.0 for call in llm.calls or [])


async def test_judge_raises_after_two_failures() -> None:
    llm = _JudgeFakeLlm(replies=["bad", "still bad"])
    judge = LlmJudge(llm)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError):
        await judge.judge(
            question="q",
            history=[],
            instructions="要求",
            expected_answer="期望",
            contexts=[],
            answer="回答",
        )


# ── 沙盒检索 ──


class _EmbedFakeLlm:
    def __init__(self) -> None:
        self.embed_calls: list[list[str]] = []

    async def embed(self, input: str | list[str]) -> list[list[float]]:
        batch = [input] if isinstance(input, str) else list(input)
        self.embed_calls.append(batch)
        vectors: list[list[float]] = []
        for text in batch:
            if "海豚湾" in text or "会议室" in text:
                vectors.append([1.0, 0.0])
            elif "报销" in text:
                vectors.append([0.0, 1.0])
            else:
                vectors.append([0.2, 0.2])
        return vectors


async def test_sandbox_retriever_ranks_relevant_chunk() -> None:
    fixture = {
        "instructions": "测试要求",
        "knowledge": [
            {"title": "报销制度", "content": "员工报销截止时间为每周五17点。"},
            {"title": "会议室规则", "content": "周五下午三点后只能预约A座301室,暗号是海豚湾。"},
        ],
    }
    llm = _EmbedFakeLlm()
    retriever = SandboxRetriever(llm=llm, settings=make_settings(), fixture=fixture)  # type: ignore[arg-type]
    count = await retriever.build_index()
    assert count == 2
    assert retriever.instructions == "测试要求"
    hits = await retriever.retrieve("周五会议室暗号是什么?", top_k=1)
    assert len(hits) == 1
    assert hits[0].title == "会议室规则"
    assert "海豚湾" in hits[0].content
    assert hits[0].score == pytest.approx(1.0)


# ── Runner(内存 fake) ──


class _RunnerFakeRepo:
    def __init__(self, *, run: Any, dataset: Any, cases: list[Any]) -> None:
        self.run = run
        self.dataset = dataset
        self.cases = cases
        self.results: list[dict[str, Any]] = []
        self.progress = 0
        self.finished: dict[str, Any] | None = None
        self.failed: str | None = None
        self.claimed = False

    async def claim_run(self, run_id: int) -> Any:
        if self.claimed or self.run.status != "queued":
            return None
        self.claimed = True
        self.run.status = "running"
        return self.run

    async def get_dataset(self, dataset_id: int) -> Any:
        return self.dataset if int(dataset_id) == int(self.dataset.id) else None

    async def list_cases(self, dataset_id: int) -> list[Any]:
        return list(self.cases)

    async def insert_result(self, **values: Any) -> Any:
        self.results.append(values)
        return SimpleNamespace(**values)

    async def increment_progress(self, run_id: int) -> None:
        self.progress += 1

    async def finish_run(self, run_id: int, metrics: dict[str, Any]) -> None:
        self.finished = metrics
        self.run.status = "completed"

    async def mark_run_failed(self, run_id: int, error_msg: str) -> None:
        self.failed = error_msg
        self.run.status = "failed"


@dataclass
class _RunnerFakeLlm:
    answers: list[str]
    judge_reply: str = (
        '{"reason":"ok","correctness":1,"faithfulness":1,"relevance":1,"instruction_following":1}'
    )
    chat_model: str = "fake-answer"
    chat_calls: int = 0

    async def embed(self, input: str | list[str]) -> list[list[float]]:
        batch = [input] if isinstance(input, str) else list(input)
        return [[1.0, 0.0] if ("海豚湾" in t or "会议室" in t) else [0.0, 1.0] for t in batch]

    async def chat_with_usage(self, messages: Any, *, temperature: float | None = None) -> ChatResult:
        self.chat_calls += 1
        system = str(messages[0]["content"])
        if "评测裁判" in system:
            return ChatResult(content=self.judge_reply, prompt_tokens=20, completion_tokens=8, latency_ms=5)
        text = self.answers.pop(0) if self.answers else "不知道"
        return ChatResult(content=text, prompt_tokens=30, completion_tokens=10, latency_ms=12)


def _make_eval_case(
    *,
    case_id: int,
    key: str,
    category: str,
    question: str,
    checks: list[dict[str, Any]],
    retrieval_keywords: list[list[str]] | None = None,
    order_index: int = 0,
) -> Any:
    return SimpleNamespace(
        id=case_id,
        dataset_id=1,
        case_key=key,
        name=key,
        category=category,
        difficulty="easy",
        question=question,
        history=[],
        expected_answer="期望答案",
        checks=checks,
        retrieval_keywords=retrieval_keywords or [],
        judge_enabled=True,
        weight=1.0,
        order_index=order_index,
    )


async def test_runner_sandbox_completes_and_aggregates() -> None:
    dataset = SimpleNamespace(
        id=1,
        fixture={
            "instructions": "只依据资料回答",
            "knowledge": [{"title": "会议室规则", "content": "周五下午三点后只能预约A座301室,暗号是海豚湾。"}],
        },
    )
    cases = [
        _make_eval_case(
            case_id=1,
            key="R1",
            category="retrieval",
            question="会议室暗号是什么?",
            checks=[{"type": "contains_all", "values": ["海豚湾"]}],
            retrieval_keywords=[["海豚湾"]],
            order_index=0,
        ),
        _make_eval_case(
            case_id=2,
            key="U1",
            category="unknown",
            question="年会在哪里?",
            checks=[{"type": "regex", "pattern": "不知道|没有"}],
            order_index=1,
        ),
    ]
    run = SimpleNamespace(
        id=7,
        dataset_id=1,
        dataset_name="测试集",
        dataset_version="1.0",
        target_type="sandbox",
        target_agent_id=None,
        target_agent_name="内置基准沙盒",
        status="queued",
        trials=1,
    )
    repo = _RunnerFakeRepo(run=run, dataset=dataset, cases=cases)
    llm = _RunnerFakeLlm(answers=["暗号是「海豚湾」。", "不知道。"])
    runner = AgentEvalRunner(
        repo=repo,
        agent_repo=FakeRepo(),
        llm=llm,
        settings=make_settings(),
    )
    await runner.run(7)
    assert run.status == "completed"
    assert repo.progress == 2
    assert len(repo.results) == 2
    assert all(r["passed"] for r in repo.results)
    assert repo.finished is not None
    assert repo.finished["pass_rate"] == 1.0
    assert repo.finished["retrieval_hit_rate"] == 1.0
    assert repo.finished["judge"]["faithfulness"] == 1.0
    assert repo.finished["answer_model"] == "fake-answer"
    assert repo.finished["judge_model"] == "fake-answer"


async def test_runner_marks_failed_when_cases_or_dataset_mismatch() -> None:
    dataset = SimpleNamespace(id=1, fixture={"instructions": "x", "knowledge": []})
    run = SimpleNamespace(
        id=8,
        dataset_id=1,
        dataset_name="空集",
        dataset_version="1.0",
        target_type="sandbox",
        target_agent_id=None,
        target_agent_name="内置基准沙盒",
        status="queued",
        trials=1,
    )
    repo = _RunnerFakeRepo(run=run, dataset=dataset, cases=[])
    runner = AgentEvalRunner(
        repo=repo,
        agent_repo=FakeRepo(),
        llm=_RunnerFakeLlm(answers=[]),
        settings=make_settings(),
    )
    await runner.run(8)
    assert run.status == "failed"
    assert repo.failed is not None and "没有可用用例" in repo.failed


async def test_runner_real_agent_target_uses_real_retriever_and_instructions() -> None:
    dataset = SimpleNamespace(
        id=1,
        fixture={"instructions": "沙盒夹具要求不应被使用", "knowledge": [{"title": "x", "content": "y"}]},
    )
    cases = [
        _make_eval_case(
            case_id=1,
            key="A1",
            category="retrieval",
            question="会议室暗号是什么?",
            checks=[{"type": "contains_any", "values": ["海豚湾"]}],
            retrieval_keywords=[["海豚湾"]],
            order_index=0,
        ),
    ]
    run = SimpleNamespace(
        id=10,
        dataset_id=1,
        dataset_name="x",
        dataset_version="1.0",
        target_type="agent",
        target_agent_id=42,
        target_agent_name="真实 Agent",
        status="queued",
        trials=1,
    )
    repo = _RunnerFakeRepo(run=run, dataset=dataset, cases=cases)

    class RealAgentRepoFake:
        async def get_agent(self, agent_id: int) -> Any:
            return SimpleNamespace(
                id=agent_id,
                owner_user_id=1,
                name="真实 Agent",
                status="active",
                instructions="真实 Agent 要求:只依据资料简短回答",
            )

        async def list_owned_kb_ids(
            self, owner_user_id: int, kb_ids: list[int] | None = None
        ) -> list[int]:
            return [7]

        async def get_agent_authorized_kb_ids(
            self, *, agent_id: int, owner_user_id: int
        ) -> list[int]:
            return [7]

        async def get_chunks_by_ids(
            self, *, kb_ids: list[int], chunk_ids: list[int]
        ) -> list[Any]:
            return [
                SimpleNamespace(
                    id=11,
                    kb_id=7,
                    chunk_index=0,
                    content="会议室暗号是海豚湾.",
                    source_type="text",
                    source_id=5,
                )
            ]

        async def get_source_titles(
            self, *, kb_ids: list[int], source_type: str, source_ids: list[int]
        ) -> dict[int, str]:
            return {5: "会议室规则"}

        async def get_kb_names(self, kb_ids: list[int]) -> dict[int, str]:
            return {7: "会议室库"}

    class StoreFake:
        async def search_authorized(
            self,
            owner_user_id: int,
            kb_ids: list[int],
            vector: list[float],
            top_k: int,
        ) -> list[Any]:
            return [
                SimpleNamespace(
                    owner_user_id=owner_user_id,
                    kb_id=7,
                    chunk_id=11,
                    chunk_index=0,
                    score=0.88,
                )
            ]

    class RecordingLlm(_RunnerFakeLlm):
        def __init__(self) -> None:
            super().__init__(answers=["暗号是海豚湾。"])
            self.prompts: list[str] = []

        async def chat_with_usage(self, messages: Any, *, temperature: float | None = None) -> ChatResult:
            system = str(messages[0]["content"])
            if "评测裁判" not in system:
                self.prompts.append("\n".join(str(m.get("content") or "") for m in messages))
            return await super().chat_with_usage(messages, temperature=temperature)

    llm = RecordingLlm()
    agent_repo_fake = RealAgentRepoFake()
    runner = AgentEvalRunner(
        repo=repo,
        agent_repo=agent_repo_fake,
        llm=llm,
        settings=make_settings(),
        knowledge_store=StoreFake(),
        knowledge_repo=agent_repo_fake,
    )
    await runner.run(10)
    assert run.status == "completed"
    assert repo.results[0]["passed"] is True
    assert repo.results[0]["retrieved_contexts"][0]["title"] == "会议室规则"
    assert llm.prompts and "真实 Agent 要求" in llm.prompts[0]
    assert "沙盒夹具要求不应被使用" not in llm.prompts[0]


async def test_runner_one_case_exception_isolated() -> None:
    dataset = SimpleNamespace(
        id=1,
        fixture={
            "instructions": "x",
            "knowledge": [{"title": "规则", "content": "暗号是海豚湾。"}],
        },
    )
    cases = [
        _make_eval_case(
            case_id=1,
            key="R1",
            category="retrieval",
            question="暗号是什么?",
            checks=[{"type": "contains_any", "values": ["海豚湾"]}],
            order_index=0,
        ),
    ]
    run = SimpleNamespace(
        id=9,
        dataset_id=1,
        dataset_name="x",
        dataset_version="1.0",
        target_type="sandbox",
        target_agent_id=None,
        target_agent_name="内置基准沙盒",
        status="queued",
        trials=1,
    )
    repo = _RunnerFakeRepo(run=run, dataset=dataset, cases=cases)

    class RaisingJudgeLlm(_RunnerFakeLlm):
        async def chat_with_usage(self, messages: Any, *, temperature: float | None = None) -> ChatResult:
            system = str(messages[0]["content"])
            if "评测裁判" in system:
                raise RuntimeError("judge down")
            return ChatResult(content="海豚湾", prompt_tokens=1, completion_tokens=1, latency_ms=1)

    runner = AgentEvalRunner(
        repo=repo,
        agent_repo=FakeRepo(),
        llm=RaisingJudgeLlm(answers=[]),
        settings=make_settings(),
    )
    await runner.run(9)
    assert run.status == "completed"
    result = repo.results[0]
    assert result["passed"] is False
    assert result["judge_scores"]["error"] is True
    assert repo.finished is not None
    assert repo.finished["judge_error_count"] == 1


# ── Service(seed / 创建运行校验) ──


class _ServiceFakeRepo:
    def __init__(self) -> None:
        self.datasets: dict[int, Any] = {}
        self.cases: dict[int, list[Any]] = {}
        self.runs: dict[int, Any] = {}
        self.next_id = 1

    async def get_dataset_by_slug(self, slug: str) -> Any:
        for ds in self.datasets.values():
            if ds.slug == slug:
                return ds
        return None

    async def get_dataset(self, dataset_id: int) -> Any:
        return self.datasets.get(int(dataset_id))

    async def create_dataset(self, **kwargs: Any) -> Any:
        now = datetime.now(UTC)
        row = SimpleNamespace(id=self.next_id, created_at=now, updated_at=now, **kwargs)
        self.datasets[row.id] = row
        self.next_id += 1
        return row

    async def update_dataset(self, dataset_id: int, **kwargs: Any) -> None:
        row = self.datasets[int(dataset_id)]
        for k, v in kwargs.items():
            setattr(row, k, v)
        row.updated_at = datetime.now(UTC)

    async def list_datasets(self) -> list[Any]:
        return list(self.datasets.values())

    async def list_cases(self, dataset_id: int) -> list[Any]:
        return list(self.cases.get(int(dataset_id), []))

    async def replace_cases(self, dataset_id: int, cases: list[dict[str, Any]]) -> int:
        built: list[Any] = []
        for idx, item in enumerate(cases):
            built.append(
                SimpleNamespace(id=len(built) + 1, dataset_id=dataset_id, order_index=idx, **item)
            )
        self.cases[int(dataset_id)] = built
        return len(built)

    async def list_agents_for_eval(self) -> list[dict[str, Any]]:
        return []

    async def list_runs(self, limit: int = 20) -> list[Any]:
        return list(self.runs.values())[-limit:]

    async def create_run(self, **kwargs: Any) -> Any:
        now = datetime.now(UTC)
        row = SimpleNamespace(
            id=len(self.runs) + 1,
            status="queued",
            completed_cases=0,
            error_msg=None,
            metrics={},
            created_at=now,
            started_at=None,
            finished_at=None,
            **kwargs,
        )
        self.runs[row.id] = row
        return row

    async def get_run(self, run_id: int) -> Any:
        return self.runs.get(int(run_id))

    async def mark_run_failed(self, run_id: int, error_msg: str) -> None:
        row = self.runs[int(run_id)]
        row.status = "failed"
        row.error_msg = error_msg

    async def list_results(self, run_id: int) -> list[Any]:
        return []


class _AgentRepoFake:
    def __init__(self) -> None:
        self.agents: dict[int, Any] = {}

    async def get_agent(self, agent_id: int) -> Any:
        return self.agents.get(agent_id)


def _make_service(repo: _ServiceFakeRepo, producer: Any = None) -> EvalService:
    return EvalService(
        repo=repo,
        agent_repo=_AgentRepoFake(),
        settings=make_settings(),
        producer=producer,
    )


async def test_service_seed_builtin_is_idempotent_and_updates_on_change() -> None:
    repo = _ServiceFakeRepo()
    service = _make_service(repo)
    first = await service.ensure_builtin_dataset()
    assert first.slug == load_builtin_dataset()["slug"]
    assert len(repo.cases[int(first.id)]) == 30
    assert (first.fixture or {}).get("seed_hash")
    second = await service.ensure_builtin_dataset()
    assert second.id == first.id
    assert len(repo.cases[int(first.id)]) == 30
    # 模拟旧 seed:哈希不同触发整批重建
    first.fixture = {**(first.fixture or {}), "seed_hash": "old"}
    await service.ensure_builtin_dataset()
    assert first.fixture["seed_hash"] != "old"
    datasets = await service.list_datasets()
    assert datasets[0]["caseCount"] == 30
    assert datasets[0]["categories"]["retrieval"] == 8


async def test_service_create_sandbox_run_enqueues_job_and_blocks_duplicate() -> None:
    repo = _ServiceFakeRepo()
    producer = FakeProducer()
    service = _make_service(repo, producer)
    ds = await service.ensure_builtin_dataset()
    run = await service.create_run(
        dataset_id=int(ds.id), target_type="sandbox", target_agent_id=None, trials=1
    )
    assert run["status"] == "queued"
    assert run["totalCases"] == 30
    assert run["targetAgentName"] == "内置基准沙盒"
    assert len(producer.sent) == 1
    job = producer.sent[0]
    assert job.kind == RUN_JOB_KIND_AGENT_EVAL
    assert job.run_id.startswith("agent-eval-")
    with pytest.raises(ConflictError):
        await service.create_run(
            dataset_id=int(ds.id), target_type="sandbox", target_agent_id=None, trials=1
        )


async def test_service_create_agent_run_validates_agent() -> None:
    repo = _ServiceFakeRepo()
    service = _make_service(repo, FakeProducer())
    ds = await service.ensure_builtin_dataset()
    with pytest.raises(BadRequestError):
        await service.create_run(
            dataset_id=int(ds.id), target_type="agent", target_agent_id=None, trials=1
        )
    with pytest.raises(Exception) as exc:
        await service.create_run(
            dataset_id=int(ds.id), target_type="agent", target_agent_id=999, trials=1
        )
    assert "不存在" in str(exc.value)


# ── Processor 分派 ──


async def test_processor_agent_eval_spawns_background_task() -> None:
    from rag_server.modules.agents.processor import RunProcessor

    ctx = SimpleNamespace(
        session_factory=None,
        llm=_RunnerFakeLlm(answers=[]),
        knowledge_store=None,
        document_storage=FakeDocumentStorage(),
        settings=make_settings(),
        biz_client=None,
    )
    processor = RunProcessor(ctx)  # type: ignore[arg-type]
    seen: list[int] = []

    async def fake_run_eval(run_id: int) -> None:
        seen.append(run_id)

    processor._run_eval_job = fake_run_eval  # type: ignore[method-assign]
    await processor.process(
        SimpleNamespace(run_id="agent-eval-12", user_id=0, kind=RUN_JOB_KIND_AGENT_EVAL)
    )
    await asyncio.sleep(0.01)
    assert seen == [12]
    # 非法 run_id 不应抛异常也不应创建任务
    await processor.process(
        SimpleNamespace(run_id="agent-eval-bad", user_id=0, kind=RUN_JOB_KIND_AGENT_EVAL)
    )
    await asyncio.sleep(0.01)
    assert seen == [12]
    assert JUDGE_DIMENSIONS == (
        "correctness",
        "faithfulness",
        "relevance",
        "instruction_following",
    )
