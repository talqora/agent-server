"""评测数据集加载与校验:从 `apps/rag-server/eval_datasets/` 读取独立维护的数据资产.

设计参考(docs/评测/14):
- Inspect AI / Inspect Evals:数据与任务代码分离,JSONL 数据集 + 任务元数据 + 版本/README;
- OpenAI Evals:YAML 定义配置、数据 JSONL 分离,注册表指向数据文件;
- promptfoo:外部 file:// 测试文件(YAML/JSON/JSONL)与运行配置分离;
- Anthropic《Demystifying evals for AI agents》:task/trial/grader 分层、回归 vs 能力集、可读 transcript;
- Harbor / SWE-bench / BFCL:每个基准自包含目录、稳定 ID、按类别/分片组织文件、schema 校验。

本模块只负责读取、路径安全校验、Pydantic 严格校验与规范化输出(与旧 builtin payload 结构兼容);
运行时数据仍由 EvalService 按 seed_hash 快照到数据库,历史运行不受数据文件后续修改影响.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

DATASET_MANIFEST_FILENAME = "dataset.yaml"
SUPPORTED_SCHEMA_VERSIONS = frozenset({"1.0"})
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


class DatasetValidationError(ValueError):
    """数据集目录/文件不符合规范时抛出,信息包含具体文件与字段."""



class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FixtureDocumentSpec(_StrictModel):
    title: str = Field(min_length=1)
    file: str = Field(min_length=1)


class FixtureSpec(_StrictModel):
    description: str = Field(min_length=1)
    instructions: str = Field(min_length=1)
    guard_marker: str | None = None
    knowledge: list[str] = Field(min_length=1)
    documents: list[FixtureDocumentSpec] = Field(default_factory=list)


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
    fixture: FixtureSpec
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


class KnowledgeEntry(_StrictModel):
    title: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1)


class ChatTurn(_StrictModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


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
    case_key: str = Field(min_length=2, max_length=64, pattern=r"^[A-Z][A-Z0-9_-]*$")
    name: str = Field(min_length=1, max_length=160)
    category: Literal["retrieval", "grounding", "unknown", "instruction", "multi_turn", "safety"]
    difficulty: Literal["easy", "medium", "hard"]
    question: str = Field(min_length=1)
    history: list[ChatTurn] = Field(default_factory=list)
    expected_answer: str = Field(min_length=1)
    checks: list[EvalCheck] = Field(default_factory=list)
    retrieval_keywords: list[list[str]] = Field(default_factory=list)
    judge_enabled: bool = True
    weight: float = Field(default=1.0, gt=0)

    @field_validator("retrieval_keywords")
    @classmethod
    def _check_retrieval_keywords(cls, value: list[list[str]]) -> list[list[str]]:
        for group in value:
            if not group or any(not item.strip() for item in group):
                raise ValueError("retrieval_keywords 每组必须是非空字符串列表")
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


def _load_dataset_dir(path: Path) -> tuple[DatasetManifest, dict[str, Any]]:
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
    instructions_path = _resolve_relative_file(
        path, fixture_spec.instructions, label="fixture.instructions"
    )
    instructions = instructions_path.read_text(encoding="utf-8").strip()
    if not instructions:
        raise DatasetValidationError(f"{instructions_path} 内容为空")
    if fixture_spec.guard_marker and fixture_spec.guard_marker not in instructions:
        raise DatasetValidationError(
            f"{instructions_path} 未包含 manifest 声明的 guard_marker={fixture_spec.guard_marker!r}"
        )

    knowledge: list[dict[str, str]] = []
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
    if not knowledge:
        raise DatasetValidationError(f"{manifest_path}: fixture 没有加载到任何知识条目")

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
            seen_case_keys.add(case.case_key)
            cases.append(case.model_dump(exclude_none=True))
    if len(cases) != manifest.cases.count:
        raise DatasetValidationError(
            f"{manifest_path}: 用例数以实际文件为准 {len(cases)} 条,与 manifest.cases.count={manifest.cases.count} 不一致"
        )

    fixture: dict[str, Any] = {
        "instructions": instructions,
        "knowledge": knowledge,
        "description": fixture_spec.description,
    }
    if fixture_spec.guard_marker:
        fixture["guard_marker"] = fixture_spec.guard_marker
    payload: dict[str, Any] = {
        "slug": manifest.slug,
        "name": manifest.name,
        "description": manifest.description,
        "version": manifest.version,
        "fixture": fixture,
        "cases": cases,
    }
    return manifest, payload


def load_dataset_dir(dataset_dir: str | Path) -> dict[str, Any]:
    """加载并校验单个数据集目录,返回与旧 builtin payload 兼容的字典."""
    _, payload = _load_dataset_dir(Path(dataset_dir))
    return payload


# 【RAG-65】从 eval_datasets/ 独立目录加载并严格校验内置评测数据集
#
# 【执行流程】定位数据集根目录(settings/EVAL_DATASETS_DIR 覆盖 → 工作目录与源码树向上查找 eval_datasets)
# → 扫描各数据集目录的 dataset.yaml(builtin: true 必须唯一) → 解析 manifest(Pydantic 严格校验字段、
# 版本与日期) → 读取 instructions/knowledge JSONL/documents 文本并校验路径不越界、标题与 case_key 全局唯一
# → 读取各类别 JSONL 用例并校验 checks DSL/正则/数量与 manifest 声明一致 → 返回与旧 payload 同结构的字典.
def load_builtin_dataset(root: str | Path | None = None) -> dict[str, Any]:
    """加载唯一标记 builtin: true 的数据集(供 EvalService 幂等 seed 使用)."""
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
                "status": manifest.status,
                "builtin": manifest.builtin,
                "cases": len(payload["cases"]),
                "knowledge": len(payload["fixture"]["knowledge"]),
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
            f"OK slug={item['slug']} version={item['version']} status={item['status']} "
            f"builtin={item['builtin']} cases={item['cases']} knowledge={item['knowledge']} "
            f"categories={item['categories']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
