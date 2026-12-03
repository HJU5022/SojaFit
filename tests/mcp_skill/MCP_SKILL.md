# mcp_skill

## 역할
- 이 폴더: MCP 서버(`backend/mcp_skill/mcp_server/`)의 회귀 테스트.
- 넣는 것: 네트워크·DB·API 키 없이 도는 도구별 테스트. 검색기와 코퍼스 목록은 가짜로 바꾼다.
- 넣지 않는 것: LangGraph 연결 시험(`tests/graph/test_graph_mcp_retriever.py`), Skill 점수 비교(`evals/`).
- 담당: 가산을 시작할 때 정한다.

실행: `uv run pytest -q tests/mcp_skill`(저장소 루트).

## 파일
| 파일 | 확인하는 것 |
|---|---|
| `MCP_SKILL.md` | 이 문서 |
| `test_mcp_server.py` | MCP 도구별 입력 검사, 코퍼스 검색(`search_corpus`), 코퍼스 확인(`check_corpus`), 도구 목록 |
