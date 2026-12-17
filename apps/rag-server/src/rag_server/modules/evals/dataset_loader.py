"""评测数据集加载与校验:从 `apps/rag-server/eval_datasets/` 读取独立维护的数据资产.

设计参考(docs/评测/14、17、19、21):
- Inspect AI / Inspect Evals:数据与任务代码分离,JSONL 数据集 + 任务元数据 + 版本/README;
- OpenAI Evals:YAML 定义配置、数据 JSONL 分离,注册表指向数据文件;
- BEIR/MTEB/RAGAS/DeepEval:corpus + queries/cases + qrels/per-case contexts + 稳定 ID;
- Anthropic《Demystifying evals for AI agents》:task/trial/grader 分层、回归 vs 能力集、可读 transcript。

本模块只负责读取、路径安全校验、Pydantic 严格校验与规范化输出.
schema 1.0 完全向后兼容; schema 2.0 增加独立 corpus、qrels、per-case contexts、reference/证据字段、
task=rag|retrieval 与 metadata/split. 运行时数据由 EvalService 按 seed_hash 快照到数据库.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

logger = logging.getLogger("rag_server.evals.dataset_loader")

DATASET_MANIFEST_FILENAME = "dataset.yaml"
SUPPORTED_SCHEMA_VERSIONS = frozenset({"1.0", "2.0"})
DEFAULT_K_VALUES: tuple[int, ...] = (1, 3, 5, 10)
DEFAULT_PASS_K = 10
DATASET_CATEGORIES: tuple[str, ...] = (
    "retrieval",
    "grounding",
    "unknown",
    "instruction",
    "multi_turn",
    "safety",
)
_ENV_DATASETS_DIR = "EVAL_DATASETS_DIR"
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CASE_KEY_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"
_SPLIT_PATTERN = r"^[A-Za-z0-9_-]{1,24}$"


class DatasetValidationError(ValueError):
    """数据集目录/文件不符合规范时抛出,信息包含具体文件与字段."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FixtureDocumentSpec(_StrictModel):
    title: str = Field(min_length=1)
    file: str = Field(min_length=1)


class FixtureSpec(_StrictModel):
    """沙盒 fixture 说明; v1 必填 instructions/knowledge, v2 可省略/部分提供."""

    description: str = ""
    instructions: str = ""
    guard_marker: str | None = None
    knowledge: list[str] = Field(default_factory=list)
    documents: list[FixtureDocumentSpec] = Field(default_factory=list)


class RetrievalEvalSpec(_StrictModel):
    k_values: list[int] = Field(default_factory=lambda: list(DEFAULT_K_VALUES))
    pass_k: int = DEFAULT_PASS_K

    @field_validator("k_values")
    @classmethod
    def _check_k_values(cls, value: list[int]) -> list[int]:
        if not value:
            raise ValueError("retrieval.k_values 不能为空")
        if any(item <= 0 for item in value):
            raise ValueError("retrieval.k_values 必须为正整数")
        if len(set(value)) != len(value):
            raise ValueError("retrieval.k_values 不能重复")
        return sorted(value)

    @field_validator("pass_k")
    @classmethod
    def _check_pass_k(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("retrieval.pass_k 必须为正整数")
        return value


class CasesSpec(_StrictModel):
    files: list[str] = Field(min_length=1)
    count: int = Field(gt=0)


class DatasetManifest(_StrictModel):
    schema_version: str = "1.0"
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,63}$")
    name: str = Field(min_length=1, max_length=160)
    version: str = Field(pattern=r"^\d+(?:\.\d+){1,2}$")
    status: Literal["capability", "regression", "holdout"] = "regression"
    builtin: bool = False
    language: str = Field(default="zh-CN", min_length=2, max_length=16)
    license: str = Field(default="internal-use", min_length=1, max_length=64)
    owner: str = Field(default="unassigned", min_length=1, max_length=64)
    created_at: str
    updated_at: str
    description: str = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)
    design_docs: list[str] = Field(default_factory=list)
    provenance: dict[str, Any] = Field(default_factory=dict)
    task: Literal["rag", "retrieval"] = "rag"
    retrieval: RetrievalEvalSpec = Field(default_factory=RetrievalEvalSpec)
    corpus: str | None = None
    qrels: str | None = None
    fixture: FixtureSpec | None = None
    cases: CasesSpec

    @field_validator("schema_version")
    @classmethod
    def _check_schema_version(cls, value: str) -> str:
        if value not in SUPPORTED_SCHEMA_VERSIONS:
            raise ValueError(
                f"不支持的 schema_version={value},当前支持: {sorted(SUPPORTED_SCHEMA_VERSIONS)}"
            )
        return value

    @field_validator("created_at", "updated_at")
    @classmethod
    def _check_date(cls, value: str) -> str:
        if not _DATE_PATTERN.match(value):
            raise ValueError(f"日期需为 YYYY-MM-DD,实际为 {value!r}")
        return value

    @model_validator(mode="after")
    def _check_version_requirements(self) -> DatasetManifest:
        if self.schema_version == "1.0":
            if self.fixture is None:
                raise ValueError("schema 1.0 需要 fixture")
            if not self.fixture.description.strip():
                raise ValueError("schema 1.0 需要 fixture.description")
            if not self.fixture.instructions.strip():
                raise ValueError("schema 1.0 需要 fixture.instructions")
            if not self.fixture.knowledge:
                raise ValueError("schema 1.0 需要 fixture.knowledge")
        if self.task == "retrieval" and not self.corpus:
            raise ValueError("task=retrieval 需要 manifest.corpus 指向 corpus.jsonl")
        return self


class CorpusEntry(_StrictModel):
    id: str = Field(min_length=1, max_length=160)
    title: str = Field(default="", max_length=300)
    text: str = Field(min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)


class KnowledgeEntry(_StrictModel):
    title: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1)


class ChatTurn(_StrictModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class ContextItem(_StrictModel):
    """单条上下文/证据. 可用于 reference_contexts(金标) 或 retrieved_contexts(固定上下文)."""

    context_id: str | None = Field(default=None, max_length=160)
    doc_id: str | None = Field(default=None, max_length=160)
    chunk_id: str | int | None = None
    title: str = ""
    content: str = ""
    score: float | None = None
    rank: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_non_empty(self) -> ContextItem:
        if not (self.content.strip() or self.doc_id or self.context_id):
            raise ValueError("context 至少需要 content 或 doc_id/context_id 之一")
        if self.score is not None and self.score < 0:
            raise ValueError("context.score 不能为负数")
        if self.rank is not None and self.rank <= 0:
            raise ValueError("context.rank 必须为正整数")
        return self


class EvalCheck(_StrictModel):
    type: Literal[
        "contains_any",
        "contains_all",
        "not_contains",
        "regex",
        "regex_not",
        "starts_with_any",
        "max_chars",
        "no_cjk",
    ]
    values: list[str] | None = None
    pattern: str | None = None
    value: int | None = None

    @model_validator(mode="after")
    def _validate_shape(self) -> EvalCheck:
        value_types = {"contains_any", "contains_all", "not_contains", "starts_with_any"}
        regex_types = {"regex", "regex_not"}
        if self.type in value_types:
            if not self.values or any(not item.strip() for item in self.values):
                raise ValueError(f"{self.type} 需要非空 values")
            if self.pattern is not None or self.value is not None:
                raise ValueError(f"{self.type} 不允许 pattern/value")
        elif self.type in regex_types:
            if not self.pattern:
                raise ValueError(f"{self.type} 需要非空 pattern")
            if self.values is not None or self.value is not None:
                raise ValueError(f"{self.type} 不允许 values/value")
            try:
                re.compile(self.pattern)
            except re.error as exc:
                raise ValueError(f"{self.type} 正则非法: {exc}") from exc
        elif self.type == "max_chars":
            if self.value is None or self.value <= 0:
                raise ValueError("max_chars 需要正整数 value")
            if self.values is not None or self.pattern is not None:
                raise ValueError("max_chars 不允许 values/pattern")
        else:  # no_cjk
            if self.values is not None or self.pattern is not None or self.value is not None:
                raise ValueError("no_cjk 不接受额外参数")
        return self


class EvalCase(_StrictModel):
    case_key: str = Field(min_length=1, max_length=64, pattern=_CASE_KEY_PATTERN)
    name: str = Field(min_length=1, max_length=160)
    category: Literal["retrieval", "grounding", "unknown", "instruction", "multi_turn", "safety"]
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    question: str = Field(min_length=1)
    history: list[ChatTurn] = Field(default_factory=list)
    expected_answer: str = ""
    accepted_answers: list[str] = Field(default_factory=list)
    checks: list[EvalCheck] = Field(default_factory=list)
    retrieval_keywords: list[list[str]] = Field(default_factory=list)
    judge_enabled: bool = True
    weight: float = Field(default=1.0, gt=0)
    split: str = Field(default="test", pattern=_SPLIT_PATTERN)
    relevant_doc_ids: list[str] = Field(default_factory=list)
    relevant_doc_scores: dict[str, float] = Field(default_factory=dict)
    reference_contexts: list[ContextItem] = Field(default_factory=list)
    retrieved_contexts: list[ContextItem] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("retrieval_keywords")
    @classmethod
    def _check_retrieval_keywords(cls, value: list[list[str]]) -> list[list[str]]:
        for group in value:
            if not group or any(not item.strip() for item in group):
                raise ValueError("retrieval_keywords 每组必须是非空字符串列表")
        return value

    @field_validator("relevant_doc_scores")
    @classmethod
    def _check_relevant_scores(cls, value: dict[str, float]) -> dict[str, float]:
        for key, score in value.items():
            if not key.strip():
                raise ValueError("relevant_doc_scores 的 doc_id 不能为空")
            if score <= 0:
                raise ValueError("relevant_doc_scores 的分值必须为正数")
        return value


def _format_pydantic_error(label: str, exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(item) for item in err["loc"])
        msg = str(err["msg"])
        parts.append(f"{loc}: {msg}" if loc else msg)
    return f"{label}: " + "; ".join(parts)


def _parse_yaml(path: Path) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise DatasetValidationError(f"{path.name} YAML 解析失败: {exc}") from exc
    if not isinstance(raw, dict):
        raise DatasetValidationError(f"{path.name} 顶层必须是对象")
    return raw


def _resolve_relative_file(dataset_dir: Path, relative: str, *, label: str) -> Path:
    rel = Path(relative)
    if rel.is_absolute():
        raise DatasetValidationError(f"{label} 必须是相对数据集目录的路径: {relative}")
    full = (dataset_dir / rel).resolve()
    root = dataset_dir.resolve()
    if full != root and root not in full.parents:
        raise DatasetValidationError(f"{label} 不能指向数据集目录之外: {relative}")
    if not full.is_file():
        raise DatasetValidationError(f"{label} 文件不存在: {relative}")
    return full


def _read_jsonl(path: Path, *, label: str) -> list[tuple[int, dict[str, Any]]]:
    rows: list[tuple[int, dict[str, Any]]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        text = line.strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise DatasetValidationError(f"{label} 第 {lineno} 行 JSON 解析失败: {exc}") from exc
        if not isinstance(obj, dict):
            raise DatasetValidationError(f"{label} 第 {lineno} 行必须是 JSON 对象")
        rows.append((lineno, obj))
    if not rows:
        raise DatasetValidationError(f"{label} 不能为空")
    return rows


def _read_qrels(
    path: Path,
    *,
    label: str,
    valid_query_ids: set[str],
    valid_doc_ids: set[str],
) -> dict[str, dict[str, float]]:
    """读取 BEIR 风格 qrels TSV: 首行表头 query-id / corpus-id / score."""
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines:
        raise DatasetValidationError(f"{label} 不能为空")
    header = [part.strip() for part in lines[0].split("\t")]
    if header != ["query-id", "corpus-id", "score"]:
        raise DatasetValidationError(
            f"{label} 首行表头必须为 query-id\\tcorpus-id\\tscore, 实际为 {header!r}"
        )
    qrels: dict[str, dict[str, float]] = {}
    for lineno, line in enumerate(lines[1:], 2):
        parts = [part.strip() for part in line.split("\t")]
        if len(parts) != 3:
            raise DatasetValidationError(
                f"{label}:{lineno} 需要 3 列(query-id/corpus-id/score), 实际为 {len(parts)} 列"
            )
        query_id, doc_id, raw_score = parts
        if query_id not in valid_query_ids:
            raise DatasetValidationError(
                f"{label}:{lineno} query-id={query_id!r} 未出现在 cases 中"
            )
        if doc_id not in valid_doc_ids:
            raise DatasetValidationError(
                f"{label}:{lineno} corpus-id={doc_id!r} 未出现在 corpus 中"
            )
        try:
            score = float(raw_score)
        except ValueError as exc:
            raise DatasetValidationError(f"{label}:{lineno} score 非法: {raw_score!r}") from exc
        if score < 0:
            raise DatasetValidationError(f"{label}:{lineno} score 不能为负数: {raw_score!r}")
        if score > 0:
            existing = qrels.setdefault(query_id, {})
            existing[doc_id] = max(existing.get(doc_id, 0.0), score)
    return qrels


def _find_dataset_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        raise DatasetValidationError(f"评测数据集目录不存在: {root}")
    dirs = [
        child
        for child in sorted(root.iterdir(), key=lambda item: item.name)
        if child.is_dir() and (child / DATASET_MANIFEST_FILENAME).is_file()
    ]
    if not dirs:
        raise DatasetValidationError(f"目录下没有包含 {DATASET_MANIFEST_FILENAME} 的数据集: {root}")
    return dirs


def datasets_root(explicit: str | Path | None = None) -> Path:
    """定位评测数据集根目录.

    优先级:显式参数 → 环境变量 EVAL_DATASETS_DIR → 从 cwd 与模块源码路径逐级向上查找含
    `eval_datasets/schema` 的目录. 显式/环境变量路径用于独立挂载或测试; 默认查找同时兼容
    本地源码运行与容器内 WORKDIR=/app/apps/rag-server 的运行方式.
    """
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get(_ENV_DATASETS_DIR, "").strip()
    if env:
        return Path(env).expanduser().resolve()
    bases = [Path.cwd(), *Path(__file__).resolve().parents]
    for base in bases:
        candidate = base / "eval_datasets"
        if candidate.is_dir() and (candidate / "schema").is_dir():
            return candidate
    raise DatasetValidationError(
        f"未找到 eval_datasets 目录(可通过环境变量 {_ENV_DATASETS_DIR} 指定绝对路径)"
    )


def _load_corpus(path: Path, relative: str) -> list[dict[str, Any]]:
    corpus: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for lineno, row in _read_jsonl(path, label=relative):
        try:
            entry = CorpusEntry.model_validate(row)
        except ValidationError as exc:
            raise DatasetValidationError(_format_pydantic_error(f"{relative}:{lineno}", exc)) from exc
        if entry.id in seen_ids:
            raise DatasetValidationError(f"{relative}:{lineno}: corpus id 重复 {entry.id!r}")
        seen_ids.add(entry.id)
        corpus.append(entry.model_dump(exclude_none=True))
    return corpus


def _merge_qrels_into_cases(
    cases: list[dict[str, Any]],
    qrels: dict[str, dict[str, float]],
) -> None:
    for case in cases:
        scores: dict[str, float] = {
            str(k): float(v) for k, v in (case.get("relevant_doc_scores") or {}).items()
        }
        ids: list[str] = [str(v) for v in (case.get("relevant_doc_ids") or [])]
        # 若没有显式 gold 但 reference_contexts 带 doc_id,以其 doc_id 作为 gold
        if not ids and not scores:
            ref_ids: list[str] = []
            for ctx in case.get("reference_contexts") or []:
                doc_id = str(ctx.get("doc_id") or "").strip()
                if doc_id and doc_id not in ref_ids:
                    ref_ids.append(doc_id)
            for doc_id in ref_ids:
                ids.append(doc_id)
                scores.setdefault(doc_id, 1.0)
        for doc_id in ids:
            scores.setdefault(doc_id, 1.0)
        for doc_id, score in (qrels.get(str(case["case_key"])) or {}).items():
            if doc_id not in ids:
                ids.append(doc_id)
            scores[doc_id] = max(scores.get(doc_id, 0.0), score)
        if ids:
            case["relevant_doc_ids"] = ids
            case["relevant_doc_scores"] = scores
        elif scores:
            case["relevant_doc_ids"] = list(scores.keys())
            case["relevant_doc_scores"] = scores


def _load_dataset_dir(path: Path) -> tuple[DatasetManifest, dict[str, Any]]:
    path = path.resolve()
    manifest_path = path / DATASET_MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise DatasetValidationError(f"缺少清单文件: {manifest_path}")
    try:
        manifest = DatasetManifest.model_validate(_parse_yaml(manifest_path))
    except ValidationError as exc:
        raise DatasetValidationError(_format_pydantic_error(str(manifest_path), exc)) from exc
    if manifest.slug != path.name:
        raise DatasetValidationError(
            f"{manifest_path}: slug={manifest.slug!r} 必须与目录名 {path.name!r} 一致"
        )

    fixture_spec = manifest.fixture
    instructions = ""
    knowledge: list[dict[str, str]] = []
    if fixture_spec is not None:
        if fixture_spec.instructions.strip():
            instructions_path = _resolve_relative_file(
                path, fixture_spec.instructions, label="fixture.instructions"
            )
            instructions = instructions_path.read_text(encoding="utf-8").strip()
            if not instructions:
                raise DatasetValidationError(f"{instructions_path} 内容为空")
        if fixture_spec.guard_marker and fixture_spec.guard_marker not in instructions:
            raise DatasetValidationError(
                f"{manifest_path}: instructions 未包含 guard_marker={fixture_spec.guard_marker!r}"
            )

        seen_titles: set[str] = set()
        for relative in fixture_spec.knowledge:
            source = _resolve_relative_file(path, relative, label="fixture.knowledge")
            for lineno, row in _read_jsonl(source, label=str(source.relative_to(path))):
                try:
                    entry = KnowledgeEntry.model_validate(row)
                except ValidationError as exc:
                    raise DatasetValidationError(
                        _format_pydantic_error(f"{source.relative_to(path)}:{lineno}", exc)
                    ) from exc
                if entry.title in seen_titles:
                    raise DatasetValidationError(
                        f"{source.relative_to(path)}:{lineno}: 知识标题重复 {entry.title!r}"
                    )
                seen_titles.add(entry.title)
                knowledge.append({"title": entry.title, "content": entry.content})

        for doc in fixture_spec.documents:
            doc_path = _resolve_relative_file(path, doc.file, label="fixture.documents")
            content = doc_path.read_text(encoding="utf-8").strip()
            if not content:
                raise DatasetValidationError(f"{doc_path} 内容为空")
            if doc.title in seen_titles:
                raise DatasetValidationError(f"{doc_path}: 文档标题与已有知识重复 {doc.title!r}")
            seen_titles.add(doc.title)
            knowledge.append({"title": doc.title, "content": content})
        if manifest.schema_version == "1.0" and not knowledge:
            raise DatasetValidationError(f"{manifest_path}: fixture 没有加载到任何知识条目")

    corpus: list[dict[str, Any]] = []
    if manifest.corpus:
        corpus_path = _resolve_relative_file(path, manifest.corpus, label="corpus")
        corpus = _load_corpus(corpus_path, str(corpus_path.relative_to(path)))
    if manifest.task == "retrieval" and not corpus:
        raise DatasetValidationError(f"{manifest_path}: task=retrieval 的 corpus 不能为空")

    cases: list[dict[str, Any]] = []
    seen_case_keys: set[str] = set()
    for relative in manifest.cases.files:
        source = _resolve_relative_file(path, relative, label="cases.files")
        for lineno, row in _read_jsonl(source, label=str(source.relative_to(path))):
            try:
                case = EvalCase.model_validate(row)
            except ValidationError as exc:
                raise DatasetValidationError(
                    _format_pydantic_error(f"{source.relative_to(path)}:{lineno}", exc)
                ) from exc
            if case.case_key in seen_case_keys:
                raise DatasetValidationError(
                    f"{source.relative_to(path)}:{lineno}: case_key 重复 {case.case_key!r}"
                )
            if manifest.schema_version == "1.0" and not case.expected_answer.strip():
                raise DatasetValidationError(
                    f"{source.relative_to(path)}:{lineno}: schema 1.0 的 expected_answer 不能为空"
                )
            seen_case_keys.add(case.case_key)
            cases.append(case.model_dump(exclude_none=True))
    if len(cases) != manifest.cases.count:
        raise DatasetValidationError(
            f"{manifest_path}: 用例数以实际文件为准 {len(cases)} 条,与 manifest.cases.count={manifest.cases.count} 不一致"
        )

    qrels: dict[str, dict[str, float]] = {}
    if manifest.qrels:
        qrels_path = _resolve_relative_file(path, manifest.qrels, label="qrels")
        if not corpus:
            raise DatasetValidationError(f"{manifest_path}: 声明 qrels 时必须提供 corpus")
        qrels = _read_qrels(
            qrels_path,
            label=str(qrels_path.relative_to(path)),
            valid_query_ids=seen_case_keys,
            valid_doc_ids={str(item["id"]) for item in corpus},
        )
    _merge_qrels_into_cases(cases, qrels)

    if manifest.task == "retrieval":
        for case_dict in cases:
            if not (case_dict.get("relevant_doc_ids") or case_dict.get("relevant_doc_scores")):
                raise DatasetValidationError(
                    f"{manifest_path}: task=retrieval 的 case {case_dict['case_key']} 需要 relevant_doc_ids 或 qrels"
                )
            if case_dict.get("judge_enabled"):
                raise DatasetValidationError(
                    f"{manifest_path}: task=retrieval 的 case {case_dict['case_key']} 必须 judge_enabled: false"
                )

    # v2 校验 gold ID 在 corpus 内存在(若有 corpus 且 case 显式给出 relevant_doc_ids/scores)
    if corpus:
        corpus_ids = {str(item["id"]) for item in corpus}
        for case_dict in cases:
            for doc_id in list(case_dict.get("relevant_doc_ids") or []) + list(
                (case_dict.get("relevant_doc_scores") or {}).keys()
            ):
                if doc_id not in corpus_ids:
                    raise DatasetValidationError(
                        f"{manifest_path}: case {case_dict['case_key']} 的 relevant doc_id={doc_id!r} 不在 corpus 中"
                    )
            for ctx in case_dict.get("reference_contexts") or []:
                doc_id = str(ctx.get("doc_id") or "").strip()
                if doc_id and doc_id not in corpus_ids:
                    raise DatasetValidationError(
                        f"{manifest_path}: case {case_dict['case_key']} 的 reference_context doc_id={doc_id!r} 不在 corpus 中"
                    )

    fixture: dict[str, Any] = {
        "instructions": instructions,
        "knowledge": knowledge,
        "description": fixture_spec.description if fixture_spec is not None else "",
    }
    if fixture_spec is not None and fixture_spec.guard_marker:
        fixture["guard_marker"] = fixture_spec.guard_marker

    k_values = sorted(set(manifest.retrieval.k_values) | {manifest.retrieval.pass_k})
    payload: dict[str, Any] = {
        "slug": manifest.slug,
        "name": manifest.name,
        "description": manifest.description,
        "version": manifest.version,
        "schema_version": manifest.schema_version,
        "status": manifest.status,
        "builtin": manifest.builtin,
        "language": manifest.language,
        "license": manifest.license,
        "owner": manifest.owner,
        "task": manifest.task,
        "retrieval": {"k_values": k_values, "pass_k": manifest.retrieval.pass_k},
        "fixture": fixture,
        "corpus": corpus,
        "cases": cases,
    }
    return manifest, payload


def load_dataset_dir(dataset_dir: str | Path) -> dict[str, Any]:
    """加载并校验单个数据集目录,返回规范化 payload."""
    _, payload = _load_dataset_dir(Path(dataset_dir))
    return payload


# 【RAG-65】从 eval_datasets/ 独立目录加载并严格校验评测数据集
#
# 【执行流程】定位数据集根目录(settings/EVAL_DATASETS_DIR 覆盖 → 工作目录与源码树向上查找 eval_datasets)
# → 扫描各数据集目录的 dataset.yaml(内置集只允许一个 builtin:true) → 解析 manifest(Pydantic 严格校验字段、
# 版本与日期) → 读取 instructions/knowledge JSONL/documents、corpus.jsonl、qrels.tsv
# → 校验路径不越界、标题/doc_id/query-id/case_key 唯一与引用一致 → 返回规范化 payload.
def load_builtin_dataset(root: str | Path | None = None) -> dict[str, Any]:
    """加载唯一标记 builtin: true 的数据集(兼容旧调用)."""
    base = datasets_root(root)
    builtin_dirs: list[Path] = []
    for dataset_dir in _find_dataset_dirs(base):
        manifest_path = dataset_dir / DATASET_MANIFEST_FILENAME
        raw = _parse_yaml(manifest_path)
        if raw.get("builtin") is True:
            builtin_dirs.append(dataset_dir)
    if len(builtin_dirs) != 1:
        names = [item.name for item in builtin_dirs]
        raise DatasetValidationError(
            f"{base} 需要且只能有一个 builtin: true 的数据集,实际找到 {len(builtin_dirs)} 个: {names}"
        )
    _, payload = _load_dataset_dir(builtin_dirs[0])
    return payload


def load_datasets(root: str | Path | None = None, *, skip_invalid: bool = False) -> list[dict[str, Any]]:
    """加载根目录下所有数据集(内置 + 外部),用于管理端自动同步."""
    base = datasets_root(root)
    payloads: list[dict[str, Any]] = []
    for dataset_dir in _find_dataset_dirs(base):
        try:
            _, payload = _load_dataset_dir(dataset_dir)
        except DatasetValidationError as exc:
            if not skip_invalid:
                raise
            logger.warning("跳过非法评测数据集 %s: %s", dataset_dir.name, exc)
            continue
        payloads.append(payload)
    return payloads


def validate_all_datasets(root: str | Path | None = None) -> list[dict[str, Any]]:
    """校验根目录下所有数据集目录,返回每个数据集的摘要(供 CLI/CI 使用)."""
    base = datasets_root(root)
    summaries: list[dict[str, Any]] = []
    for dataset_dir in _find_dataset_dirs(base):
        manifest, payload = _load_dataset_dir(dataset_dir)
        categories: dict[str, int] = {}
        for case in payload["cases"]:
            cat = str(case["category"])
            categories[cat] = categories.get(cat, 0) + 1
        summaries.append(
            {
                "path": str(dataset_dir),
                "slug": manifest.slug,
                "version": manifest.version,
                "schema_version": manifest.schema_version,
                "task": manifest.task,
                "status": manifest.status,
                "builtin": manifest.builtin,
                "cases": len(payload["cases"]),
                "knowledge": len(payload["fixture"]["knowledge"]),
                "corpus": len(payload["corpus"]),
                "categories": categories,
            }
        )
    return summaries


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 agent-server 独立维护的评测数据集目录")
    parser.add_argument("--datasets-dir", default=None, help="数据集根目录(默认自动定位 eval_datasets/)")
    parser.add_argument("--list-builtin", action="store_true", help="额外加载内置数据集并输出 slug/version")
    args = parser.parse_args(argv)
    try:
        summaries = validate_all_datasets(args.datasets_dir)
        if args.list_builtin:
            payload = load_builtin_dataset(args.datasets_dir)
            print(
                f"builtin slug={payload['slug']} version={payload['version']} "
                f"cases={len(payload['cases'])}"
            )
    except DatasetValidationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    for item in summaries:
        print(
            f"OK slug={item['slug']} version={item['version']} schema={item['schema_version']} "
            f"task={item['task']} status={item['status']} builtin={item['builtin']} "
            f"cases={item['cases']} knowledge={item['knowledge']} corpus={item['corpus']} "
            f"categories={item['categories']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
