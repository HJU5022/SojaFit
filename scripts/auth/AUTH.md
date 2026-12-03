# auth

## 역할
- 이 폴더: 로그인 잠금·세션 만료를 재는 인증 실측 스크립트를 둔다. scrypt 동시성 실측 스크립트는 2026-12-03에 지웠다(결과는 `scripts/results/auth/`). 저장소 루트에서 실행한다.
- 넣는 것: 격리된 테스트 DB(`TEST_AUTH_DATABASE_URL`, `127.0.0.1:55434/ci_auth`) 전용 인증 실측 스크립트.
- 넣지 않는 것: 실측 원시 결과(`scripts/results/auth/`), 인증 서비스 코드(`backend/auth.py`, `backend/auth_email.py`), 인증 회귀 테스트(`tests/api/`), 측정 해석([auth-login-verification.md](../../docs/research/auth-login-verification.md)).
- 담당: 인증

## 파일

| 파일 | 분류 | 분류 근거 | 설명과 명령 | 쓰는 곳 |
|---|---|---|---|---|
| `AUTH.md` | | | 이 문서 | |
| `auth_boundary_after_merge.py` | 재현용 | 호출처는 `auth-login-verification.md`뿐이고 결과 파일이 저장소에 있음 | 잠금 해제(15분)·유휴 만료(2시간)·절대 만료(8시간) 경계 시각 실측. `TEST_AUTH_DATABASE_URL=... uv run python scripts/auth/auth_boundary_after_merge.py` | `scripts/results/auth/auth_boundary_<KST 날짜>.json` |
