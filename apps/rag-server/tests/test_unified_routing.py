"""统一入口意图路由单测:LLM 分类(唯一判定层)与兜底、决策落库形状。

设计:意图识别全部交给 LLM(路由即工具思想),无正则规则层;
任何解析失败/LLM 异常一律降级 fast(便宜路径兜底)。
"""

from typing import Any

from rag_server.modules.unified.routing import (
    AGENT_PATH,
    FAST_PATH,
    IntentRouter,
    RouteDecision,
    RouteDecisionStore,
)


class StubLlm:
    """可编程的 LLM 桩:chat 返回预设字符串(分类场景)。"""

    def __init__(self, chat_output: str) -> None:
        self._output = chat_output
        self.calls: list[list[dict[str, str]]] = []

    async def chat(self, messages: list[dict[str, str]]) -> str:
        self.calls.append(messages)
        return self._output


def _router(llm: Any | None = None) -> IntentRouter:
    return IntentRouter(llm=llm or StubLlm("{}"))  # type: ignore[arg-type]


async def test_llm_routes_greeting_to_fast() -> None:
    llm = StubLlm(
        '{"intent": "greeting", "complexity": "simple", "path": "fast", '
        '"reason": "寒暄", "confidence": 0.95}'
    )
    decision = await _router(llm).route("你好")
    assert decision.path == FAST_PATH
    assert decision.layer == "llm"
    assert decision.intent == "greeting"
    # 所有请求(包括问候)都必须经 LLM 判断,不得被任何规则层短路
    assert len(llm.calls) == 1
    assert "意图路由器" in llm.calls[0][0]["content"]


async def test_llm_routes_doc_inventory_to_agent() -> None:
    # 元信息问法("我有哪篇文档?")必须判 agent:清单靠 list_documents 工具,检索答不了
    llm = StubLlm(
        '{"intent": "doc_inventory", "complexity": "simple", "path": "agent", '
        '"reason": "要查文档清单,需要 list_documents", "confidence": 0.9}'
    )
    decision = await _router(llm).route("我有哪篇文档?")
    assert decision.path == AGENT_PATH and decision.layer == "llm"


async def test_llm_routes_multi_doc_to_agent_with_code_fence() -> None:
    # 模型输出常包 markdown 代码围栏,必须剥壳解析
    llm = StubLlm(
        '```json\n{"intent": "multi_doc", "complexity": "complex", '
        '"path": "agent", "reason": "跨文档对比", "confidence": 0.9}\n```'
    )
    decision = await _router(llm).route("帮我总结 A 文档并对比 B 文档")
    assert decision.path == AGENT_PATH and decision.layer == "llm"


async def test_invalid_json_fallback_fast() -> None:
    llm = StubLlm("抱歉,我无法判断。")
    decision = await _router(llm).route("这个问题需要模型来判断")
    assert decision.path == FAST_PATH
    assert decision.layer == "llm_fallback"
    assert decision.confidence == 0.0


async def test_illegal_path_fallback_fast() -> None:
    llm = StubLlm(
        '{"intent": "x", "complexity": "simple", "path": "warp", '
        '"reason": "乱给", "confidence": 0.9}'
    )
    decision = await _router(llm).route("这个问题需要模型来判断")
    assert decision.path == FAST_PATH and decision.layer == "llm_fallback"


async def test_llm_exception_fallback_fast() -> None:
    class BoomLlm:
        async def chat(self, messages: list[dict[str, str]]) -> str:
            raise RuntimeError("LLM 挂了")

    decision = await _router(BoomLlm()).route("任意问题")
    assert decision.path == FAST_PATH and decision.layer == "llm_fallback"


async def test_confidence_clamped_when_out_of_range() -> None:
    llm = StubLlm(
        '{"intent": "knowledge", "complexity": "simple", "path": "fast", '
        '"reason": "ok", "confidence": 9.9}'
    )
    decision = await _router(llm).route("这个问题需要模型来判断")
    assert decision.path == FAST_PATH and decision.confidence == 0.5


# ── RouteDecisionStore(决策落库形状)──


class FakeSession:
    def __init__(self) -> None:
        self.added: list[Any] = []

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        pass

    async def refresh(self, obj: Any) -> None:
        pass


class FakeSessionFactory:
    def __init__(self) -> None:
        self.session = FakeSession()

    def __call__(self) -> "FakeSessionFactory":
        return self

    async def __aenter__(self) -> FakeSession:
        return self.session

    async def __aexit__(self, *exc: object) -> bool:
        return False


async def test_store_save_records_decision_fields() -> None:
    sf = FakeSessionFactory()
    store = RouteDecisionStore(sf)  # type: ignore[arg-type]
    decision = RouteDecision(
        path=AGENT_PATH,
        intent="doc_inventory",
        confidence=0.9,
        reason="LLM:要查文档清单",
        layer="llm",
    )
    await store.save(
        user_id=7,
        session_id=3,
        query="我有哪篇文档?",
        decision=decision,
        latency_ms=12,
        run_id="run-abc",
    )
    row = sf.session.added[0]
    assert row.user_id == 7
    assert row.session_id == 3
    assert row.path == AGENT_PATH
    assert row.intent == "doc_inventory"
    assert row.confidence == 0.9
    assert row.layer == "llm"
    assert row.latency_ms == 12
    assert row.run_id == "run-abc"
    assert row.query == "我有哪篇文档?"
