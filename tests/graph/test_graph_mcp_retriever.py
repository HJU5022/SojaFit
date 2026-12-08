"""LangGraph용 MCP 검색 어댑터의 응답 검증과 세션 수명을 확인한다."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import json
import time
from types import SimpleNamespace

import pytest

from backend.graph.mcp_retriever import (
    RetrievalUnavailableError,
    McpRetriever,
    decode_search_result,
)


CARD = {"chunk_id": 7, "file": "1N5817 SERIES_H2104.pdf", "page": 1,
        "content": "VRRM 20 V", "table": None, "doc_parts": ["1n5817"]}


def result(value, *, is_error=False):
    return SimpleNamespace(isError=is_error,
                           content=[SimpleNamespace(text=json.dumps(value))])


def structured_result(value):
    content = [SimpleNamespace(text=json.dumps(card)) for card in value]
    return SimpleNamespace(isError=False, structuredContent={"result": value}, content=content)


@pytest.mark.parametrize("value", [[CARD], []])
def test_decode_search_result_accepts_card_lists(value):
    assert decode_search_result(result(value)) == value


@pytest.mark.parametrize("value", [[CARD], []])
def test_decode_search_result_accepts_pr44_structured_result(value):
    """PR #44의 실제 FastMCP 계약인 structuredContent.result를 청크 목록으로 읽는다."""
    assert decode_search_result(structured_result(value)) == value


def test_decode_search_result_rejects_tool_error():
    with pytest.raises(RetrievalUnavailableError) as error:
        decode_search_result(result({"message": "private"}, is_error=True))
    assert error.value.kind == "tool_error"


@pytest.mark.parametrize("bad", [
    "not-json",
    {},
    [dict(CARD, chunk_id=True)],
    [dict(CARD, doc_parts="1n5817")],
])
def test_decode_search_result_rejects_invalid_payload(bad):
    payload = bad if bad == "not-json" else json.dumps(bad)
    raw = SimpleNamespace(isError=False, content=[SimpleNamespace(text=payload)])
    with pytest.raises(RetrievalUnavailableError) as error:
        decode_search_result(raw)
    assert error.value.kind == "invalid_response"


class FakeSession:
    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.calls = []

    async def call_tool(self, name, arguments, meta=None):
        self.calls.append((name, arguments))
        value = next(self.outputs)
        if value == "hang":
            await asyncio.sleep(60)
        return result(value)


def fake_context(session, events):
    @asynccontextmanager
    async def open_session(params):
        events.append("open")
        try:
            yield session
        finally:
            events.append("close")
    return open_session


def test_retriever_reuses_one_session_and_sends_contract():
    events = []
    session = FakeSession([[CARD], []])
    with McpRetriever(session_context_factory=fake_context(session, events)) as retriever:
        assert retriever("1N5817 VRRM", parts=["1N5817"]) == [CARD]
        assert retriever("rewritten", parts=["1N5817"]) == []
    assert events == ["open", "close"]
    assert session.calls == [
        ("search_corpus", {"query": "1N5817 VRRM", "k": 5, "parts": ["1N5817"]}),
        ("search_corpus", {"query": "rewritten", "k": 5, "parts": ["1N5817"]}),
    ]


def test_retriever_sends_requested_k():
    """상세 정격 질문의 20개 검색을 그대로 보낸다(예전에는 k 인자가 없어 5개로 줄었다)."""
    session = FakeSession([[CARD]])
    with McpRetriever(session_context_factory=fake_context(session, [])) as retriever:
        assert retriever("1N5817 trr", parts=["1N5817"], k=20) == [CARD]
    assert session.calls == [("search_corpus", {"query": "1N5817 trr", "k": 20, "parts": ["1N5817"]})]


def test_retriever_turns_timeout_into_safe_kind():
    """품번 확인(check_corpus)은 timeout_seconds까지만 기다린다."""
    session = FakeSession(["hang"])
    with McpRetriever(timeout_seconds=0.01,
                      session_context_factory=fake_context(session, [])) as retriever:
        with pytest.raises(RetrievalUnavailableError) as error:
            retriever.check(["1N5819"], [])
    assert error.value.kind == "timeout"


def test_retriever_search_waits_past_timeout_like_a_direct_call():
    """검색은 timeout_seconds에서 끊지 않는다(2026-12-03 정운 결정: 직접 부르던 때처럼 Voyage 재시도 · 분석 예산이 끊는다)."""
    session = FakeSession(["slow"])

    async def slow_call(name, arguments, meta=None):
        await asyncio.sleep(0.1)
        return result([CARD])

    session.call_tool = slow_call
    with McpRetriever(timeout_seconds=0.01,
                      session_context_factory=fake_context(session, [])) as retriever:
        assert retriever("q") == [CARD]



def test_retriever_check_sends_contract_on_same_session():
    answer = {"parts": {"1N5819": True}, "revisions": {}}
    session = FakeSession([answer])
    with McpRetriever(session_context_factory=fake_context(session, [])) as retriever:
        assert retriever.check(["1N5819"], []) == answer
    assert session.calls == [("check_corpus", {"parts": ["1N5819"], "revisions": []})]


@pytest.mark.parametrize("bad", [[], {"parts": {"A": "yes"}, "revisions": {}}, {"parts": {}}, {"parts": [], "revisions": {}}])
def test_retriever_check_rejects_invalid_payload(bad):
    session = FakeSession([bad])
    with McpRetriever(session_context_factory=fake_context(session, [])) as retriever:
        with pytest.raises(RetrievalUnavailableError) as info:
            retriever.check(["A"], [])
    assert info.value.kind == "invalid_response"


def test_default_memory_session_reaches_the_real_server_tools():
    """기본 연결(메모리 통로)이 같은 프로그램 안의 실제 MCP 서버에 붙어 도구 2개를 본다(DB 없이, 별도 프로그램 없이)."""
    with McpRetriever() as retriever:
        tools = retriever._run(retriever._session.list_tools()).tools
    assert {tool.name for tool in tools} == {"search_corpus", "check_corpus"}


# --- 같은 프로그램 안 실제 서버(메모리 통로): 검색기만 가짜 ---

def test_memory_search_runs_inside_the_callers_budget(monkeypatch):
    """메모리 통로로 부른 검색이 부른 쪽의 예산을 쓴다: 도구 안 Voyage 예약이 호출 수 · 사용자 예산 차감에 잡힌다."""
    from backend.mcp_skill.mcp_server import server
    from backend.services import llm
    seen, charged = {}, []

    def fake_retrieve(query, **kwargs):
        seen.update(query=query, **kwargs)
        llm._evaluation_budget.get().reserve(query, output_tokens=0, embedding=True)  # _voyage_post가 호출 전에 하는 예약과 같다
        return [CARD]

    monkeypatch.setattr(server, "retrieve", fake_retrieve)
    budget = llm.EvaluationBudget(max_calls=16, max_usd=0.5, max_seconds=90, prompt_rate=0.000001,
                                  completion_rate=0.000005, on_reserve=charged.append)
    with McpRetriever() as retriever, llm.evaluation_limits(budget):
        assert retriever("1N5817 trr", parts=["1N5817"], k=20) == [CARD]
    assert seen == {"query": "1N5817 trr", "k": 20, "parts": ["1N5817"], "method": "hybrid"}
    assert budget.calls == 1 and len(charged) == 1


def test_memory_search_raises_the_tools_original_error(monkeypatch):
    """도구 안 검색에서 난 예외는 원래 종류로 올라온다(서비스가 예산 초과는 429, 공급자 장애는 502로 가른다)."""
    from backend.mcp_skill.mcp_server import server
    from backend.services import llm

    def over_limit(query, **kwargs):
        raise llm.EvaluationLimitError("평가 호출/시간/예약비용 상한")

    monkeypatch.setattr(server, "retrieve", over_limit)
    with McpRetriever() as retriever:
        with pytest.raises(llm.EvaluationLimitError):
            retriever("q")
        with pytest.raises(RetrievalUnavailableError) as error:
            retriever("")  # 도구가 검색 전에 거절한 입력은 예전처럼 도구 오류다
    assert error.value.kind == "tool_error"


def test_memory_searches_run_side_by_side(monkeypatch):
    """동시에 부른 검색 4번이 줄을 서지 않는다(줄을 서면 0.3초 × 4 = 1.2초)."""
    from backend.mcp_skill.mcp_server import server

    def slow(query, **kwargs):
        time.sleep(0.3)
        return [CARD]

    monkeypatch.setattr(server, "retrieve", slow)
    with McpRetriever() as retriever, ThreadPoolExecutor(max_workers=4) as pool:
        started = time.monotonic()
        assert list(pool.map(retriever, ["a", "b", "c", "d"])) == [[CARD]] * 4
        elapsed = time.monotonic() - started
    assert elapsed < 0.9
