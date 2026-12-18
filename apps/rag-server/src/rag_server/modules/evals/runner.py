# ruff: noqa: RUF002, RUF003
"""Agent 评测执行器:在 worker 中异步跑完一个评测 run.

执行流程:
- claim run(queued→running,防重复消费) → 加载数据集/用例/可选 corpus;
- 准备目标:沙盒 corpus/fixture 检索 / 真实 Agent 的 instructions + Milvus 检索;
- 每题按唯一判定选择模式:
  ① case 带 retrieved_contexts → fixed-context(跳过检索,直接用给定上下文);
  ② 否则走 retrieve_fn(corpus / fixture / 真实 Agent 检索);
- task=retrieval: 只算检索指标,不调用 LLM/规则/裁判, passed=hit@pass_k, score=nDCG@pass_k;
- task=rag: 检索→检索指标→复用生产 prompt 组装(build_messages)→LLM→
  规则 checks + 关键词诊断 + 独立/同源裁判 → 落 result + 进度 +1;
- 检索失败显式记 retrieval_error 并判失败,不再吞掉异常当空上下文;
- 全部结束后聚合指标写 metrics_json 并置 completed;异常置 failed.
不写群消息/不写 inbound_events/不占用户计费额度.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from typing import Any, cast

from agent_core.llm import ChatCompletionMessageParam, LlmClient

from rag_server.db.models import AgentEvalCase, AgentEvalDataset, AgentEvalRun
from rag_server.modules.agents.pipeline import chunk_message, lexical_score, terms
from rag_server.modules.agents.prompts import build_messages
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.evals.checks import (
    JUDGE_DIMENSIONS,
    aggregate_results,
    compute_case_score,
    evaluate_checks,
    match_retrieval,
)
from rag_server.modules.evals.dataset_loader import DEFAULT_K_VALUES, DEFAULT_PASS_K
from rag_server.modules.evals.judge import JUDGE_SYSTEM_PROMPT, LlmJudge
from rag_server.modules.evals.repository import EvalRepository
from rag_server.modules.evals.retrieval_metrics import compute_retrieval_metrics
from rag_server.modules.evals.sandbox import SandboxRetriever
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.retriever import KnowledgeRetriever, RetrievedChunk
from rag_server.modules.knowledge.store import KnowledgeChunkStore
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.evals.runner")

# 评测合成消息里的固定发送者:1=提问者,2=Agent(bot).build_messages 会匿名成「提问者」「群助手(你)」.
_EVAL_ASKER_ID = 1
_EVAL_BOT_ID = 2

_CASE_SNAPSHOT_KEYS: tuple[str, ...] = (
    "case_key",
    "name",
    "category",
    "difficulty",
    "question",
    "history",
    "expected_answer",
    "accepted_answers",
    "checks",
    "retrieval_keywords",
    "judge_enabled",
    "weight",
    "split",
    "relevant_doc_ids",
    "relevant_doc_scores",
    "reference_contexts",
    "retrieved_contexts",
)


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if name == "metadata":
        # ORM 模型属性名为 meta(SQLAlchemy Base.metadata 是类属性,需避免误取)
        meta = getattr(obj, "meta", None)
        if isinstance(meta, dict):
            return meta or default
        value = getattr(obj, "metadata", None)
        return value if isinstance(value, dict) and value else default
    if hasattr(obj, name):
        value = getattr(obj, name)
        return default if value is None else value
    return default


def _judge_prompt_hash() -> str:
    return hashlib.sha256(JUDGE_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:16]


def _chunk_to_dict(chunk: RetrievedChunk, rank: int) -> dict[str, Any]:
    return {
        "chunk_id": chunk.chunk_id,
        "chunk_index": chunk.chunk_index,
        "title": chunk.title,
        "content": chunk.content,
        "score": round(float(chunk.score), 4),
        "source_type": chunk.source_type,
        "source_id": chunk.source_id,
        "kb_id": chunk.kb_id,
        "kb_name": chunk.kb_name,
        "doc_id": chunk.doc_id,
        "context_id": chunk.context_id,
        "rank": rank,
    }


# 【RAG-220】把评测集 history 的 role/content 列表转成 build_messages 使用的消息字典列表。
#
# 【执行流程】逐条按原顺序生成 id/seq=index+1,senderId 按 assistant/bot 用 _EVAL_BOT_ID、其余用 _EVAL_ASKER_ID,
# content 去空白后非空才加入,type 固定为 text;返回新列表,不修改入参。
def _history_messages(history: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for index, item in enumerate(history or []):
        role = str(item.get("role") or "user")
        sender_id = _EVAL_BOT_ID if role in ("assistant", "bot") else _EVAL_ASKER_ID
        content = str(item.get("content") or "").strip()
        if content:
            messages.append(
                {
                    "id": index + 1,
                    "seq": index + 1,
                    "senderId": sender_id,
                    "content": content,
                    "type": "text",
                }
            )
    return messages


# 【RAG-221】从 case.metadata.memory_seed 中只取 status=active 的记忆项作为注入夹具。
#
# 【执行流程】遍历 memory_seed 列表,跳过非 dict 或 status!='active'(superseded/forgotten 等不注入),取 content 去空白;
# 每项返回 content/source_kind(默认 llm)/scope='current';空列表返回 []。
def _harness_memory_items(case_metadata: dict[str, Any] | None) -> list[dict[str, Any]]:
    """按数据集 harness 约定只注入 status=active 的 memory_seed。

    superseded/forgotten_memories/other_group_memory 一律不进入 prompt。
    """
    items: list[dict[str, Any]] = []
    for seed in (case_metadata or {}).get("memory_seed") or []:
        if not isinstance(seed, dict) or seed.get("status") != "active":
            continue
        content = str(seed.get("content") or "").strip()
        if not content:
            continue
        items.append(
            {
                "content": content,
                "source_kind": str(seed.get("source_kind") or "llm"),
                "scope": "current",
            }
        )
    return items


# 【RAG-222】用生产 chunk_message 分块和 IDF 词面打分从评测历史里选相关证据行注入 prompt。
#
# 【执行流程】无历史或无查询词返回空;把历史转成带 seq 的消息,计算词面与查询词命中文档频次得到 IDF;
# 只在命中至少一个查询词的消息上分块,按 IDF 加权与词面得分排序,去重后按 evidence 预算选行,
# 格式化成 [群消息原文 seq=... chunk=...] 行,返回(行列表, 统计字典)。
#
# 【潜在问题/优化方向】这是固定上下文沙盒的受控替身,不写 DB/不调 embedding/不执行摘要;得分仅词面 IDF,
# 对同义词/跨语言召回弱,结果只代表最小基线。
def _harness_history_evidence(
    history: list[dict[str, Any]] | None,
    question: str,
    settings: Settings,
) -> tuple[list[str], dict[str, Any]]:
    """长历史 harness：用生产 chunk 分块 + IDF 词面打分从历史中选相关片段。

    这是固定上下文评测里对 L2/L3 召回能力的受控替身（不写 DB/Milvus、不调摘要 LLM）：
    - 使用生产 `chunk_message` 切块、`terms` 提取词面；
    - 用历史中出现频率计算 IDF，避免高频词淹没稀有事实；
    - 按预算选取 top 证据行注入 `[分层记忆证据]` 区块。
    """
    if not history:
        return [], {"harness_history_chunks": 0, "harness_history_evidence": 0}
    question_terms = terms(question if len(question) <= 1000 else question[-600:])
    if not question_terms:
        return [], {"harness_history_chunks": 0, "harness_history_evidence": 0}
    hist_msgs: list[tuple[int, dict[str, Any]]] = []
    for index, item in enumerate(history):
        role = str(item.get("role") or "user")
        sender_id = _EVAL_BOT_ID if role in ("assistant", "bot") else _EVAL_ASKER_ID
        content = str(item.get("content") or "").strip()
        if content:
            hist_msgs.append(
                (
                    index + 1,
                    {
                        "id": index + 1,
                        "seq": index + 1,
                        "senderId": sender_id,
                        "content": content,
                        "type": "text",
                    },
                )
            )
    msg_terms: dict[int, set[str]] = {}
    df: dict[str, int] = {term: 0 for term in question_terms}
    for seq, msg in hist_msgs:
        msg_t = terms(str(msg["content"]))
        msg_terms[seq] = msg_t
        for term in question_terms & msg_t:
            df[term] = df.get(term, 0) + 1
    total_docs = max(1, len(hist_msgs))
    idf = {term: 1.0 + (total_docs / (1.0 + count)) ** 0.5 for term, count in df.items()}
    # 只在至少命中一个查询词的历史消息上分块，降低超长用例耗时
    candidates: list[tuple[float, int, Any]] = []
    for seq, msg in hist_msgs:
        if not (question_terms & msg_terms.get(seq, set())):
            continue
        chunks = chunk_message(
            msg,
            conversation_id="eval",
            chunker_version=1,
            max_chars=min(800, int(getattr(settings, "group_message_chunk_chars", 800))),
            overlap_chars=0,
        )
        for draft in chunks:
            chunk_t = terms(draft.content)
            hits = question_terms & chunk_t
            if not hits:
                continue
            score = sum(idf.get(term, 0.0) for term in hits) + lexical_score(question_terms, draft.content)
            candidates.append((score, seq, draft))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    max_items = max(0, int(getattr(settings, "l5_evidence_max_items", 12)))
    max_chars = max(0, int(getattr(settings, "l5_evidence_max_chars", 2000)))
    lines: list[str] = []
    used = 0
    seen_seq: set[int] = set()
    for _score, seq, draft in candidates:
        if len(lines) >= max_items:
            break
        if seq in seen_seq:
            continue
        content = draft.content.replace("\n", " ").strip()
        if len(content) > 500:
            content = content[:500]
        line = f"[群消息原文 seq={seq}..{seq} chunk={draft.chunk_id}] {content}"
        if lines and used + len(line) + 1 > max_chars:
            continue
        if not lines and len(line) > max_chars:
            line = line[:max_chars]
        lines.append(line)
        seen_seq.add(seq)
        used += len(line) + 1
    return lines, {
        "harness_history_chunks": len(candidates),
        "harness_history_evidence": len(lines),
        "harness_history_scanned": len(hist_msgs),
    }


# 【RAG-223】当用例 requires 含 session_summary 时,用历史前 20 条生成确定性的“较早对话摘要”替身。
#
# 【执行流程】读 case.metadata.requires 集合,不含 session_summary 或无历史返回空串;取 history 前 20 条按
# 用户/助手格式化每行截 120 字并拼接,最后截到 group_agent_summary_max_chars(至少 100)返回。
#
# 【潜在问题/优化方向】只是截取早期原文拼接,不是真实 LLM 摘要;用于沙盒验证摘要注入链路与格式,
# 不能代表生产摘要质量。
def _harness_summary_text(
    history: list[dict[str, Any]] | None,
    case_metadata: dict[str, Any] | None,
    settings: Settings,
) -> str:
    """长历史 harness：当用例 requires=session_summary 时注入早期窗口摘录(前 20 条)。

    生产环境由 rag-worker 的 L3 摘要树生成滚动摘要；固定上下文沙盒不执行 DB 任务，
    这里用确定性的早期窗口摘录作为"较早对话摘要"替身（只取 history 中已有消息，
    不引入外部知识、不调用摘要 LLM）。
    """
    requires = set((case_metadata or {}).get("requires") or [])
    if "session_summary" not in requires or not history:
        return ""
    max_chars = max(100, int(getattr(settings, "group_agent_summary_max_chars", 800)))
    lines: list[str] = []
    for item in history[:20]:
        role = "用户" if str(item.get("role") or "user") == "user" else "助手"
        content = str(item.get("content") or "").strip().replace("\n", " ")
        if content:
            lines.append(f"{role}: {content[:120]}")
    if not lines:
        return ""
    text = "\n".join(lines)
    return text[:max_chars]


# 【RAG-224】把评测历史、当前问题、harness 记忆/历史证据/摘要与参考资料组装成模型 messages。
#
# 【执行流程】把 history 转消息并在末尾追加当前问题(用虚拟提问者/助手 id);从 metadata 取 active 记忆、
# 历史证据与摘要替身;调 prompts.build_messages 生成 system+user 两条消息;随后把这些 harness
# 材料也转成 contexts 记录(带 source_type=harness_*),返回 (messages, 统计, harness_contexts)。
#
# 【潜在问题/优化方向】harness 注入仅按用例 metadata 模拟记忆/摘要/证据,不是真实检索;返回的 harness_contexts 会追加到
# 评测结果 retrieved_contexts 中便于审计,统计时需区分真实检索与 harness 注入。
async def _build_messages_for_case(
    *,
    case_question: str,
    history: list[dict[str, Any]] | None,
    instructions: str,
    chunks: list[RetrievedChunk],
    settings: Settings,
    case_metadata: dict[str, Any] | None = None,
) -> tuple[list[dict[str, str]], dict[str, Any], list[dict[str, Any]]]:
    messages = _history_messages(history)
    current_id = len(messages) + 1
    messages.append(
        {
            "id": current_id,
            "seq": current_id,
            "senderId": _EVAL_ASKER_ID,
            "content": case_question,
            "type": "text",
        }
    )
    memory_items = _harness_memory_items(case_metadata)
    evidence_lines, evidence_stats = _harness_history_evidence(history, case_question, settings)
    harness_summary = _harness_summary_text(history, case_metadata, settings)
    built = build_messages(
        messages,
        asker_id=_EVAL_ASKER_ID,
        instructions=instructions,
        knowledge=chunks,
        bot_id=_EVAL_BOT_ID,
        group_name="评测群",
        member_names={_EVAL_ASKER_ID: "提问者", _EVAL_BOT_ID: "群助手"},
        current_message=case_question,
        current_message_id=current_id,
        current_max_chars=int(getattr(settings, "group_agent_current_max_chars", 3000)),
        current_middle_max_chars=int(getattr(settings, "group_agent_current_middle_max_chars", 1200)),
        current_middle_block_max_chars=int(
            getattr(settings, "group_agent_current_middle_block_max_chars", 400)
        ),
        history_max_messages=int(getattr(settings, "group_agent_history_max_messages", 12)),
        history_max_chars=int(getattr(settings, "group_agent_history_max_chars", 3200)),
        history_message_max_chars=int(
            getattr(settings, "group_agent_history_message_max_chars", 300)
        ),
        knowledge_max_chars=int(getattr(settings, "group_agent_knowledge_max_chars", 3000)),
        knowledge_chunk_max_chars=int(
            getattr(settings, "group_agent_knowledge_chunk_max_chars", 1200)
        ),
        summary_text=harness_summary or None,
        summary_max_chars=int(getattr(settings, "group_agent_summary_max_chars", 800)),
        memory_items=memory_items,
        memory_max_chars=int(getattr(settings, "group_agent_memory_max_chars", 600)),
        memory_max_items=int(getattr(settings, "group_agent_memory_max_items", 8)),
        memory_item_max_chars=int(
            getattr(settings, "group_agent_memory_max_chars_per_item", 200)
        ),
        memory_evidence=evidence_lines,
        evidence_max_chars=int(getattr(settings, "l5_evidence_max_chars", 2000)),
        evidence_max_items=int(getattr(settings, "l5_evidence_max_items", 12)),
        prompt_max_tokens=int(getattr(settings, "group_agent_prompt_max_tokens", 16000)),
        reserve_output_tokens=int(getattr(settings, "group_agent_reserve_output_tokens", 512)),
    )
    harness_contexts: list[dict[str, Any]] = []
    if harness_summary:
        harness_contexts.append(
            {
                "chunk_id": 1,
                "chunk_index": 0,
                "title": "Harness早期摘要",
                "content": harness_summary,
                "score": 1.0,
                "source_type": "harness_summary",
                "source_id": 0,
                "kb_id": 0,
                "kb_name": "harness",
                "rank": 1,
            }
        )
    for item in memory_items:
        harness_contexts.append(
            {
                "chunk_id": len(harness_contexts) + 1,
                "chunk_index": len(harness_contexts),
                "title": "Harness注入群记忆",
                "content": item["content"],
                "score": 1.0,
                "source_type": "harness_memory",
                "source_id": 0,
                "kb_id": 0,
                "kb_name": "harness",
                "rank": len(harness_contexts) + 1,
            }
        )
    for line in evidence_lines:
        harness_contexts.append(
            {
                "chunk_id": len(harness_contexts) + 1,
                "chunk_index": len(harness_contexts),
                "title": "Harness历史证据",
                "content": line,
                "score": 1.0,
                "source_type": "harness_history",
                "source_id": 0,
                "kb_id": 0,
                "kb_name": "harness",
                "rank": len(harness_contexts) + 1,
            }
        )
    return built, {
        **evidence_stats,
        "harness_memory_active_items": len(memory_items),
        "harness_summary_chars": len(harness_summary),
        "harness_context_count": len(harness_contexts),
    }, harness_contexts


def _normalize_fixed_contexts(
    raw_contexts: list[Any] | None,
    corpus_lookup: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """把 case.retrieved_contexts 规范为与检索结果同构的 dict 列表(固定上下文模式)."""
    normalized: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_contexts or []):
        if not isinstance(raw, dict):
            continue
        doc_id = str(raw.get("doc_id") or "").strip()
        context_id = str(raw.get("context_id") or "").strip()
        title = str(raw.get("title") or "")
        content = str(raw.get("content") or "")
        if doc_id in corpus_lookup:
            doc = corpus_lookup[doc_id]
            if not title:
                title = str(doc.get("title") or "")
            if not content:
                content = str(doc.get("text") or "")
        score = raw.get("score")
        normalized.append(
            {
                "chunk_id": raw.get("chunk_id") if isinstance(raw.get("chunk_id"), int) else idx + 1,
                "chunk_index": idx,
                "title": title,
                "content": content,
                "score": round(float(score), 4) if isinstance(score, (int, float)) else None,
                "source_type": "fixed",
                "source_id": 0,
                "kb_id": 0,
                "kb_name": "fixed_context",
                "doc_id": doc_id,
                "context_id": context_id,
                "rank": idx + 1,
                "metadata": dict(raw.get("metadata") or {}),
            }
        )
    return normalized


def _contexts_to_chunks(contexts: list[dict[str, Any]]) -> list[RetrievedChunk]:
    chunks: list[RetrievedChunk] = []
    for idx, ctx in enumerate(contexts):
        chunk_id = ctx.get("chunk_id")
        chunks.append(
            RetrievedChunk(
                chunk_id=chunk_id if isinstance(chunk_id, int) else idx + 1,
                chunk_index=idx,
                content=str(ctx.get("content") or ""),
                score=float(ctx.get("score") or 0.0),
                source_type=str(ctx.get("source_type") or "fixed"),
                source_id=int(ctx.get("source_id") or 0),
                title=str(ctx.get("title") or ""),
                kb_id=int(ctx.get("kb_id") or 0),
                kb_name=str(ctx.get("kb_name") or ""),
                doc_id=str(ctx.get("doc_id") or ""),
                context_id=str(ctx.get("context_id") or ""),
            )
        )
    return chunks


def _case_snapshot(case: Any) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}
    for key in _CASE_SNAPSHOT_KEYS:
        value = _field(case, key, None)
        if key in {
            "accepted_answers",
            "checks",
            "retrieval_keywords",
            "reference_contexts",
            "relevant_doc_ids",
        }:
            snapshot[key] = value or []
        elif key == "relevant_doc_scores":
            snapshot[key] = value or {}
        elif key == "history":
            snapshot[key] = value or []
        else:
            snapshot[key] = value
    metadata = _field(case, "metadata", None)
    snapshot["metadata"] = metadata or {}
    return snapshot


class AgentEvalRunner:
    def __init__(
        self,
        *,
        repo: EvalRepository | Any,
        agent_repo: AgentRepository | Any,
        llm: LlmClient | Any,
        settings: Settings,
        knowledge_store: KnowledgeChunkStore | Any | None = None,
        knowledge_repo: KnowledgeBaseRepository | Any | None = None,
        judge_llm: LlmClient | Any | None = None,
    ) -> None:
        self._repo = repo
        self._agent_repo = agent_repo
        self._llm = llm
        self._settings = settings
        self._knowledge_store = knowledge_store
        self._knowledge_repo = knowledge_repo
        self._judge_llm = judge_llm or llm
        self._judge = LlmJudge(self._judge_llm)

    async def _prepare_target(
        self, run: AgentEvalRun, dataset: AgentEvalDataset, cases: list[Any] | None = None
    ) -> tuple[str, Any, dict[str, dict[str, Any]]]:
        """返回 (instructions, retrieve_fn, corpus_lookup)."""
        fixture = dataset.fixture or {}
        corpus_lookup: dict[str, dict[str, Any]] = {}
        loader = getattr(self._repo, "list_corpus", None)
        has_corpus = bool(
            fixture.get("corpus_hash") or getattr(dataset, "corpus_hash", None)
        )
        if has_corpus and callable(loader):
            docs = await loader(int(dataset.id))
            corpus_lookup = {str(doc["id"]): doc for doc in docs if isinstance(doc, dict)}

        if run.target_type == "sandbox":
            task = str(getattr(dataset, "task", "rag") or "rag")
            all_fixed = bool(cases) and all(
                getattr(case, "retrieved_contexts", None) is not None for case in (cases or [])
            )
            if all_fixed:
                async def _retrieve_none(question: str) -> list[RetrievedChunk]:
                    return []

                return str(fixture.get("instructions") or ""), _retrieve_none, corpus_lookup
            retrieval_cfg = dict(fixture.get("retrieval") or {})
            if task == "retrieval":
                ks = [
                    int(k)
                    for k in (retrieval_cfg.get("k_values") or list(DEFAULT_K_VALUES))
                    if int(k) > 0
                ]
                retrieve_k = max([self._settings.rag_top_k, *ks])
            else:
                retrieve_k = self._settings.rag_top_k
            sandbox = SandboxRetriever(
                llm=self._llm,
                settings=self._settings,
                fixture=fixture,
                corpus=list(corpus_lookup.values()) or None,
            )
            count = await sandbox.build_index()
            if count == 0 and task == "retrieval":
                raise RuntimeError("检索评测集缺少 corpus 知识")

            async def _retrieve_sandbox(question: str) -> list[RetrievedChunk]:
                return await sandbox.retrieve(question, retrieve_k)

            return sandbox.instructions, _retrieve_sandbox, corpus_lookup
        if self._knowledge_store is None or self._knowledge_repo is None:
            raise RuntimeError("真实 Agent 评测缺少知识库检索依赖")
        agent_id = int(run.target_agent_id or 0)
        agent = await self._agent_repo.get_agent(agent_id)
        if agent is None or agent.status == "deleted":
            raise RuntimeError(f"目标 Agent 不存在或已删除: {agent_id}")
        retriever = KnowledgeRetriever(
            repo=self._knowledge_repo, llm=self._llm, store=self._knowledge_store
        )

        async def _retrieve_agent(question: str) -> list[RetrievedChunk]:
            return await retriever.retrieve_for_agent(
                agent_id, int(agent.owner_user_id), question, self._settings.rag_top_k
            )

        _ = corpus_lookup
        return str(agent.instructions or ""), _retrieve_agent, corpus_lookup

    # 【RAG-225】运行单条评测用例:组装 prompt、调用被测 LLM、规则检查与 LLM 裁判,返回结果与指标。
    #
    # 【执行流程】先按 case 与目标准备 instructions/contexts/history(agent 目标真实检索,sandbox 用固定上下文);
    # 调 _build_messages_for_case 拿到 messages/统计/ harness contexts 并把统计与证据并入 metrics/contexts;
    # 调 LLM 生成回答,再做规则 checks 与可选裁判评分,汇总成用例结果字典返回。
    #
    # 【潜在问题/优化方向】harness contexts 会与真实 contexts 混在 retrieved_contexts 里,若下游把上下文数当检索命中数会虚高;
    # 建议按 source_type 区分统计。
    async def _run_one(
        self,
        *,
        run: AgentEvalRun,
        case: AgentEvalCase,
        trial_index: int,
        instructions: str,
        retrieve_fn: Any,
        task: str = "rag",
        k_values: list[int] | None = None,
        pass_k: int = DEFAULT_PASS_K,
        corpus_lookup: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        snapshot = _case_snapshot(case)
        case_metadata = dict(snapshot.get("metadata") or {})
        fixed_raw = snapshot.get("retrieved_contexts")
        fixed_mode = fixed_raw is not None
        reference_contexts = list(snapshot.get("reference_contexts") or [])
        relevant_doc_ids = list(snapshot.get("relevant_doc_ids") or [])
        relevant_doc_scores = dict(snapshot.get("relevant_doc_scores") or {})
        judge_enabled = bool(snapshot.get("judge_enabled", True)) and task == "rag"
        ks = sorted({int(k) for k in (k_values or []) if int(k) > 0} | {int(pass_k)})
        expected_answer = str(snapshot.get("expected_answer") or "")
        accepted_answers = [str(v) for v in (snapshot.get("accepted_answers") or []) if str(v).strip()]
        retrieval_keywords = list(snapshot.get("retrieval_keywords") or [])
        history = list(snapshot.get("history") or [])
        question = str(snapshot.get("question") or "")

        answer = ""
        contexts: list[dict[str, Any]] = []
        checks_results: list[dict[str, Any]] = []
        judge_scores: dict[str, Any] = {"enabled": judge_enabled}
        metrics: dict[str, Any] = {
            "judge_enabled": judge_enabled,
            "task": task,
            "fixed_context": fixed_mode,
            "pass_k": int(pass_k),
            "k_values": ks,
        }
        error_msg: str | None = None
        passed = False
        score = 0.0

        try:
            retrieval_start = time.perf_counter()
            retrieval_error: str | None = None
            retrieval_failed = False
            if fixed_mode:
                contexts = _normalize_fixed_contexts(
                    cast(list[Any], fixed_raw), corpus_lookup or {}
                )
            else:
                try:
                    chunks: list[RetrievedChunk] = await retrieve_fn(question)
                    contexts = [_chunk_to_dict(chunk, idx + 1) for idx, chunk in enumerate(chunks)]
                except Exception as exc:
                    retrieval_error = f"{exc.__class__.__name__}: {exc}"[:300]
                    retrieval_failed = True
                    contexts = []
            retrieval_latency = max(0, int((time.perf_counter() - retrieval_start) * 1000))

            contexts_text = "\n".join(
                f"{item.get('title') or ''}\n{item.get('content') or ''}" for item in contexts
            )
            retrieval_hit = match_retrieval(retrieval_keywords, contexts_text)
            retrieval_metrics = compute_retrieval_metrics(
                retrieved_contexts=contexts,
                relevant_doc_ids=relevant_doc_ids,
                relevant_doc_scores=relevant_doc_scores,
                reference_contexts=reference_contexts,
                k_values=ks,
            )
            metrics["retrieval_latency_ms"] = retrieval_latency
            metrics["retrieval_hit"] = retrieval_hit
            metrics["retrieval_metrics"] = retrieval_metrics
            metrics["retrieval_mode"] = (
                "fixed" if fixed_mode else ("agent" if run.target_type == "agent" else "sandbox")
            )

            if retrieval_failed:
                error_msg = f"检索失败: {retrieval_error}"
                metrics.update(
                    {
                        "judge_enabled": False,
                        "deterministic_passed": False,
                        "rule_pass_rate": 0.0,
                        "retrieval_hit": None,
                        "retrieval_error": retrieval_error,
                        "error_type": "retrieval",
                        "generation_latency_ms": 0,
                        "latency_ms": retrieval_latency,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "judge_latency_ms": 0,
                        "total_latency_ms": retrieval_latency,
                        "judge_prompt_tokens": 0,
                        "judge_completion_tokens": 0,
                        "judge_tokens": 0,
                        "eval_total_tokens": 0,
                        "judge_error": False,
                        "answer_chars": 0,
                    }
                )
                judge_scores = {"enabled": False, "reason": "retrieval_error"}
                passed = False
                score = 0.0
            elif task == "retrieval":
                pass_hit = bool((retrieval_metrics.get("hit") or {}).get(str(pass_k)))
                pass_ndcg = float((retrieval_metrics.get("ndcg") or {}).get(str(pass_k)) or 0.0)
                passed = pass_hit
                score = round(pass_ndcg, 4)
                checks_results = []
                judge_scores = {"enabled": False}
                metrics.update(
                    {
                        "deterministic_passed": passed,
                        "rule_pass_rate": 1.0 if passed else 0.0,
                        "retrieval_error": None,
                        "generation_latency_ms": 0,
                        "latency_ms": retrieval_latency,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "judge_latency_ms": 0,
                        "total_latency_ms": retrieval_latency,
                        "judge_prompt_tokens": 0,
                        "judge_completion_tokens": 0,
                        "judge_tokens": 0,
                        "eval_total_tokens": 0,
                        "judge_error": False,
                        "answer_chars": 0,
                    }
                )
            else:
                prompt_chunks = _contexts_to_chunks(contexts)
                messages, harness_stats, harness_contexts = await _build_messages_for_case(
                    case_question=question,
                    history=history,
                    instructions=instructions,
                    chunks=prompt_chunks,
                    settings=self._settings,
                    case_metadata=case_metadata,
                )
                metrics["harness"] = harness_stats
                if harness_contexts:
                    contexts = [*contexts, *harness_contexts]
                chat = await self._llm.chat_with_usage(
                    cast(list[ChatCompletionMessageParam], messages),
                    temperature=getattr(self._settings, "eval_answer_temperature", 0.0),
                )
                answer = str(chat.content or "").strip()
                latency_ms = max(0, int((time.perf_counter() - started) * 1000))

                checks_results, rule_rate = evaluate_checks(
                    list(snapshot.get("checks") or []), answer
                )
                deterministic_passed = all(item["passed"] for item in checks_results)

                judge_error = False
                judge_avg: float | None = None
                judge_latency_ms = 0
                judge_prompt_tokens = 0
                judge_completion_tokens = 0
                if judge_enabled:
                    expected_for_judge = expected_answer
                    if accepted_answers:
                        expected_for_judge = (
                            f"{expected_for_judge}\n其他可接受答案: " + " | ".join(accepted_answers)
                        )
                    try:
                        judged = await self._judge.judge(
                            question=question,
                            history=history,
                            instructions=instructions,
                            expected_answer=expected_for_judge,
                            contexts=contexts,
                            answer=answer,
                        )
                        judge_scores = {**judged, "enabled": True}
                        judge_avg = sum(float(judged[d]) for d in JUDGE_DIMENSIONS) / len(
                            JUDGE_DIMENSIONS
                        )
                        judge_latency_ms = int(judged.get("judge_latency_ms") or 0)
                        judge_prompt_tokens = int(judged.get("prompt_tokens") or 0)
                        judge_completion_tokens = int(judged.get("completion_tokens") or 0)
                    except Exception as exc:
                        judge_error = True
                        judge_scores = {
                            "enabled": True,
                            "error": True,
                            "reason": str(exc)[:300],
                        }

                judge_ok = True
                if judge_enabled:
                    judge_ok = (
                        not judge_error
                        and all(judge_scores.get(dim) == 1 for dim in JUDGE_DIMENSIONS)
                    )
                passed = deterministic_passed and judge_ok
                score = compute_case_score(rule_rate, judge_avg, judge_enabled)
                answer_tokens = int(getattr(chat, "prompt_tokens", 0) or 0) + int(
                    getattr(chat, "completion_tokens", 0) or 0
                )
                judge_tokens = judge_prompt_tokens + judge_completion_tokens
                metrics.update(
                    {
                        "deterministic_passed": deterministic_passed,
                        "rule_pass_rate": round(rule_rate, 4),
                        "retrieval_error": None,
                        "generation_latency_ms": int(getattr(chat, "latency_ms", 0) or 0),
                        "latency_ms": latency_ms,
                        "prompt_tokens": int(getattr(chat, "prompt_tokens", 0) or 0),
                        "completion_tokens": int(getattr(chat, "completion_tokens", 0) or 0),
                        "total_tokens": answer_tokens,
                        "judge_latency_ms": judge_latency_ms,
                        "total_latency_ms": latency_ms + judge_latency_ms,
                        "judge_prompt_tokens": judge_prompt_tokens,
                        "judge_completion_tokens": judge_completion_tokens,
                        "judge_tokens": judge_tokens,
                        "eval_total_tokens": answer_tokens + judge_tokens,
                        "answer_chars": len(answer),
                        "judge_error": judge_error,
                    }
                )
                if accepted_answers:
                    metrics["case_meta"] = {
                        **case_metadata,
                        "accepted_answers_count": len(accepted_answers),
                    }
        except Exception as exc:
            error_msg = f"{exc.__class__.__name__}: {exc}"[:500]
            logger.warning("评测用例执行异常 case=%s err=%s", getattr(case, "case_key", "?"), error_msg)
            metrics.update(
                {
                    "deterministic_passed": False,
                    "rule_pass_rate": 0.0,
                    "retrieval_hit": None,
                    "latency_ms": max(0, int((time.perf_counter() - started) * 1000)),
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "judge_prompt_tokens": 0,
                    "judge_completion_tokens": 0,
                    "judge_tokens": 0,
                    "eval_total_tokens": 0,
                    "judge_error": False,
                }
            )
            judge_scores = {"enabled": False}
            passed = False
            score = 0.0

        values: dict[str, Any] = {
            "run_id": int(run.id),
            "case_id": int(getattr(case, "id", 0) or 0) or None,
            "case_key": str(snapshot.get("case_key") or ""),
            "case_name": str(snapshot.get("name") or ""),
            "category": str(snapshot.get("category") or ""),
            "order_index": int(getattr(case, "order_index", 0) or 0),
            "question": question,
            "trial_index": int(trial_index),
            "passed": bool(passed),
            "score": float(score),
            "answer": answer,
            "retrieved_contexts": contexts,
            "deterministic_checks": checks_results,
            "judge_scores": judge_scores,
            "metrics": metrics,
            "case_snapshot": snapshot,
            "error_msg": error_msg,
        }
        await self._repo.insert_result(**values)
        await self._repo.increment_progress(int(run.id))
        return values

    # 【RAG-56】执行一次评测 run:claim 幂等闸 → 准备目标 → 并发跑全部 case/trial → 聚合指标落库.
    #
    # 【执行流程】先 claim_run 把 queued 原子改为 running(重复消费拿不到直接返回);加载数据集与用例;
    # 准备检索器(sandbox corpus/fixture / agent 真实 Milvus+PG);按 case*trial 生成任务,用
    # eval_case_concurrency 信号量限并发,逐题结果落库并推进度;全部完成后聚合指标写 metrics_json
    # 置 completed;任何外层异常置 failed 并记录 error_msg,不让 worker 崩溃.
    async def run(self, run_id: int) -> None:
        run = await self._repo.claim_run(run_id)
        if run is None:
            logger.info("评测 run 已被领取或不存在,跳过 run=%s", run_id)
            return
        try:
            dataset = (
                await self._repo.get_dataset(int(run.dataset_id))
                if run.dataset_id is not None
                else None
            )
            if dataset is None:
                raise RuntimeError(f"评测集不存在: {run.dataset_id}")
            cases = await self._repo.list_cases(int(dataset.id))
            if not cases:
                raise RuntimeError("评测集没有可用用例")
            task = str(getattr(dataset, "task", "rag") or "rag")
            fixture = dataset.fixture or {}
            retrieval_cfg = dict(fixture.get("retrieval") or {})
            k_values = [
                int(k)
                for k in (retrieval_cfg.get("k_values") or list(DEFAULT_K_VALUES))
                if int(k) > 0
            ]
            pass_k = int(retrieval_cfg.get("pass_k") or DEFAULT_PASS_K)
            instructions, retrieve_fn, corpus_lookup = await self._prepare_target(run, dataset, cases)

            semaphore = asyncio.Semaphore(max(1, int(self._settings.eval_case_concurrency)))
            tasks: list[asyncio.Task[dict[str, Any]]] = []

            async def _guarded(case: AgentEvalCase, trial_index: int) -> dict[str, Any]:
                async with semaphore:
                    return await self._run_one(
                        run=run,
                        case=case,
                        trial_index=trial_index,
                        instructions=instructions,
                        retrieve_fn=retrieve_fn,
                        task=task,
                        k_values=k_values,
                        pass_k=pass_k,
                        corpus_lookup=corpus_lookup,
                    )

            for trial_index in range(1, int(run.trials or 1) + 1):
                for case in cases:
                    tasks.append(asyncio.create_task(_guarded(case, trial_index)))
            raw_results = await asyncio.gather(*tasks)
            metrics = aggregate_results(raw_results)
            answer_model = str(getattr(self._llm, "chat_model", "unknown"))
            judge_model = self._judge.model
            judge_independent = bool(
                self._judge_llm is not self._llm and judge_model != answer_model
            )
            effective_top_k = (
                max([self._settings.rag_top_k, *k_values]) if task == "retrieval" else self._settings.rag_top_k
            )
            metrics.update(
                {
                    "answer_model": answer_model,
                    "judge_model": judge_model,
                    "judge_independent": judge_independent,
                    "judge_prompt_hash": _judge_prompt_hash(),
                    "dataset_version": run.dataset_version,
                    "dataset_seed_hash": fixture.get("seed_hash"),
                    "dataset_schema_version": str(getattr(dataset, "schema_version", "1.0")),
                    "dataset_task": task,
                    "target_type": run.target_type,
                    "target_agent_id": run.target_agent_id,
                    "target_agent_name": run.target_agent_name,
                    "trials": int(run.trials or 1),
                    "concurrency": int(self._settings.eval_case_concurrency),
                    "retrieval_config": {"k_values": k_values, "pass_k": pass_k, "top_k": effective_top_k},
                    "answer_temperature": float(getattr(self._settings, "eval_answer_temperature", 0.0)),
                }
            )
            await self._repo.finish_run(run_id, metrics)
            logger.info(
                "评测完成 run=%s cases=%s trials=%s pass_rate=%s overall=%s",
                run_id,
                metrics.get("total_cases"),
                metrics.get("total_trials"),
                metrics.get("pass_rate"),
                metrics.get("overall_score"),
            )
        except Exception as exc:
            logger.exception("评测运行失败 run=%s", run_id)
            await self._repo.mark_run_failed(run_id, f"{exc.__class__.__name__}: {exc}")
