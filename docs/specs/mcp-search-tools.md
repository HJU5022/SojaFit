# MCP 검색 도구

- 상태: 현행
- 기준일: 2026-12-03
- 기준 커밋: 6707002(2026-12-03 데모 도구 4종 삭제 반영). 같은 날 서비스 근거 검색을 이 도구로 옮김(k 상한 20, 실행 맥락 맡기기)
- 정본 여부: 비정본(정본: [SPEC.md](../../SPEC.md) 8.7 MCP 검색 도구 1차)
- 관련 문서: [mcp-graph-integration.md](mcp-graph-integration.md), `backend/mcp_skill/MCP_SKILL.md`, [mcp-tool-implementation-plan.md](../research/mcp/mcp-tool-implementation-plan.md)(이력)


## Why

SojaFit 에이전트는 기존 코퍼스 검색과, 질문 속 품번 · 개정 코드가 코퍼스에 있는지 확인하는 일이 필요하다. 검색 후보가 곧 판정 근거가 되지 않도록 경계를 유지하며, API 키 없는 데모와 오프라인 평가를 지원해야 한다.

## Goal

- MCP 서버(`backend/mcp_skill/mcp_server/server.py`)가 도구 2개를 노출한다. 서비스는 같은 프로그램 안에서 메모리 통로로 붙고(2026-12-03부터), 바깥 프로그램은 stdio로 실행해 붙는다: `search_corpus`, `check_corpus`.
- 서버는 외부 호출을 하지 않는다.
- Out of Scope: LangGraph 연결(→ [mcp-graph-integration.md](mcp-graph-integration.md)), 외부 문서 다운로드·파싱·검증·적재, 자동 재검색, 사용자용 HTTP 배포, 가산점 충족 주장, 실제 서비스 부하 평가.

## What

- 코퍼스 검색은 기존 retrieve(question, k, parts, method) 계약을 사용한다.
- `check_corpus(parts, revisions)`는 품번(소문자 비교)과 데이터시트 개정 코드(대문자 비교)가 코퍼스에 있는지 `{"parts": {품번: bool}, "revisions": {개정: bool}}`로만 돌려준다. 목록은 각각 최대 20개, 항목은 1~100자이며, 어긴 입력은 거부한다. 판단은 하지 않는다. 서비스의 사실 확인 노드가 이 도구를 쓴다(`McpRetriever.check`).
- 빈 질의·너무 긴 질의 및 허용 밖 k를 거부한다.
- 서비스 · 평가 실행기 · 데모 녹화의 근거 검색이 `search_corpus`를 쓴다(`McpRetriever.__call__`, 2026-12-03부터). 같은 프로그램 안 호출자는 `hand_over()`로 실행 맥락(분석 예산 · 단계 기록)을 맡기고 요청 `_meta`에 번호표(`sojafit_ticket`)만 싣는다. 도구는 그 맥락 안에서 검색하고, 도구 안 예외는 호출자가 원래 종류로 다시 올린다. 번호표가 없으면(바깥 프로그램) 맥락 없이 돈다. 호출자는 검색을 직접 부르던 때처럼 끝날 때까지 기다린다(시간은 도구 안 Voyage 호출의 분석 예산 · 재시도 상한이 끊는다, 2026-12-03 결정). `check_corpus`는 30초까지 기다린다.

## How

- MCP Python SDK 1.x FastMCP를 사용한다. 연결은 메모리 통로(서비스)와 stdio(바깥 실행)다.
- 도구 search_corpus(query, k=5, parts=None)는 backend.rag.retrieve.retrieve(method='hybrid')를 호출한다. query는 1~500자, k는 1~20이다(2026-12-03 10에서 올림). 검색은 전용 작업 스레드 32개에서 돌린다(동기 함수 도구는 FastMCP가 이벤트 루프에서 바로 돌려 동시 호출이 줄을 서고, asyncio 기본 작업 스레드는 CPU 수 + 4개라 Cloud Run `--cpu 1`에서 5개다).
- G5 평가 호출 경로에서 외부 검색은 비활성 상태여야 한다.

## AC

시험은 모두 `tests/mcp_skill/test_mcp_server.py`다.

- GIVEN 기존 검색기 대역 WHEN 코퍼스 도구 호출 THEN query, k, parts가 기존 검색 계약에 전달되고 결과가 그대로 반환된다.
- GIVEN 빈 질의 또는 범위 밖 결과 수 WHEN 호출 THEN 잘못된 입력을 거부한다. k=20은 받는다(`test_search_corpus_accepts_twenty_cards`).
- GIVEN 도구 목록 WHEN `search_corpus` 입력 칸을 보면 THEN query · k · parts뿐이다(실행 맥락 칸은 보이지 않음, `test_search_corpus_schema_shows_only_search_inputs`).
- GIVEN 같은 프로그램 안 서버 WHEN 예산 안에서 검색하면 THEN 도구 안 예약이 그 예산에 잡히고, 도구 안 예외는 원래 종류로 올라오며, 동시 검색 4번이 줄 서지 않는다(`tests/graph/test_graph_mcp_retriever.py`의 `test_memory_*`).
- GIVEN stdio MCP 클라이언트 WHEN 도구 목록을 조회 THEN 도구 2개가 보인다(`test_stdio_tool_list_has_all_tools`).
- GIVEN 품번·개정 목록 WHEN `check_corpus` 호출 THEN 항목마다 있음/없음을 돌려주고 빈 목록도 받으며 잘못된 입력은 거부한다(`test_check_corpus_*`).

## 구현 상태

| 항목 | 상태 | 근거 |
|---|---|---|
| 도구 2개 | 구현 | `backend/mcp_skill/mcp_server/server.py`의 `search_corpus` · `check_corpus` |
| 사양 도구 `get_part_specs`·`find_parts_by_specs` | 삭제 | ADR 0016, `backend/mcp_skill/MCP_SKILL.md` |
| 데모 도구 `search_tsc_web` · `verify_tsc_pdf` · `get_circuit_info` · `get_corpus_document` | 삭제(2026-12-03) | 서비스 · 평가 실행기가 부르지 않았다. 계약과 코드는 로컬 태그 `freeze-2026-11-22`의 이 문서 |
| 서비스가 쓰는 도구 | `check_corpus` 하나 | `backend/graph/mcp_retriever.py` `check` |
