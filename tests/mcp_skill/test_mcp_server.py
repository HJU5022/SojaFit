"""MCP 서버 도구 2종: 오프라인에서 입력 검사와 반환 형식이 계약대로인지 확인한다.

- 역할: 가짜 검색기 · 가짜 코퍼스 목록으로 search_corpus, check_corpus와 도구 목록을 확인한다
  (사양 표 도구 2종은 11-10에, 데모 도구 4종은 12-03에 지웠다).
- 하지 않는 일: DB, API 키, 검색 품질은 보지 않는다. .env는 읽지 않는다.
- 출처: SPEC 8.7, docs/specs/mcp-search-tools.md AC
"""
import asyncio

import pytest

from backend.mcp_skill.mcp_server import server


# --- search_corpus ---

def test_search_corpus_passes_args_to_retriever(monkeypatch):
    """query·k·parts를 기존 검색기에 그대로 넘기고 결과를 그대로 돌려준다."""
    seen = {}

    def fake_retrieve(query, **kwargs):
        seen.update(query=query, **kwargs)
        return [{"chunk_id": 1}]

    monkeypatch.setattr(server, "retrieve", fake_retrieve)
    assert asyncio.run(server.search_corpus("역전압", k=3, parts=["1n5817"])) == [{"chunk_id": 1}]
    assert seen["query"] == "역전압" and seen["k"] == 3 and seen["parts"] == ["1n5817"]


@pytest.mark.parametrize("query,k", [("", 5), ("   ", 5), ("x" * 501, 5), ("q", 0), ("q", 21), ("q", True)])
def test_search_corpus_rejects_bad_input(monkeypatch, query, k):
    """빈 질의·긴 질의·범위 밖 k는 검색 전에 거절한다."""
    monkeypatch.setattr(server, "retrieve", lambda *a, **kw: pytest.fail("검색기를 부르면 안 된다"))
    with pytest.raises(ValueError):
        asyncio.run(server.search_corpus(query, k=k))


def test_search_corpus_accepts_twenty_cards(monkeypatch):
    """상세 정격 질문이 쓰는 k=20까지 받는다(2026-12-03에 10에서 올림)."""
    monkeypatch.setattr(server, "retrieve", lambda query, **kw: [{"chunk_id": kw["k"]}])
    assert asyncio.run(server.search_corpus("q", k=20)) == [{"chunk_id": 20}]


def test_search_corpus_schema_shows_only_search_inputs():
    """도구 입력 칸은 query · k · parts뿐이다(실행 맥락 칸 ctx는 모델에 보이지 않는다)."""
    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
    assert set(tools["search_corpus"].inputSchema["properties"]) == {"query", "k", "parts"}


# --- 도구 목록 ---

def test_stdio_tool_list_has_all_tools():
    """MCP 도구 목록은 두 도구다(사양 표 도구 2종은 11-10에, 데모 도구 4종은 12-03에 지웠다)."""
    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert names == {"search_corpus", "check_corpus"}


# --- check_corpus ---

@pytest.fixture
def known(monkeypatch):
    """코퍼스 목록을 가짜로 바꾼다(DB 없이)."""
    monkeypatch.setattr(server, "corpus_known", lambda: ({"1n5819", "1n4148"}, {"H2104", "K2301"}))


def test_check_corpus_marks_each_part_and_revision(known):
    """품번은 대소문자를 가리지 않고, 개정 코드는 대문자로 맞춰 확인하되 키는 받은 글 그대로 돌려준다."""
    out = server.check_corpus(["1N5819", "1n4001"], ["H2104", "q2611"])
    assert out == {"parts": {"1N5819": True, "1n4001": False}, "revisions": {"H2104": True, "q2611": False}}


def test_check_corpus_accepts_empty_lists(known):
    assert server.check_corpus([], []) == {"parts": {}, "revisions": {}}


@pytest.mark.parametrize("parts,revisions", [
    ("1N5819", []), ([1], []), ([""], []), (["x" * 101], []), (["A1"] * 21, []),
    ([], "H2104"), ([], [2104]), ([], ["H2104"] * 21),
])
def test_check_corpus_rejects_bad_input(known, parts, revisions):
    """목록이 아니거나 글자가 아닌 값, 빈 글, 너무 길거나 너무 많은 입력은 거절한다."""
    with pytest.raises(ValueError):
        server.check_corpus(parts, revisions)
