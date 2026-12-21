# 여울 API 명세

[English](protocol.md) · **한국어**

기계 판독 명세의 원본은 [`config/api-contract.json`](../../config/api-contract.json)(`x-api-version: 2`, `x-contract-version: 2.0.0`)입니다. Python 서버([`api_contract.py`](../../server/transport/api_contract.py), [`rpc_router.py`](../../server/transport/rpc_router.py))와 Rust 전송 계층([`api_protocol.rs`](../../client/src-tauri/src/api_protocol.rs))이 이 파일을 직접 로드하며, [`tools/generate_api_contract.py`](../../tools/generate_api_contract.py)가 TypeScript 선언(`client/src/api.generated.ts`)을 생성하고 `RPC_HANDLERS`와의 1:1 정합성을 자동 검증합니다.

## 경로와 인증

| 경로 | 형식 | 인증 |
|---|---|---|
| `/healthz` | HTTP JSON (프로세스 생존, `api_version`, `active_sessions`, `max_sessions`, `llm_backend`, 모델 상태) | 없음 |
| `/ws` | 멀티세션 실시간 자막 WebSocket (`session_id` 단위 격리, 기본 최대 4세션) | `Authorization: Bearer` 헤더 |
| `/library` | 선언적 RPC 및 바이너리 내보내기/백업 WebSocket | `Authorization: Bearer` 헤더 |

모든 요청·응답은 `api_version: 2`와 1~80자 영문·숫자·`_`·`-` 형식의 `request_id`를 포함합니다. 인증 토큰은 macOS Keychain과 Rust 전송 계층에만 머물며 WebView·URL·로그에 노출되지 않습니다.

## `capabilities` 및 모델·세션 상태

```json
{"op": "capabilities", "api_version": 2, "request_id": "r-probe"}
```

응답 `result`에는 다음 필드가 포함됩니다:
- `api_version`: `2`
- `contract_version`: `"2.0.0"`
- `contract_sha256`: 명세 해시
- `features`: `["request-tracing", "error-codes", "archive-pages", "multi-session", "sqlite-fts5", "tailscale-health"]`
- `operations`: 지원 RPC 목록 (`config/api-contract.json`의 `x-operations`)
- `loaded_models`, `unavailable_models`, `model_prewarm` (Tailscale `wss://` 원격 연결 테스트에서도 `/healthz` 없이 바로 조회)
- `active_sessions`, `max_sessions`, `llm_backend` (`"openai_http"` 또는 `"mlx_worker"`)

## 멀티세션 및 동시성 규칙

- 서로 다른 회의(`/ws` 연결)는 최대 `max_sessions`(기본 4, `--max-sessions` / `YEOUL_MAX_SESSIONS`)까지 동시에 실행됩니다.
- 동일한 `meeting_id`에 대한 중복 실시간 기록은 `server.busy` (`reason: "meeting_active"`)로 차단합니다.
- 정원 초과 시 WebSocket 닫힘 코드 `1013`으로 거절합니다.
- `add_snapshot`, `ask_live`, `compose`, `update_annotations`는 모두 `session_id`/`meeting_id`로 대상 세션을 해석합니다.

## SQLite 보관함 저장소

- `PRAGMA user_version = 3`, `PRAGMA journal_mode = WAL`, `PRAGMA synchronous = NORMAL`, `PRAGMA busy_timeout = 5000`, `PRAGMA foreign_keys = ON`
- `schema_migrations` 테이블 및 FTS5 trigram 전문 검색 인덱스(`meetings_fts`, `captions_fts` + 동기화 트리거)
- 구버전 스키마 DB 감지 시 자동 백업(`.v1.bak`)을 원자적으로 생성한 뒤 단일 트랜잭션으로 업그레이드

## 오류 코드

| 코드 | 의미 |
|---|---|
| `invalid_request` / `invalid_argument` | JSON·공통 형식 / 도메인 입력 오류 |
| `unsupported_operation` / `unsupported_version` | 미지원 동작 / API 버전 불일치 |
| `unauthorized` | Bearer 인증 실패 |
| `not_found` / `conflict` / `busy` | 리소스 없음 / 리비전 충돌 / 정원 초과 또는 배타 작업 중 |
| `invalid_cursor` / `stale_cursor` | 커서 변조·범위 오류 / 기록 변경 후 만료 커서 |
| `timeout` / `transport_error` / `unavailable` | 시간 초과 / 전송 장애 / 기능 비활성 |
| `storage_error` / `model_error` / `internal_error` | 저장소 / 모델 추론 / 내부 오류 |
| `cancelled` / `protocol_error` | 취소 / 응답 ID·형식 불일치 |

## 검증 명령

```sh
uv run yeoul test
cargo test --manifest-path client/src-tauri/Cargo.toml --lib
npm --prefix client test
npm --prefix client run prebuild
```
