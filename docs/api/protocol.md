# Yeoul API Specification

**English** · [한국어](protocol.ko.md)

The machine-readable source of truth is [`config/api-contract.json`](../../config/api-contract.json) (`x-api-version: 2`, `x-contract-version: 2.0.0`). Both the Python server ([`api_contract.py`](../../server/transport/api_contract.py), [`rpc_router.py`](../../server/transport/rpc_router.py)) and the Rust transport layer ([`api_protocol.rs`](../../client/src-tauri/src/api_protocol.rs)) load this contract directly. [`tools/generate_api_contract.py`](../../tools/generate_api_contract.py) generates the TypeScript declarations (`client/src/api.generated.ts`) and verifies 1:1 parity against `RPC_HANDLERS`.

## Endpoints & Authentication

| Path | Format | Authentication |
|---|---|---|
| `/healthz` | HTTP JSON (liveness, `api_version`, `active_sessions`, `max_sessions`, `llm_backend`, model status) | None |
| `/ws` | Multi-session live captions WebSocket (isolated per `session_id`, default max 4 sessions) | `Authorization: Bearer` header |
| `/library` | Declarative RPC & binary export/backup WebSocket | `Authorization: Bearer` header |

Every request and response carries `api_version: 2` and a `request_id` (1–80 alphanumeric, `_`, or `-` characters). The auth token stays strictly inside the macOS Keychain and the Rust transport layer—it is never exposed to the WebView, URLs, or logs.

## `capabilities` & Runtime Status

```json
{"op": "capabilities", "api_version": 2, "request_id": "r-probe"}
```

The `result` payload includes:
- `api_version`: `2`
- `contract_version`: `"2.0.0"`
- `contract_sha256`: SHA-256 hash of the contract
- `features`: `["request-tracing", "error-codes", "archive-pages", "multi-session", "sqlite-fts5", "tailscale-health"]`
- `operations`: supported RPC list (`x-operations` in `config/api-contract.json`)
- `loaded_models`, `unavailable_models`, `model_prewarm` (queryable over authenticated Tailscale `wss://` without requiring `/healthz`)
- `active_sessions`, `max_sessions`, `llm_backend` (`"openai_http"` or `"mlx_worker"`)

## Multi-Session & Concurrency Rules

- Distinct meetings (`/ws` connections) run concurrently up to `max_sessions` (default `4`, configurable via `--max-sessions` or `YEOUL_MAX_SESSIONS`).
- Duplicate live recording on the same `meeting_id` is rejected with `server.busy` (`reason: "meeting_active"`).
- Connections exceeding capacity are closed with WebSocket code `1013`.
- `add_snapshot`, `ask_live`, `compose`, and `update_annotations` resolve their target session via `session_id` / `meeting_id`.

## SQLite Archive Storage

- `PRAGMA user_version = 3`, `PRAGMA journal_mode = WAL`, `PRAGMA synchronous = NORMAL`, `PRAGMA busy_timeout = 5000`, `PRAGMA foreign_keys = ON`
- `schema_migrations` table and FTS5 trigram full-text indexes (`meetings_fts`, `captions_fts`, plus sync triggers)
- Legacy database schemas are automatically backed up atomically (`.v1.bak`) and migrated in a single transaction on startup

## Error Codes

| Code | Meaning |
|---|---|
| `invalid_request` / `invalid_argument` | Malformed JSON or envelope / domain input validation failure |
| `unsupported_operation` / `unsupported_version` | Unknown RPC operation / API version mismatch |
| `unauthorized` | Bearer authentication failed |
| `not_found` / `conflict` / `busy` | Missing resource / revision conflict / capacity reached or exclusive operation active |
| `invalid_cursor` / `stale_cursor` | Invalid or out-of-range cursor / cursor invalidated after archive mutation |
| `timeout` / `transport_error` / `unavailable` | Operation timed out / transport failure / feature disabled |
| `storage_error` / `model_error` / `internal_error` | Storage layer / model inference / unexpected internal failure |
| `cancelled` / `protocol_error` | Request cancelled / response ID or framing mismatch |

## Verification Commands

```sh
uv run yeoul test
cargo test --manifest-path client/src-tauri/Cargo.toml --lib
npm --prefix client test
npm --prefix client run prebuild
```
