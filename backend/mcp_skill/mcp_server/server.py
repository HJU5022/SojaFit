"""SojaFit의 코퍼스 검색 · 코퍼스 확인 도구 2개를 노출하는 MCP 서버. 서비스는 같은 프로그램 안에서 메모리 통로로 붙고, 직접 실행하면 stdio로 뜬다."""
from mcp.server.fastmcp import FastMCP

from backend.rag.retrieve import corpus_known, retrieve


mcp = FastMCP("sojafit-search")


def _validate_query(query: str) -> None:
    if not isinstance(query, str) or not query.strip() or len(query) > 500:
        raise ValueError("query must contain 1 to 500 characters")


@mcp.tool()
def search_corpus(query: str, k: int = 5, parts: list[str] | None = None) -> list[dict]:
    """프로젝트 코퍼스에서 질문과 품번에 맞는 데이터시트 카드를 찾습니다."""
    _validate_query(query)
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= 10:
        raise ValueError("k must be between 1 and 10")
    return retrieve(query, k=k, parts=parts, method='hybrid')


def _validate_names(name: str, values: object) -> None:
    if (not isinstance(values, list) or len(values) > 20
            or not all(isinstance(v, str) and 1 <= len(v) <= 100 for v in values)):
        raise ValueError(f"{name} must be a list of up to 20 strings of 1 to 100 characters")


@mcp.tool()
def check_corpus(parts: list[str], revisions: list[str]) -> dict:
    """품번과 데이터시트 개정 코드가 코퍼스에 있는지 확인합니다(있음/없음만 돌려주고 판단하지 않습니다)."""
    _validate_names("parts", parts)
    _validate_names("revisions", revisions)
    known_parts, known_revisions = corpus_known()
    return {"parts": {p: p.strip().lower() in known_parts for p in parts},
            "revisions": {r: r.strip().upper() in known_revisions for r in revisions}}


if __name__ == '__main__':
    mcp.run()
