"""SojaFit의 코퍼스 검색 · 코퍼스 확인 도구 2개를 노출하는 MCP 서버. 서비스는 같은 프로그램 안에서 메모리 통로로 붙고, 직접 실행하면 stdio로 뜬다."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import contextvars
from functools import partial
import uuid

from mcp.server.fastmcp import Context, FastMCP

from backend.rag.retrieve import corpus_known, retrieve


mcp = FastMCP("sojafit-search")
TICKET = "sojafit_ticket"  # 요청 _meta에 싣는 번호표 칸 이름

# [왜] 메모리 통로로 불러도 도구는 MCP 스레드에서 돌아 부른 쪽의 예산(llm._evaluation_budget)이 안 보인다(2026-12-03 확인).
#      그대로면 검색의 Voyage 호출이 분석 호출 상한 · 사용자 하루 예산에서 빠진다. 같은 프로그램 안 호출자는 실행 맥락을 여기 맡기고 번호표만 보낸다
_handed: dict[str, dict] = {}
# [왜] asyncio 기본 작업 스레드 수는 CPU 수 + 4다. Cloud Run(--cpu 1)이면 모든 사용자의 검색이 5개까지만 동시에 돌아 줄을 선다
_search_pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix="mcp-search")


@contextmanager
def hand_over():
    """부른 쪽의 실행 맥락(예산 · 기록)을 맡기고 (요청 _meta, 칸)을 준다. 도구 안에서 난 원래 예외는 칸의 'error'에 담긴다."""
    ticket, slot = uuid.uuid4().hex, {"context": contextvars.copy_context(), "error": None}
    _handed[ticket] = slot
    try:
        yield {TICKET: ticket}, slot
    finally:
        _handed.pop(ticket, None)


def _validate_query(query: str) -> None:
    if not isinstance(query, str) or not query.strip() or len(query) > 500:
        raise ValueError("query must contain 1 to 500 characters")


@mcp.tool()
async def search_corpus(query: str, k: int = 5, parts: list[str] | None = None, ctx: Context = None) -> list[dict]:
    """프로젝트 코퍼스에서 질문과 품번에 맞는 데이터시트 카드를 찾습니다."""
    _validate_query(query)
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= 20:
        raise ValueError("k must be between 1 and 20")
    meta = ctx.request_context.meta if ctx is not None else None
    slot = _handed.get(getattr(meta, TICKET, None) or "")  # 번호표가 없으면(바깥 프로그램 · stdio) 맥락 없이 돈다
    search = partial(retrieve, query, k=k, parts=parts, method='hybrid')
    try:
        # [왜] 동기 함수 도구는 FastMCP가 이벤트 루프에서 바로 돌려 동시 검색(품번별 · 주석)이 줄을 선다. 작업 스레드에서 돌린다
        return await asyncio.get_running_loop().run_in_executor(_search_pool, partial(slot["context"].run, search) if slot else search)
    except Exception as error:
        if slot:
            slot["error"] = error
        raise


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
