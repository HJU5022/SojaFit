"""격리 PostgreSQL에서 사용자 분석 서비스(`Conversations`)의 thread · 체크포인트 · 예산 · 사용자 사실 참고(profile_hints)를 검증한다.

React run · 재개가 거치는 `ensure_thread` · `message` · `resume` · `admission`과, React 대화 HTTP가 이 서비스로 이어지는지 본다.
[왜] 분석 서비스는 회로 사본 · 승인 경로가 없다(재설계 P2). 승인은 public.approvals(견적 API)가 맡고 test_full_service_flow가 본다.
대화 · 프로젝트 · 회로는 public 표 행이고 sojafit_agent.threads가 그 thread에 FK로 붙으므로, 시험은 `seed_thread`로 public 행을 먼저 만든다.
"""
import os
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from backend.conversations.memory_service import Conversations, initialize
from backend.graph.netlist import parse_netlist
from backend.graph.nodes import read_input
from backend.graph.state import AgentState

NET = '(export (components (comp (ref "D1") (value "SS34"))) (nets (net (name "VCC") (node (ref "D1") (pin "1")))))'


@pytest.mark.parametrize('part', [
    {'ref': 'D3', 'value': 'STAT', 'description': 'Light emitting diode'},
    {'ref': 'D3', 'value': 'STAT', 'footprint': 'LED_SMD:LED_0805_2012Metric'},
    {'ref': 'D3', 'value': '7SEG_3641BS_CA'},
    {'ref': 'R1', 'value': '510R'},
])
def test_unsupported_target_rejected_before_analysis_writes_or_model_calls(monkeypatch, part):
    from contextlib import contextmanager
    from types import SimpleNamespace

    class Connection:
        def execute(self, query, params):
            assert 'project_circuit_versions' in query, 'Unsupported target must not create an analysis thread'
            return SimpleNamespace(fetchone=lambda: {'connections': {'parts': [part], 'nets': []}})

    @contextmanager
    def connection():
        yield Connection()

    service = object.__new__(Conversations)
    service.mode = 'live'
    monkeypatch.setattr(service, 'connection', connection)
    monkeypatch.setattr(service, '_hold_account', lambda *args: None)
    with pytest.raises(HTTPException) as caught:
        service.ensure_thread(1, str(uuid4()), 'test.net', {}, part['ref'], '대체 후보를 찾아 주세요.')
    assert caught.value.status_code == 422
    assert part['ref'] in caught.value.detail
    assert '아직 교체 검토를 지원하지 않아요' in caught.value.detail


@pytest.mark.parametrize('part', [
    {'ref': 'D1', 'value': 'SS34', 'description': 'Schottky diode for LED backlight'},
    {'ref': 'D1', 'value': 'D_Schottky'},
    {'ref': 'D1', 'value': ''},
])
def test_generic_diodes_remain_supported(part):
    from backend.conversations.memory_service import _require_supported_target
    _require_supported_target({'components': [part]}, 'D1')


PARTS = [{'ref': 'D1', 'value': '1N4007'}, {'ref': 'D2', 'value': 'RED', 'description': 'Light emitting diode'},
         {'ref': 'D3', 'value': 'SS34'}, {'ref': 'D10', 'value': '1N4148'}, {'ref': 'R1', 'value': '10k'}]


@pytest.mark.parametrize('parts, question, refs', [
    (PARTS, 'D3을 SS14로 바꿔도 돼?', ['D3']),  # 질문에 적은 부품(한글 조사가 붙어도)
    (PARTS, 'd1 대신 1N5819는?', ['D1']),  # 대소문자는 가리지 않고 넷리스트의 ref를 돌려준다
    (PARTS, 'D10을 바꾸고 싶어', ['D10']),  # D10 안의 D1은 D1이 아니다
    (PARTS, 'D1N4148 대체품', ['D1', 'D3', 'D10']),  # 품번 안의 D1도 아니다 → 회로의 지원 다이오드 전부
    (PARTS, 'D2 옆의 D3을 바꿔도 돼?', ['D3']),  # 지원 다이오드를 적었으면 함께 적은 LED는 상관없다
    (PARTS, 'D3과 D1 둘 다 바꿔도 돼?', ['D3']),  # 둘 다 적으면 앞에 적은 하나(대상은 대화마다 하나, 나머지는 답 끝 안내, #62)
    ([{'ref': 'D1', 'value': 'SS34'}, {'ref': 'R1', 'value': '10k'}], '대체 후보를 찾아 주세요.', ['D1']),  # 회로 ref가 없으면 유일한 다이오드
])
def test_target_choices_read_the_question_then_the_circuit(parts, question, refs):
    from backend.conversations.memory_service import target_choices
    assert [c['ref'] for c in target_choices({'parts': parts}, question)] == refs


@pytest.mark.parametrize('question, ref', [('D2를 바꿔도 돼?', 'D2'), ('r1 대신 다른 저항은?', 'R1')])
def test_target_choices_reject_a_named_unsupported_part_like_an_explicit_target(question, ref):
    """질문이 회로의 미지원 부품만 가리키면 유일한 다이오드로 넘어가지 않고, 그 부품을 직접 지정한 것과 같은 422 · 문구다(SPEC 8.9)."""
    from backend.conversations.memory_service import _require_supported_target, target_choices
    circuit = {'parts': [{'ref': 'D1', 'value': 'SS34'}, *PARTS[1:2], {'ref': 'R1', 'value': '10k'}]}  # 지원 다이오드는 D1 하나
    with pytest.raises(HTTPException) as named:
        target_choices(circuit, question)
    with pytest.raises(HTTPException) as explicit:
        _require_supported_target(circuit, ref)
    assert (named.value.status_code, named.value.detail) == (explicit.value.status_code, explicit.value.detail) == (422, explicit.value.detail)
    assert ref in named.value.detail


@pytest.mark.parametrize('ref, part, detail', [
    ('D2', {'value': 'LED'}, 'D2는 LED라서 아직 교체 검토를 지원하지 않아요. 다이오드를 골라 주세요.'),
    ('D3', {'value': 'LED'}, 'D3은 LED라서 아직 교체 검토를 지원하지 않아요. 다이오드를 골라 주세요.'),
    ('D10', {'value': 'LED'}, 'D10은 LED라서 아직 교체 검토를 지원하지 않아요. 다이오드를 골라 주세요.'),
    ('LED1', {'value': 'X'}, 'LED1은 LED라서 아직 교체 검토를 지원하지 않아요. 다이오드를 골라 주세요.'),
    ('D5', {'value': '7-Segment'}, 'D5는 표시기라서 아직 교체 검토를 지원하지 않아요. 다이오드를 골라 주세요.'),
    ('R1', {'value': '10k'}, 'R1은 다이오드가 아니라서 아직 교체 검토를 지원하지 않아요. 다이오드를 골라 주세요.'),
    ('Q1A', {'value': 'X'}, 'Q1A는 다이오드가 아니라서 아직 교체 검토를 지원하지 않아요. 다이오드를 골라 주세요.'),
])
def test_unsupported_target_message_names_the_part_with_the_right_particle(ref, part, detail):
    """#29 문구(11-16)와 은/는. 화면(frontend/tests/circuit.test.ts)과 같은 값이다."""
    from backend.conversations.memory_service import _require_supported_target
    with pytest.raises(HTTPException) as caught:
        _require_supported_target({'parts': [{'ref': ref, **part}]}, ref)
    assert (caught.value.status_code, caught.value.detail) == (422, detail)


def target_service(monkeypatch, parts, locked=None):
    """DB 없이 ensure_thread만 돈다. 고정 회로 · 기존 분석 thread 대상 · INSERT를 가짜 연결이 받는다."""
    from contextlib import contextmanager
    from types import SimpleNamespace
    inserted = []

    class Connection:
        def execute(self, query, params):
            if query.startswith('INSERT'):
                inserted.append(params[0])
                return None
            if query.startswith('SELECT target'):  # 이미 만든 분석 thread의 대상
                row = {'target': locked} if locked else None
            elif query.startswith('SELECT t.*'):  # _owned
                row = {'target': (inserted or [locked])[0], 'connections': {'parts': parts}}
            else:  # 고정 회로 버전
                row = {'connections': {'parts': parts, 'nets': []}}
            return SimpleNamespace(fetchone=lambda: row)

    @contextmanager
    def connection():
        yield Connection()

    service = object.__new__(Conversations)
    service.mode = 'live'
    monkeypatch.setattr(service, 'connection', connection)
    monkeypatch.setattr(service, '_hold_account', lambda *args: None)
    return service, inserted


def test_ensure_thread_without_target_infers_or_leaves_it_empty(monkeypatch):
    service, inserted = target_service(monkeypatch, PARTS)
    assert service.ensure_thread(1, str(uuid4()), 'test.net', {}, None, 'D3을 바꿔도 돼?') is None
    assert inserted == ['D3']  # 질문에 적은 부품으로 분석 thread를 만든다
    service, inserted = target_service(monkeypatch, PARTS)
    assert service.ensure_thread(1, str(uuid4()), 'test.net', {}, None, '1N5819로 바꿔도 돼?') is None
    assert inserted == ['']  # 못 정하면 대상 없이 만든다. 고를 부품은 그래프의 '대상 확인'이 필요할 때만 묻는다(#62)
    service, inserted = target_service(monkeypatch, PARTS)
    assert service.ensure_thread(1, str(uuid4()), 'test.net', {}, None, 'D9 바꿔도 돼?') == \
        '이 회로에 D9는 없어요. 넷리스트에서 다이오드 D1(1N4007), D3(SS34), D10(1N4148)를 찾았어요.'
    assert inserted == []  # 회로에 없는 기호면 코드가 답할 글만 돌려주고 분석 thread는 만들지 않는다
    service, inserted = target_service(monkeypatch, PARTS, locked='D1')
    assert service.ensure_thread(1, str(uuid4()), 'test.net', {}, None, 'D3도 볼까?') is None
    assert inserted == ['D1']  # 이미 고정한 대상이 있으면 다시 정하지 않는다(INSERT는 ON CONFLICT로 그대로)
    service, _ = target_service(monkeypatch, [{'ref': 'R1', 'value': '10k'}])
    with pytest.raises(HTTPException) as caught:
        service.ensure_thread(1, str(uuid4()), 'test.net', {}, None, '바꿔도 돼?')
    assert caught.value.status_code == 422


@pytest.mark.parametrize('method', ['message', 'resume'])
def test_legacy_led_analysis_is_blocked_before_graph_access(monkeypatch, method):
    from contextlib import contextmanager
    from types import SimpleNamespace

    @contextmanager
    def locked(*args):
        yield None, {'connections': {'parts': [{'ref': 'D3', 'value': 'STAT', 'description': 'Light emitting diode'}]}, 'target': 'D3', 'version': 1}

    service = object.__new__(Conversations)
    service.graph = SimpleNamespace(get_state=lambda *args: pytest.fail('Unsupported target must not reach the graph'))
    monkeypatch.setattr(service, 'locked', locked)
    monkeypatch.setattr(service, '_purge_expired', lambda: None)
    with pytest.raises(HTTPException) as caught:
        if method == 'message':
            service.message(1, 'old-thread', '대체 후보를 찾아 주세요.')
        else:
            service.resume(1, 'old-thread', {}, None, 1)
    assert caught.value.status_code == 422
    assert 'LED' in caught.value.detail


def fake_graph(saver, store):
    def judge(state):
        if '조건 질문' in state['question']:
            reply = interrupt({'question': '최대 입력 전압을 알려주세요.', 'missing': ['VIN_MAX'], 'role_choices': []})
            assert reply['answers']['VIN_MAX'] == '12'
        if '거절' in state['question']:
            return {'answer': '근거 없음', 'judgement': {}, 'refusal': {'code': 'not_found'}}
        return {'answer': '역할상 충분 [1]', 'judgement': {'roles': ['REVERSE_POLARITY'],
            'shown': [{'part': 'SS34', 'verdict': 'ROLE_SUFFICIENT'}]}}
    graph = StateGraph(AgentState)
    graph.add_node('read', read_input)
    graph.add_node('judge', judge)
    graph.add_edge(START, 'read')
    graph.add_edge('read', 'judge')
    graph.add_edge('judge', END)
    return graph.compile(checkpointer=saver, store=store)


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.setenv('ANALYSIS_MIN_INTERVAL_SECONDS', '0')
    dsn = os.getenv('TEST_THREAD_DATABASE_URL')
    if not dsn:
        pytest.skip('requires isolated TEST_THREAD_DATABASE_URL')
    if os.getenv('TEST_THREAD_BACKUP_CONTAINER'):
        from psycopg.conninfo import conninfo_to_dict
        info = conninfo_to_dict(dsn)
        if info.get('host') not in ('127.0.0.1', 'localhost') or not info.get('dbname', '').startswith('thread_test'):
            pytest.fail('Backup drill requires a disposable loopback thread_test DB before initialization', pytrace=False)
    initialize(dsn)
    with psycopg.connect(dsn) as conn:
        users = [conn.execute("INSERT INTO public.users(login_id,password_hash) VALUES (%s,'test-only') RETURNING id",
                 (f'thread-{uuid4()}@example.test',)).fetchone()[0] for _ in range(2)]
    app = Conversations(dsn, factory=fake_graph)
    try:
        yield app, users, dsn
    finally:
        app.close()
        with psycopg.connect(dsn) as conn:
            for user in users:
                conn.execute('DELETE FROM sojafit_agent.store WHERE prefix LIKE %s', (f'{user}.%',))  # 사용자 사실(namespace 첫 칸 = 사용자)
                conn.execute('DELETE FROM public.users WHERE id=%s', (user,))  # [왜] 프로젝트 → 대화 → 분석 thread가 CASCADE로 따라 지워진다
            # [왜] 서비스 전체 하루 토큰 카운터는 사용자와 무관한 한 행이다. 격리 시험 DB에서 시험마다 비워 다음 시험이 상한에 걸리지 않게 한다
            conn.execute("DELETE FROM sojafit_agent.analysis_service_usage WHERE day=(CURRENT_TIMESTAMP AT TIME ZONE 'UTC')::date")


def seed_thread(app, user, thread=None, connections=None, name='my.net'):
    """public.projects · circuits · threads 행을 만들고 thread UUID(문자열)를 돌려준다. sojafit_agent.threads는 ensure_thread가 만든다."""
    thread = str(thread or uuid4())
    with app.connection() as conn, conn.transaction():
        project = conn.execute("INSERT INTO public.projects(user_id,name,source_kind) VALUES (%s,%s,'upload') RETURNING id", (user, name)).fetchone()['id']
        conn.execute('INSERT INTO public.circuits(project_id,connections,source_sha256,parser_version) VALUES (%s,%s,%s,%s)',
                     (project, Jsonb(connections or parse_netlist(NET)), '0' * 64, 'test'))
        conn.execute('INSERT INTO public.threads(id,project_id) VALUES (%s,%s)', (thread, project))
    return thread


def make_thread(app, user, target='D1'):
    thread = seed_thread(app, user)
    app.ensure_thread(user, thread, 'my.net', parse_netlist(NET), target)
    return thread


def test_message_keeps_current_input_separate_from_unbounded_user_history(runtime, monkeypatch):
    """서비스 경계가 12개 임의 절단 없이 현재 질문과 이전 사용자 입력을 분리한다."""
    app, (owner, _), _ = runtime
    thread = make_thread(app, owner)
    seen = []

    def capture(_conn, _thread, inputs, _budget, _request_id=''):
        seen.append(inputs)

    monkeypatch.setattr(app, '_invoke', capture)
    for index in range(14):
        app.message(owner, thread, f'현재 질문 {index}', conditions=f'조건 {index}')

    assert len(seen) == 14
    assert seen[0]['conversation_history'] == []
    assert seen[0]['input'] == '사용 조건: 조건 0\n현재 질문 0'
    assert seen[13]['input'] == '사용 조건: 조건 13\n현재 질문 13'
    assert len(seen[13]['conversation_history']) == 13
    assert seen[13]['conversation_history'][0] == '사용 조건: 조건 0\n현재 질문 0'
    assert seen[13]['conversation_history'][-1] == '사용 조건: 조건 12\n현재 질문 12'
    assert '현재 질문 13' not in '\n'.join(seen[13]['conversation_history'])


def test_import_keeps_waiting_analysis_pinned_and_ensure_uses_pinned_circuit(runtime, monkeypatch):
    from backend import auth
    from backend.projects.repository import ProjectRepository
    app, (owner, _), dsn = runtime
    thread = make_thread(app, owner)
    before = app.message(owner, thread, '조건 질문')
    assert before['status'] == 'WAITING'
    monkeypatch.setattr(auth, 'connection', lambda: psycopg.connect(dsn))
    with psycopg.connect(dsn) as conn:
        project = conn.execute('SELECT project_id FROM public.threads WHERE id=%s', (thread,)).fetchone()[0]
    latest = {'parts': [{'ref': 'D9', 'value': 'SS14'}], 'nets': []}
    _, new_thread = ProjectRepository().import_netlist(owner, project, connections=latest, source_sha256='a' * 64, parser_version='test')
    app.ensure_thread(owner, thread, 'my.net', latest, 'D1')
    resumed = app.resume(owner, thread, {'VIN_MAX': '12'}, '', 1)
    assert resumed['status'] == 'DONE' and resumed['target'] == 'D1'
    assert app.graph.get_state(app.config(thread)).values['connections']['components'][0]['ref'] == 'D1'
    app.ensure_thread(owner, new_thread, 'my.net', latest, 'D9')
    with app.connection() as conn:
        assert app._owned(conn, owner, new_thread)['connections']['components'][0]['ref'] == 'D9'


def recorded_demo(monkeypatch, tmp_path, resume):
    """가짜 데모 기록(calls.jsonl은 비어 있고 outcomes.json에 질문 하나). 회로는 저장소의 데모 보드(breadboard_supply) D1이다."""
    import json
    from backend.services import demo
    calls, outcomes = tmp_path / 'calls.jsonl', tmp_path / 'outcomes.json'
    calls.write_text('', encoding='utf-8')
    question = {'id': 'demo-x', 'kind': '시험', 'circuit': '시험 회로', 'target': 'D1', 'conditions': '', 'question': '조건 질문',
                'netlist': 'data/circuits/collected/samples/breadboard_supply/converted/circuit.net', 'resume': resume}
    outcomes.write_text(json.dumps({'questions': [question]}, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setattr(demo, 'RECORDING', calls)
    monkeypatch.setattr(demo, 'OUTCOMES', outcomes)
    return question


def test_demo_replay_takes_only_recorded_first_questions_and_recorded_resume(runtime, monkeypatch, tmp_path):
    """키 없는 데모(DEMO_REPLAY=1): 기록한 회로 · 대상 · 질문만 새 대화의 첫 질문으로 받고, 재개는 기록한 답만 받는다. 기록이 없으면 503."""
    from backend.services import demo
    app, (a, _), _ = runtime
    app.mode = 'demo'  # [왜] 그래프는 가짜(fake_graph)로 두고 서비스의 데모 확인 자리만 본다. 재생 자체는 tests/services/test_demo_replay.py
    q = recorded_demo(monkeypatch, tmp_path, {'answers': {'VIN_MAX': '12'}, 'role': ''})
    circuit = demo.connections(q['netlist'])
    thread = seed_thread(app, a, connections=circuit)
    # [왜] #139: 다이오드가 아닌 부품(C1)과 LED(LED2)는 기록 대조 전에 지원 대상 검사가 거른다. 기록하지 않은 다이오드 대상은 tests/services/test_demo_replay.py가 본다
    for target, reason in (('C1', 'C1은 다이오드가 아니라서'), ('LED2', 'LED2는 LED라서')):
        with pytest.raises(HTTPException) as error:
            app.ensure_thread(a, thread, '프로젝트', circuit, target)
        assert error.value.status_code == 422 and reason in error.value.detail
    with pytest.raises(HTTPException) as error:
        app.ensure_thread(a, thread, '프로젝트', circuit, 'D1', question='기록에 없는 질문')  # React run은 스트림 전에 여기서 거른다
    assert error.value.status_code == 422
    app.ensure_thread(a, thread, '프로젝트', circuit, 'D1', question='조건 질문')
    with pytest.raises(HTTPException) as error:
        app.message(a, thread, '기록에 없는 질문')
    assert error.value.status_code == 422 and app.detail(a, thread)['version'] == 0
    assert app.message(a, thread, '조건 질문')['status'] == 'WAITING'
    with pytest.raises(HTTPException) as error:
        app.resume(a, thread, {'VIN_MAX': '15'}, '', 1)  # 기록과 다른 답은 프롬프트가 달라 재생할 수 없다
    assert error.value.status_code == 422 and 'VIN_MAX=12' in error.value.detail
    assert app.resume(a, thread, {'VIN_MAX': '12'}, '', 1)['status'] == 'DONE'
    with pytest.raises(HTTPException) as error:
        app.message(a, thread, '조건 질문')  # 같은 대화의 두 번째 질문은 '이전 사용자 입력'이 붙어 기록과 다르다
    assert error.value.status_code == 422 and app.detail(a, thread)['version'] == 1
    monkeypatch.setattr(demo, 'OUTCOMES', tmp_path / 'missing.json')
    with pytest.raises(HTTPException) as error:
        app.ensure_thread(a, thread, '프로젝트', circuit, 'D1')
    assert error.value.status_code == 503 and 'recordings' in error.value.detail


@pytest.mark.parametrize('mode', ['live', 'demo'])
def test_graph_uses_card_tools_with_one_chat_and_keeps_their_attributes(monkeypatch, mode):
    """[왜] 사양 표를 버리고 카드 도구가 기본이다(ADR 0016). timed_tool로 감싸도 판정이 getattr로 찾는 prefetch · also_read가 남아야 한다.
    데모 재생은 같은 조립에서 chat 하나만 재생 chat으로 바꿔 카드 읽기까지 같은 chat을 쓰고, 기록처럼 Store를 넘기지 않는다."""
    from contextlib import ExitStack
    from backend.graph import mcp_retriever
    from backend.multi_agent import build
    from backend.rag import card_find, card_specs
    from backend.services import demo, llm

    searched = []
    class Mcp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def __call__(self, query, *, parts=None, k=5): return searched.append((query, parts, k)) or ['card']
        def check(self, parts, revisions): return {'parts': {}, 'revisions': {}}
    def specs(part, codes=None): return ['row']
    specs.prefetch, specs.doc_rows = (lambda parts, codes: None), (lambda part, codes=None: [])
    def find(*a, **k): return ['part']
    find.also_read = lambda codes: None
    def replay(node, system, user, schema): raise AssertionError('조립만 본다')
    seen, chats = {}, []
    monkeypatch.setattr(demo, 'service_chat', lambda: replay)
    monkeypatch.setattr(mcp_retriever, 'McpRetriever', Mcp)
    monkeypatch.setattr(card_specs, 'default_specs', lambda chat=None: chats.append(chat) or specs)
    monkeypatch.setattr(card_find, 'default_find', lambda chat=None: chats.append(chat) or find)
    monkeypatch.setattr(build, 'build_graph', lambda **kw: seen.update(kw) or 'graph')
    app = Conversations.__new__(Conversations)  # [왜] DB 없이 조립만 본다
    app.mode, app.stack, app.saver, app.store = mode, ExitStack(), None, 'store'
    assert app._graph() == 'graph'
    want = replay if mode == 'demo' else llm.node_chat
    assert seen['chat'] is want and chats == [want, want]
    assert seen['store'] == (None if mode == 'demo' else 'store')
    assert seen['specs']('SS34') == ['row'] and seen['specs'].prefetch is specs.prefetch
    assert seen['find']() == ['part'] and seen['find'].also_read is find.also_read
    # [왜] 검색도 MCP 도구(search_corpus)로 부른다(2026-12-03, Marvia 방식). 검색기가 같은 MCP 연결로 가는지 본다
    assert seen['retriever']('1N5817 VRRM', parts=['1N5817'], k=20) == ['card'] and searched == [('1N5817 VRRM', ['1N5817'], 20)]


def test_replay_needs_demo_mode_and_demo_mode_alone_keeps_the_real_llm(monkeypatch):
    from backend.services import demo
    monkeypatch.setenv('DEMO_MODE', '1'); monkeypatch.delenv('DEMO_REPLAY', raising=False)
    assert not demo.enabled()  # [왜] DEMO_MODE=1만 켠 평가 · 실제 모델 확인은 실제 LLM을 그대로 쓴다
    monkeypatch.setenv('DEMO_REPLAY', '1')
    assert demo.enabled()
    monkeypatch.setenv('DEMO_MODE', '0')
    with pytest.raises(ValueError):
        demo.enabled()


def test_analysis_events_are_owned_content_free_and_separate_resume_wait(runtime, monkeypatch):
    from backend.services import langfuse_prompts
    app, (a, b), dsn = runtime
    monkeypatch.setattr(langfuse_prompts, 'publish_analysis_trace', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('private-key')))
    thread = make_thread(app, a)
    app.message(a, thread, '조건 질문', request_id='request-1')
    app.resume(a, thread, {'VIN_MAX':'12'}, '', 1, request_id='request-2')
    events = app.detail(a, thread)['events']
    assert len(events) == 2 and {e['status'] for e in events} == {'WAITING','DONE'}
    assert {e['request_id'] for e in events} == {'request-1','request-2'}
    assert all(e['version'] == 1 and e['elapsed_ms'] >= 0 and e['trace_delivery'] == 'failed' for e in events)
    assert all(e['stages'] for e in events)
    assert '조건 질문' not in str(events) and 'private-key' not in str(events)
    with pytest.raises(HTTPException):
        app.detail(b, thread)


def test_model_call_trace_shares_trace_id_with_analysis_metadata(runtime, monkeypatch):
    """[왜] 모델 호출별 추적이 analysis-metadata와 같은 trace_id(analysis_events.trace_id) 아래 묶인다."""
    from backend.services import langfuse_prompts, service_trace
    app, (a, _), _ = runtime
    given, published = [], []
    monkeypatch.setattr(service_trace, 'callbacks', lambda trace_id, thread, mode: given.append((trace_id, str(thread), mode)) or ([], {}))
    monkeypatch.setattr(langfuse_prompts, 'publish_analysis_trace', lambda user, thread, event: published.append(event['trace_id']) or 'queued')
    thread = make_thread(app, a)
    app.message(a, thread, '조건 질문', request_id='request-1')
    assert len(given) == 1 and given[0][1:] == (str(thread), app.mode) and published == [given[0][0]]


def test_resume_sends_no_approved_cases_and_new_threads_keep_user_input_out_of_models(runtime, monkeypatch):
    """[왜] 승인 사례는 장기 기억이 아니라 승인 기록이다(11-09). 새 분석 · 재개의 모델 입력에는 어느 사용자의 이전 사례도 들어가지 않는다."""
    from backend.graph.memory import memory_context, memory_sources
    from backend.multi_agent.build import build_graph
    from backend.multi_agent.contracts import Plan, Task
    from backend.services import llm
    app, (a, b), _ = runtime
    seen = []
    def interrupted(state):
        interrupt({'missing':['VIN_MAX'],'role_choices':[]})
        seen.append((memory_context(state['approved_memories']), memory_sources(state['approved_memories'])))
        return {'answer':'재개됨','judgement':{}}
    graph = StateGraph(AgentState); graph.add_node('read', read_input); graph.add_node('work',interrupted)
    graph.add_edge(START,'read'); graph.add_edge('read','work'); graph.add_edge('work',END)
    app.graph = graph.compile(checkpointer=app.saver, store=app.store)
    thread = make_thread(app, a); app.message(a, thread, '조건 질문')
    assert app.graph.get_state(app.config(thread)).values['approved_memories'] == []
    app.resume(a, thread, {'VIN_MAX':'12'}, '', 1)
    assert seen == [('',set())]

    for user, marker in ((a, 'PRIVATE_A_CASE'), (b, 'PRIVATE_B_CASE')):
        old = make_thread(app, user)
        app.graph.update_state(app.config(old), {'answer': marker})
    prompts = []
    def chat(node, system, user, schema, **kwargs):
        prompts.append(user)
        if node == 'supervisor':
            return Plan(next='tasks', question_type='role', tasks=[Task(id=1, agent='docs', kind='role', goal='explain role')])
        return schema(grade='enough', answer='현재 회로에서 다시 확인합니다 [넷리스트].', memory_refs=[])
    monkeypatch.setattr(llm, 'node_chat', chat)
    app.graph = build_graph(chat=chat, retriever=lambda *args, **kwargs: [], checkpointer=app.saver, store=app.store)
    fresh = make_thread(app, a)
    result = app.message(a, fresh, 'D1 역할과 과거 사례를 설명해줘')
    assert prompts and all('PRIVATE_' not in prompt for prompt in prompts)
    assert result['consulted_memories'] == result['referenced_memories'] == []
    assert app.graph.get_state(app.config(fresh)).values['approved_memories'] == []


def test_readiness_checks_current_schema_and_permissions(runtime, monkeypatch):
    from psycopg.conninfo import make_conninfo
    app, _, _ = runtime
    app.readiness()
    monkeypatch.setattr(app, 'dsn', make_conninfo(app.dsn, options='-c search_path=pg_catalog'))
    with pytest.raises(psycopg.errors.UndefinedTable):
        app.readiness()


def test_circuitless_conversation_runs_without_a_target_then_adopts_the_attached_circuit(runtime, monkeypatch):
    """회로 없이 시작한 대화(버전 0): 대상 없이(빈 글자) 분석하고, 같은 대화에 넷리스트를 붙이면 그 회로로 대상을 정한다(SPEC 8.9)."""
    from backend import auth
    from backend.conversations.repository import ConversationRepository
    from backend.projects.repository import ProjectRepository
    app, (a, b), dsn = runtime
    thread = str(uuid4())
    with app.connection() as conn, conn.transaction():
        project = conn.execute("INSERT INTO public.projects(user_id,name,source_kind) VALUES (%s,'회로 없는 질문','upload') RETURNING id", (a,)).fetchone()['id']
        conn.execute('INSERT INTO public.threads(id,project_id) VALUES (%s,%s)', (thread, project))
    assert app.ensure_thread(a, thread, '', {}, None, question='1N4148 역전압 몇 V야?') is None
    done = app.message(a, thread, '1N4148 역전압 몇 V야?')
    assert done['status'] == 'DONE' and done['target'] == ''
    state = app.graph.get_state(app.config(thread)).values
    assert state['target'] == '' and state['target_part'] == {}
    for call, status in ((lambda: app.ensure_thread(a, thread, '', {}, 'D1'), 422),  # 회로에 없는 부품
                         (lambda: app.ensure_thread(b, thread, '', {}, None), 404), (lambda: app.message(b, thread, '판정'), 404)):
        with pytest.raises(HTTPException) as error:
            call()
        assert error.value.status_code == status
    monkeypatch.setattr(auth, 'connection', lambda: psycopg.connect(dsn))
    _, same = ProjectRepository().import_netlist(a, project, connections=parse_netlist(NET), source_sha256='a' * 64,
                                                 parser_version='test', thread_id=thread)
    assert same == thread
    detail = ConversationRepository().thread_detail(a, thread)
    assert detail['target_ref'] is None and detail['target_locked'] is False and detail['circuit_version'] == 1
    assert app.ensure_thread(a, thread, '', {}, None, question='D1을 SS14로 바꿔도 돼?') is None
    result = app.message(a, thread, 'D1을 SS14로 바꿔도 돼?')
    assert result['target'] == 'D1' and app.graph.get_state(app.config(thread)).values['target_part']['ref'] == 'D1'


def test_two_diode_conversation_asks_the_target_after_the_plan_and_resumes_on_the_real_graph(runtime):
    """지원 다이오드가 둘이면 대상 없이 분석 thread를 만들고, 실제 멀티 그래프(가짜 LLM)의 '대상 확인'이 계획 뒤에 묻는다.
    고른 부품을 고정하고 재개하면 Supervisor를 다시 부르지 않고 그 부품으로 답한다(#62)."""
    from backend.multi_agent.agents.docs import DocsAnswer
    from backend.multi_agent.build import build_graph
    from backend.multi_agent.contracts import Plan, Task
    app, (a, _), _ = runtime
    calls, replies = [], {'supervisor': [Plan(question_type='rating', next='tasks', tasks=[Task(id=1, agent='docs', kind='rating', goal='VRRM', query='diode VRRM')])],
                          'docs_answer': [DocsAnswer(grade='enough', answer='VRRM은 40 V이다 [7].')]}
    chat = lambda node, system, user, schema: calls.append(node) or replies[node].pop(0)
    doc = {'chunk_id': 7, 'file': 'a.pdf', 'page': 1, 'content': 'VRRM 40 V', 'table': None, 'doc_parts': []}
    app.graph = build_graph(chat=chat, retriever=lambda q, parts=None: [doc], checkpointer=app.saver, store=app.store)
    circuit = {'components': [{'ref': 'D1', 'value': 'SS34'}, {'ref': 'D2', 'value': 'SS34'}],
               'nets': [{'name': 'VIN', 'nodes': [{'ref': 'D1', 'pin': '1'}, {'ref': 'D2', 'pin': '1'}]}]}
    thread, question = seed_thread(app, a, connections=circuit), '다이오드 역전압 몇 V야?'
    assert app.ensure_thread(a, thread, '', {}, None, question=question) is None
    asked = app.message(a, thread, question)
    assert asked['target'] == '' and asked['interrupt']['target_choices'] == [{'ref': 'D1', 'value': 'SS34'}, {'ref': 'D2', 'value': 'SS34'}]
    app.ensure_thread(a, thread, '', {}, 'D2')  # API 재개가 고른 부품을 먼저 고정한다
    done = app.resume(a, thread, {}, '', asked['version'])
    assert done['status'] == 'DONE' and done['target'] == 'D2' and done['answer'].startswith('VRRM은 40 V')
    assert calls == ['supervisor', 'docs_answer'] and app.graph.get_state(app.config(thread)).values['target_part']['ref'] == 'D2'
    assert [m['content'] for m in done['messages'] if m['role'] == 'user'] == [question, '선택한 부품: D2']


def test_react_thread_maps_to_one_owned_analysis_thread_with_fixed_target(runtime):
    """React 정규화 회로(parts)로 같은 UUID의 분석 thread를 만들고, 대상 고정 · 소유권 · 원본 미저장을 지킨다."""
    app, (a, b), dsn = runtime
    react = {'parts': [{'ref': 'D1', 'value': 'SS34', 'footprint': ''}, {'ref': 'D2', 'value': 'SS14', 'footprint': ''}],
             'nets': [{'code': '1', 'name': 'VCC', 'nodes': [{'ref': 'D1', 'pin': '1'}, {'ref': 'D2', 'pin': '1'}]}]}
    thread = seed_thread(app, a, connections={'components': react['parts'], 'nets': react['nets']}, name='프로젝트')
    with pytest.raises(HTTPException) as error:
        app.ensure_thread(a, thread, '프로젝트', react, 'U9')
    assert error.value.status_code == 422
    for _ in range(2):  # 같은 대상의 다음 run은 행을 더 만들지 않는다
        app.ensure_thread(a, thread, '프로젝트', react, 'D1')
    with pytest.raises(HTTPException) as error:
        app.ensure_thread(a, thread, '프로젝트', react, 'D2')
    assert error.value.status_code == 409 and error.value.detail == '대상 부품을 바꾸려면 새 대화를 시작하세요.'
    with pytest.raises(HTTPException) as error:
        app.ensure_thread(b, thread, '프로젝트', react, 'D1')
    assert error.value.status_code == 404
    result = app.message(a, thread, '판정')
    assert result['status'] == 'DONE' and result['filename'] == '프로젝트'
    with psycopg.connect(dsn) as conn:
        rows = conn.execute('SELECT id, user_id, target FROM sojafit_agent.threads WHERE user_id=%s', (a,)).fetchall()
        # [왜] 분석 서비스는 회로 사본을 두지 않는다(회로는 public.circuits 한 벌)
        assert conn.execute("SELECT to_regclass('sojafit_agent.circuits')").fetchone()[0] is None
    assert rows == [(UUID(thread), a, 'D1')]


def test_react_run_and_resume_go_through_analysis_service(runtime, monkeypatch):
    """React run · 재개 HTTP가 실제 분석 서비스(가짜 그래프)의 checkpoint · 버전으로 이어진다."""
    from fastapi.testclient import TestClient
    from backend import auth
    from backend.api.conversations import repository
    from backend.main import app as api
    app, (a, _), _ = runtime
    thread, run, saved = seed_thread(app, a), str(uuid4()), {}
    class Repo:
        def get_thread(self, user, thread_id):
            return thread_id, 1, {'parts': [{'ref': 'D1', 'value': 'SS34'}], 'nets': [{'code': '1', 'name': 'VCC', 'nodes': [{'ref': 'D1', 'pin': '1'}]}]}, 'react'
        def start(self, user, thread_id, data): return run, {}
        def get_run(self, user, run_id): return {'id': run, 'thread_id': thread, 'status': saved['status'], 'safe_result': saved['result']}
        def resume(self, *args): pass
        def finish(self, user, thread_id, run_id, status, result): saved.update(status=status, result=result)
    monkeypatch.setenv('AUTH_ORIGIN', 'http://localhost:8000')
    api.state.conversations = app
    api.dependency_overrides[auth.current_user_id] = lambda: a
    api.dependency_overrides[repository] = lambda: Repo()
    origin = {'Origin': 'http://localhost:8000'}
    try:
        with TestClient(api) as client:
            first = client.post(f'/api/threads/{thread}/runs', headers=origin, json={'question': '조건 질문', 'target_ref': 'D1'})
            assert 'event: requires_input' in first.text and saved['result']['interrupt']['missing'] == ['VIN_MAX']
            rejected = client.post(f'/api/runs/{run}/resume', headers=origin, json={'answers': {'WRONG_KEY': '12'}})
            assert rejected.status_code == 422 and saved['status'] == 'requires_input'
            assert app.detail(a, thread)['interrupt']['missing'] == ['VIN_MAX']
            done = client.post(f'/api/runs/{run}/resume', headers=origin, json={'answers': {'VIN_MAX': '12'}})
            assert 'event: completed' in done.text and saved['result']['answer'] == '역할상 충분 [1]'
    finally:
        api.dependency_overrides.clear()
        del api.state.conversations
    detail = app.detail(a, thread)
    assert detail['version'] == 1


def test_other_user_cannot_access_thread_or_resume(runtime):
    app, (a, b), _ = runtime
    thread = make_thread(app, a)
    assert app.threads(b) == []
    for call in (lambda: app.detail(b, thread), lambda: app.message(b, thread, '판정해줘'), lambda: app.resume(b, thread, {}, '', 0)):
        with pytest.raises(HTTPException) as error:
            call()
        assert error.value.status_code == 404
    assert app.detail(a, thread)['version'] == 0


def test_checkpoint_history_and_interrupt_survive_runtime_reconnection(runtime):
    app, (a, _), dsn = runtime
    thread = make_thread(app, a)
    other = make_thread(app, a)
    pending = app.message(a, thread, '조건 질문')
    assert pending['interrupt']['missing'] == ['VIN_MAX']
    app.close()
    reopened = Conversations(dsn, factory=fake_graph)
    try:
        assert reopened.detail(a, thread)['interrupt']['question']
        with pytest.raises(HTTPException) as stale:
            reopened.resume(a, thread, {'VIN_MAX': '12'}, '', pending['version'] + 1)
        assert stale.value.status_code == 409
        result = reopened.resume(a, thread, {'VIN_MAX': '12'}, '', pending['version'])
        assert result['answer'] == '역할상 충분 [1]'
        assert reopened.detail(a, other)['messages'] == []
        assert len(reopened.detail(a, thread)['messages']) >= 2
    finally:
        reopened.close()


def test_thread_lock_rejects_concurrent_write_and_refusal_is_a_finished_answer(runtime):
    app, (a, _), dsn = runtime
    thread = make_thread(app, a)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute('SELECT pg_advisory_lock(hashtextextended(%s,0))', (thread,))
        try:
            with pytest.raises(HTTPException) as error:
                app.message(a, thread, '판정')
            assert error.value.status_code == 409
        finally:
            conn.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))', (thread,))
    result = app.message(a, thread, '거절')
    assert result['status'] == 'DONE' and result['answer'] == '근거 없음'


def test_daily_reservations_are_atomic_across_requests_and_users(runtime, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    app, (a, b), dsn = runtime
    monkeypatch.setenv('ANALYSIS_DAILY_USD', '0.03')
    budgets = [app._budget(a), app._budget(a)]
    def reserve(budget):
        try:
            budget.reserve('x', output_tokens=0)
            return True
        except HTTPException as exc:
            assert exc.status_code == 429
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(reserve, budgets)) == [False, True]
    assert reserve(app._budget(b))
    with psycopg.connect(dsn) as conn:
        rows = conn.execute('SELECT reserved_usd FROM sojafit_agent.analysis_usage WHERE user_id IN (%s,%s)', (a, b)).fetchall()
    assert len(rows) == 2 and all(0 < float(row[0]) <= 0.03 for row in rows)


def test_daily_token_caps_per_user_and_service_reject_before_external_call(runtime, monkeypatch):
    """하루 토큰 상한(사용자 · 서비스 상수): USD 예약과 같은 위쪽 경계 토큰을 두 행에 원자적으로 더하고, 넘으면 호출 전 429다."""
    from fastapi.testclient import TestClient
    from backend import auth
    from backend.api.conversations import repository
    from backend.conversations import memory_service as ms
    from backend.main import app as api
    from backend.services import llm
    app, (a, b), dsn = runtime
    external, per_call = [], 100 + ms.TOKEN_MARGIN + 50
    def node(state):
        for _ in range(2):
            llm._evaluation_budget.get().reserve('x' * 100, output_tokens=50)
            external.append(state['question'])  # 실제 모델 호출 자리. 예약이 막히면 여기에 오지 않는다
        return {'answer': '역할상 충분 [1]', 'judgement': {}}
    graph = StateGraph(AgentState)
    graph.add_node('read', read_input)
    graph.add_node('call', node)
    graph.add_edge(START, 'read')
    graph.add_edge('read', 'call')
    graph.add_edge('call', END)
    app.graph = graph.compile(checkpointer=app.saver)
    today = "(CURRENT_TIMESTAMP AT TIME ZONE 'UTC')::date"
    def usage(user):
        with psycopg.connect(dsn) as conn:
            return conn.execute(f'SELECT reserved_tokens,reserved_usd FROM sojafit_agent.analysis_usage WHERE user_id=%s AND day={today}', (user,)).fetchone()
    def service(value=None):
        with psycopg.connect(dsn) as conn:
            if value is not None:
                conn.execute(f'INSERT INTO sojafit_agent.analysis_service_usage(day,reserved_tokens) VALUES ({today},%s) '
                             'ON CONFLICT(day) DO UPDATE SET reserved_tokens=EXCLUDED.reserved_tokens', (value,))
            return conn.execute(f'SELECT reserved_tokens FROM sojafit_agent.analysis_service_usage WHERE day={today}').fetchone()[0]
    def refused(user, question, text):
        with pytest.raises(HTTPException) as error:
            app.message(user, make_thread(app, user), question)
        assert error.value.status_code == 429 and text in error.value.detail

    # 정상: 호출 2번의 예약 토큰이 사용자 · 서비스 행에 같게 쌓이고, USD 예약은 같은 위쪽 경계(입력 바이트 + 여유)로 계산된다
    before = service(0)
    assert app.message(b, make_thread(app, b), '정상')['status'] == 'DONE'
    tokens, usd = usage(b)
    assert tokens == 2 * per_call and service() == before + 2 * per_call
    assert abs(float(usd) - 2 * ((per_call - 50) * 0.000003 + 50 * 0.000015)) < 1e-9

    # 사용자 상한: 한 번 자리만 남으면 첫 호출만 나가고 둘째는 호출 전 429, 서비스 행은 첫 호출만큼만 오른다
    with psycopg.connect(dsn) as conn:
        conn.execute(f"INSERT INTO sojafit_agent.analysis_usage(user_id,day,next_allowed,reserved_tokens) VALUES (%s,{today},CURRENT_TIMESTAMP,%s)",
                     (a, ms.USER_DAILY_TOKENS - per_call))
    before, external[:] = service(), []
    user_cap = f'{ms.USER_DAILY_TOKENS:,} 토큰'
    service_cap = f'{ms.SERVICE_DAILY_TOKENS:,} 토큰'
    refused(a, '사용자 상한 도중', user_cap)
    assert external == ['사용자 상한 도중'] and usage(a)[0] == ms.USER_DAILY_TOKENS and service() == before + per_call
    refused(a, '사용자 상한 입장', user_cap)  # 다 찬 뒤에는 입장에서 막아 질문 버전도 오르지 않는다
    assert external == ['사용자 상한 도중'] and app.threads(a)[0]['version'] == 0
    app.admission(b)  # 다른 사용자는 막지 않는다

    # 서비스 상한: 사용자 자리는 있어도 서비스 행이 넘치면 429이고, 그 호출의 사용자 행 차감도 되돌린다
    service(ms.SERVICE_DAILY_TOKENS - per_call - 100)
    mine = usage(b)[0]
    refused(b, '서비스 상한 도중', service_cap)
    assert external[-1] == '서비스 상한 도중' and external.count('서비스 상한 도중') == 1
    assert usage(b)[0] == mine + per_call and service() == ms.SERVICE_DAILY_TOKENS - 100
    refused(b, '서비스 상한 입장', service_cap)
    assert '서비스 상한 입장' not in external

    # React run은 스트림 · run 행 전에 공통 오류 429로 끝난다
    class Repo:
        def __getattr__(self, name):
            pytest.fail('token cap must refuse before the repository is used')
    monkeypatch.setenv('AUTH_ORIGIN', 'http://localhost:8000')
    api.state.conversations = app
    api.dependency_overrides[auth.current_user_id] = lambda: b
    api.dependency_overrides[repository] = lambda: Repo()
    try:
        with TestClient(api) as client:
            response = client.post(f'/api/threads/{uuid4()}/runs', headers={'Origin': 'http://localhost:8000'},
                                   json={'question': '서비스 상한 React', 'target_ref': 'D1'})
    finally:
        api.dependency_overrides.clear()
        del api.state.conversations
    assert response.status_code == 429 and response.json()['error']['code'] == 'LIMIT_EXCEEDED'
    assert service_cap in response.json()['error']['message']


def test_rate_limit_rejects_before_changing_thread_version(runtime, monkeypatch):
    app, (a, _), _ = runtime
    monkeypatch.setenv('ANALYSIS_MIN_INTERVAL_SECONDS', '60')
    thread = make_thread(app, a)
    app.message(a, thread, '판정')
    with pytest.raises(HTTPException) as error:
        app.message(a, thread, '새 질문')
    assert error.value.status_code == 429
    assert app.detail(a, thread)['version'] == 1


def test_eight_parallel_threads_share_daily_budget_without_mixing(runtime, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from backend.services import llm
    app, (a, b), dsn = runtime
    monkeypatch.setenv('ANALYSIS_DAILY_USD', '0.08')
    threads = [make_thread(app, a) for _ in range(8)]
    barrier, invoke = Barrier(8), app.graph.invoke
    def charged(inputs, config):
        llm._evaluation_budget.get().reserve('x', output_tokens=0)
        return invoke(inputs, config)
    monkeypatch.setattr(app.graph, 'invoke', charged)
    def send(thread):
        barrier.wait(timeout=10)
        try:
            return app.message(a, thread, thread)['status']
        except HTTPException as error:
            assert error.status_code == 429
            return 'LIMIT'
    with ThreadPoolExecutor(max_workers=8) as pool:
        states = list(pool.map(send, threads))
    assert 1 <= states.count('DONE') <= 3 and set(states) <= {'DONE', 'LIMIT'}
    for thread, status in zip(threads, states):
        detail = app.detail(a, thread)
        assert all(m['content'] not in set(threads)-{thread} for m in detail['messages'])
        if status == 'DONE':
            assert detail['status'] == 'DONE' and detail['messages'][0]['content'] == thread
        elif not detail['messages']:
            assert detail['version'] == 0  # 입장 단계의 429는 질문 저장 전에 거부한다.
    with psycopg.connect(dsn) as conn:
        reserved = conn.execute('SELECT reserved_usd FROM sojafit_agent.analysis_usage WHERE user_id=%s', (a,)).fetchone()[0]
    assert 0 < float(reserved) <= 0.08
    assert app.threads(b) == []


def test_dump_restore_preserves_owned_threads_and_pending_resume(runtime):
    import json, subprocess, time
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    from psycopg import sql
    container = os.getenv('TEST_THREAD_BACKUP_CONTAINER')
    if not container:
        pytest.skip('requires explicit disposable local TEST_THREAD_BACKUP_CONTAINER')
    app, (a, b), dsn = runtime
    info = conninfo_to_dict(dsn)
    assert info['host'] in ('127.0.0.1', 'localhost') and info['dbname'].startswith('thread_test')
    ports = json.loads(subprocess.check_output(['docker','inspect','--format','{{json .NetworkSettings.Ports}}',container], timeout=10))
    assert any(p['HostIp']=='127.0.0.1' and p['HostPort']==info['port'] for p in ports['5432/tcp'])
    done, waiting = make_thread(app, a), make_thread(app, a)
    app.message(a, done, '완료 원본')
    app.message(a, waiting, '조건 질문')
    before = app.threads(a)
    start = time.monotonic()
    dump = subprocess.run(['docker','exec',container,'pg_dump','-U',info['user'],'-d',info['dbname'],'-Fc','--no-owner','--no-acl'], capture_output=True, timeout=30)
    assert dump.returncode == 0 and 0 < len(dump.stdout) < 256*1024*1024
    dump_seconds = time.monotonic()-start
    target = 'thread_restore_' + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(target)))
        try:
            start = time.monotonic()
            restored = subprocess.run(['docker','exec','-i',container,'pg_restore','-U',info['user'],'-d',target,'--no-owner','--no-acl','--exit-on-error'], input=dump.stdout, capture_output=True, timeout=60)
            assert restored.returncode == 0
            restore_seconds = time.monotonic()-start
            copy = Conversations(make_conninfo(dsn, dbname=target), factory=fake_graph)
            try:
                assert copy.threads(a) == before and copy.threads(b) == []
                with pytest.raises(HTTPException) as error:
                    copy.detail(b, done)
                assert error.value.status_code == 404
                assert copy.detail(a, done)['status'] == 'DONE'
                assert copy.detail(a, waiting)['status'] == 'WAITING'
                assert copy.resume(a, waiting, {'VIN_MAX':'12'}, '', 1)['status'] == 'DONE'
                assert app.detail(a, waiting)['status'] == 'WAITING'
            finally:
                copy.close()
            print(json.dumps({'backup_bytes':len(dump.stdout),'dump_seconds':round(dump_seconds,3),'restore_seconds':round(restore_seconds,3)}))
        finally:
            admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(target)))


def test_deadline_rejects_result_and_logs_only_safe_metadata(runtime, caplog):
    from backend.services import llm
    app, (a, _), _ = runtime
    def expire(state):
        budget = llm._evaluation_budget.get()
        budget.started -= budget.max_seconds + 1
        return {'answer': 'synthetic result', 'judgement': {'shown':[{'part':'SS34'}]}}
    graph = StateGraph(AgentState)
    graph.add_node('read', read_input)
    graph.add_node('expire', expire)
    graph.add_edge(START, 'read')
    graph.add_edge('read', 'expire')
    graph.add_edge('expire', END)
    app.graph = graph.compile(checkpointer=app.saver)
    thread = make_thread(app, a)
    with pytest.raises(HTTPException) as error:
        app.message(a, thread, 'PRIVATE_CONDITION', request_id='synthetic-request-id')
    detail=app.detail(a,thread)
    assert detail['status']=='FAILED' and not detail['answer']
    assert error.value.status_code == 504 and error.value.detail == '답변 시간이 너무 길어져 멈췄어요. 질문을 나눠 다시 시도해 주세요.'
    record = next(r for r in caplog.records if r.name == 'backend.conversations' and r.getMessage() == 'analysis_failed')
    assert record.request_id == 'synthetic-request-id' and record.error_type == 'EvaluationLimitError'
    assert 'PRIVATE_CONDITION' not in str(vars(record))


def test_planned_judge_subgraph_resumes_from_postgres_without_approved_cases(runtime, monkeypatch):
    from backend.multi_agent.build import build_graph
    from backend.multi_agent.contracts import Plan, Task
    app, (a, _), dsn = runtime
    source = make_thread(app, a)
    app.message(a, source, '판정')
    app.graph.update_state(app.config(source), {'answer': 'MEMORY_FOR_JUDGE'})
    calls = []
    def chat(node, system, user, schema):
        calls.append(node)
        assert 'MEMORY_FOR_JUDGE' not in user
        if node == 'supervisor':
            return Plan(next='tasks', question_type='candidate_judge', tasks=[
                Task(id=1, agent='judge', kind='candidate_judge', goal='judge SS34')])
        assert node == 'judge_read'
        # [왜] 후보가 원래 부품(SS34)과 같으면 묻지 않고 동일품으로 끝난다(#65, 11-17). 되묻기 · 재개를 보려면 다른 품번이어야 한다
        return schema(role='R01', original_part='SS34', candidates=['SS26H'])
    def factory(saver, store):
        return build_graph(chat=chat, retriever=lambda *args, **kwargs: [], judge_enabled=True,
                           specs=lambda *args, **kwargs: [], find=lambda *args, **kwargs: [],
                           checkpointer=saver, store=store)
    app.graph = factory(app.saver, app.store)
    thread = make_thread(app, a)
    pending = app.message(a, thread, 'SS34를 판정해줘')
    assert pending['status'] == 'WAITING' and pending['interrupt']['missing']
    assert calls.count('judge_read') == 1
    app.close()
    reopened = Conversations(dsn, factory=factory)
    try:
        assert reopened.detail(a, thread)['interrupt'] == pending['interrupt']
        result = reopened.resume(a, thread, {}, '', pending['version'])
        assert result['status'] == 'DONE'
        assert calls.count('judge_read') == 1
    finally:
        reopened.close()


def test_completed_checkpoint_reconciles_failed_metadata_without_duplicate_answer(runtime, monkeypatch):
    app, (a, _), _ = runtime
    thread = make_thread(app, a)
    finish = app._finish
    calls = []
    def fail_once(*args):
        calls.append(1)
        if len(calls) == 1:
            raise psycopg.OperationalError('synthetic metadata failure')
        return finish(*args)
    monkeypatch.setattr(app, '_finish', fail_once)
    with pytest.raises(HTTPException):
        app.message(a, thread, '판정')
    detail = app.detail(a, thread)
    assert detail['status'] == 'DONE'
    assert sum(m['role'] == 'assistant' for m in detail['messages']) == 1
    assert app.detail(a, thread)['messages'] == detail['messages']


def test_private_schema_is_closed_to_other_roles(runtime):
    from psycopg import sql
    _, _, dsn = runtime
    with psycopg.connect(dsn) as conn:
        role = 'probe_' + uuid4().hex
        conn.execute(sql.SQL('CREATE ROLE {} NOLOGIN').format(sql.Identifier(role)))
        conn.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(role)))
        assert not conn.execute("SELECT has_schema_privilege(current_user,'sojafit_agent','USAGE')").fetchone()[0]
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute('SELECT * FROM sojafit_agent.threads')
        conn.rollback()


def test_enabled_app_lifespan_opens_and_closes_real_persistence(runtime, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.main import app
    _, _, dsn = runtime
    monkeypatch.setenv('DATABASE_URL', dsn)
    monkeypatch.setenv('THREADS_ENABLED', '1')
    monkeypatch.setenv('DEMO_MODE', '1')
    monkeypatch.setenv('AUTH_SECRET', 'local-lifespan-test-secret-32-bytes-long')
    with TestClient(app) as client:
        assert client.get('/health').status_code == 200
        assert app.state.conversations.graph.store is app.state.conversations.store
    assert not hasattr(app.state, 'conversations')


def test_warm_builds_both_indexes_and_swallows_failures_without_leaking_detail(monkeypatch, caplog):
    """점검 C #1: 시작 때 데몬 스레드가 검색 색인과 MCP 품번 색인을 미리 만든다. 실패해도 서버는 뜨고, 로그에는 오류 종류만 남는다."""
    from types import SimpleNamespace
    from backend.rag import retrieve
    calls = []
    svc = Conversations.__new__(Conversations)
    svc.mcp = SimpleNamespace(check=lambda parts, revisions: calls.append(('mcp', parts, revisions)))
    monkeypatch.setattr(retrieve, 'warmup', lambda: calls.append('bm25'))
    svc.warm()
    assert calls == ['bm25', ('mcp', [], [])]

    svc.mcp = None  # factory로 만든 그래프(시험)는 MCP 검색기가 없다
    calls.clear()
    svc.warm()
    assert calls == ['bm25']

    def broken():
        raise RuntimeError('postgresql://user:secret@host/db refused')
    monkeypatch.setattr(retrieve, 'warmup', broken)
    svc.warm()  # 예외를 밖으로 내지 않는다
    assert 'warmup_failed error=RuntimeError' in caplog.text and 'secret' not in caplog.text


def test_lifespan_starts_warmup_in_a_daemon_thread_without_waiting_for_it(monkeypatch):
    """색인 만들기가 서버 시작을 막지 않는다: warm()이 끝나기 전에 /health가 답하고, 스레드는 데몬이다."""
    import threading
    from fastapi.testclient import TestClient
    from backend.conversations import memory_service
    from backend.main import app
    started, release, seen = threading.Event(), threading.Event(), {}

    class FakeConversations:
        def __init__(self, dsn):
            pass
        def warm(self):
            seen['thread'] = threading.current_thread()
            started.set()
            release.wait(10)
        def close(self):
            pass
    monkeypatch.setattr(memory_service, 'Conversations', FakeConversations)
    monkeypatch.setenv('DATABASE_URL', 'postgresql://unused/unused')
    monkeypatch.setenv('THREADS_ENABLED', '1')
    monkeypatch.setenv('DEMO_MODE', '1')
    try:
        with TestClient(app) as client:
            assert client.get('/health').status_code == 200  # warm()은 아직 release를 기다리는 중
            assert started.wait(5) and not release.is_set()
            assert seen['thread'].daemon and seen['thread'].name == 'warmup' and seen['thread'].is_alive()
    finally:
        release.set()
    seen['thread'].join(5)
    assert not seen['thread'].is_alive()


def test_message_sends_no_approved_cases_and_returns_profile_hints():
    """DB 없이 분석 서비스의 질문 한 번: 승인 사례를 찾지 않고 빈 목록을 넘기며, 그 질문으로 찾은 사용자 사실을 결과에 붙인다."""
    from contextlib import contextmanager
    from types import SimpleNamespace
    from langgraph.store.memory import InMemoryStore
    from backend.conversations.profile import ProfileMemory
    app = Conversations.__new__(Conversations)  # [왜] DB 없이 message의 입력 조립만 본다
    app.mode, seen = 'live', {}
    app.profile = ProfileMemory(InMemoryStore(), indexed=False)
    app.profile.update(7, {'mounting_preference': 'smd'})
    app.profile.update(8, {'affiliation': '다른 사용자 회사'})

    class Conn:
        def execute(self, *args): return SimpleNamespace(fetchall=lambda: [], fetchone=lambda: None)
        @contextmanager
        def transaction(self): yield
    @contextmanager
    def locked(user, thread):
        yield Conn(), {'version': 0, 'target': 'D1', 'filename': 'my.net', 'connections': {'components': [{'ref': 'D1', 'value': 'SS34'}]}}
    app.locked, app._reconcile, app._budget, app._purge_expired = locked, lambda conn, row: None, lambda user: 'budget', lambda: None
    app.graph = SimpleNamespace(get_state=lambda config: SimpleNamespace(next=()))
    app._invoke = lambda conn, thread, inputs, budget, request_id='': seen.update(inputs)
    app.detail = lambda user, thread, hints=(): {'profile_hints': list(hints)}
    result = app.message(7, 'thread-1', 'SMD로 바꿀 수 있나요?')
    assert seen['approved_memories'] == []
    assert result['profile_hints'] == [{'kind': 'mounting_preference', 'value': 'smd', 'text': '이 사용자는 SMD 실장을 선호한다.'}]


def test_profile_hints_are_owned_and_follow_update_and_delete(runtime):
    """색인 없이(키 없음) 실제 Store: 질문 결과의 참고(내 설정)는 자기 사실만, 고친 값 · 지운 칸을 바로 따른다."""
    app, (a, b), _ = runtime
    app.profile.update(a, {'mounting_preference': 'smd', 'affiliation': 'A회사'})
    app.profile.update(b, {'affiliation': 'B회사'})
    thread, other = make_thread(app, a), make_thread(app, b)
    assert {h['value'] for h in app.message(a, thread, '판정')['profile_hints']} == {'smd', 'A회사'}
    assert [h['value'] for h in app.message(b, other, '판정')['profile_hints']] == ['B회사']
    app.profile.update(a, {'mounting_preference': 'through_hole'})
    app.profile.delete(a, 'affiliation')
    pending = app.message(a, thread, '조건 질문')
    expected = [{'kind': 'mounting_preference', 'value': 'through_hole', 'text': '이 사용자는 스루홀 실장을 선호한다.'}]
    assert pending['profile_hints'] == expected
    assert app.resume(a, thread, {'VIN_MAX': '12'}, '', pending['version'])['profile_hints'] == expected
    assert app.detail(a, thread)['profile_hints'] == []  # GET 상세는 다시 찾지 않는다
    assert app.profile.facts(a)[0]['version'] == 2 and [f['value'] for f in app.profile.facts(b)] == ['B회사']
    app.profile.delete(a)
    assert app.message(a, thread, '판정')['profile_hints'] == [] and app.profile.facts(b)


def test_indexed_profile_ranks_paraphrase_reembeds_and_isolates_users(runtime, monkeypatch):
    """pgvector 색인 + 가짜 Voyage: 다른 말로 물어도 맞는 사실이 먼저, 고치면 새 벡터, 지우면 벡터도 사라지고, 사용자끼리 섞이지 않는다."""
    from fastapi.testclient import TestClient
    from backend import auth
    from backend.main import app as api
    from backend.services import llm
    _, (a, b), dsn = runtime
    with psycopg.connect(dsn) as conn:
        if not conn.execute("SELECT to_regclass('sojafit_agent.store_vectors')").fetchone()[0]:
            pytest.skip('requires the vector extension in the test DB before setup')
    concepts, kinds = [('smd', '표면실장'), ('스루홀', '리드 부품'), ('구매', '발주'), ('소속', '회사')], []
    def fake(texts, input_type):
        kinds.append(input_type)
        return [[0.01 + sum(t.lower().count(w) for w in concepts[i]) if i < len(concepts) else 0.01 for i in range(1024)] for t in texts]
    monkeypatch.setattr(llm, 'voyage_embed', fake)
    monkeypatch.setenv('VOYAGE_API_KEY', 'test-not-used'); monkeypatch.setenv('DEMO_MODE', '0')
    monkeypatch.setenv('AUTH_ORIGIN', 'http://localhost:8000')
    app = Conversations(dsn, factory=fake_graph)
    try:
        assert app.profile.indexed
        app.profile.update(a, {'affiliation': '한빛전자', 'job_role': 'purchasing', 'mounting_preference': 'smd'})
        app.profile.update(b, {'affiliation': '다른회사', 'mounting_preference': 'through_hole'})
        assert set(kinds) == {'document'}
        kinds.clear()
        assert app.profile.facts(a, '표면실장 부품으로 바꿀 수 있나요?')[0]['kind'] == 'mounting_preference'
        assert app.profile.facts(a, '발주 담당자 기준으로')[0]['kind'] == 'job_role'
        assert app.profile.facts(a, '어느 회사인가요')[0]['kind'] == 'affiliation'
        assert set(kinds) == {'query'}
        thread = make_thread(app, a)
        hints = app.message(a, thread, '표면실장으로 바꿔도 되나요')['profile_hints']
        assert hints[0]['value'] == 'smd' and all(h['value'] not in ('다른회사', 'through_hole') for h in hints)
        api.state.conversations = app
        api.dependency_overrides[auth.current_user_id] = lambda: b
        client = TestClient(api)
        found = client.get('/api/me/memory', params={'q': '한빛전자 구매 표면실장'}).json()
        assert {f['value'] for f in found} == {'다른회사', 'through_hole'}
        api.dependency_overrides[auth.current_user_id] = lambda: a
        updated = client.patch('/api/me/memory', json={'mounting_preference': 'through_hole'}, headers={'Origin': 'http://localhost:8000'})
        assert updated.status_code == 200
        top = client.get('/api/me/memory', params={'q': '리드 부품도 괜찮나요'}).json()[0]
        assert top['kind'] == 'mounting_preference' and top['version'] == 2 and top['text'] == '이 사용자는 스루홀 실장을 선호한다.'
        assert client.delete('/api/me/memory', params={'kind': 'mounting_preference'}, headers={'Origin': 'http://localhost:8000'}).status_code == 204
        assert 'mounting_preference' not in {f['kind'] for f in client.get('/api/me/memory', params={'q': '리드 부품'}).json()}
        assert all(h['kind'] != 'mounting_preference' for h in app.message(a, thread, '리드 부품으로')['profile_hints'])
        with psycopg.connect(dsn) as conn:
            rows = conn.execute("SELECT prefix, key FROM sojafit_agent.store_vectors WHERE prefix IN (%s,%s) ORDER BY prefix, key",
                                (f'{a}.profile', f'{b}.profile')).fetchall()
        assert rows == sorted([(f'{a}.profile', 'affiliation'), (f'{a}.profile', 'job_role'),
                               (f'{b}.profile', 'affiliation'), (f'{b}.profile', 'mounting_preference')])
    finally:
        api.dependency_overrides.clear()
        if hasattr(api.state, 'conversations'):
            del api.state.conversations
        app.close()
