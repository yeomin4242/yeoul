# AI Agent Setup Guide / AI 에이전트 자동 설치 가이드

Copy and paste the prompt below into **Claude Code, Codex, Cursor, or Antigravity** inside this repository to set up and run Yeoul automatically.

---

## English Prompt

```text
Set up and run Yeoul on this Apple Silicon Mac:
1. Verify prerequisites (`uv`, Node.js 22+, Rust/Cargo, Xcode Command Line Tools) and tell me if anything is missing.
2. Run `uv run yeoul setup` to install dependencies, local ASR/LLM models, VAD, and speaker weights (ask me first if I also want all 6 languages with `--all-languages` or if I already run an OpenAI-compatible LLM server to put in `.env`).
3. Start the server with `uv run yeoul start` and confirm `uv run yeoul status` reports `Status: ok` and `Prewarm: ready`.
4. Install the macOS desktop app into `/Applications` (either from the latest GitHub Release `.dmg` if available, or by building locally with `cd client && npm install && npm run build:dmg`).
5. Ask if I want remote access via `tailscale serve --bg http://127.0.0.1:8765`, then give me the endpoint and next steps to connect the app.
```

---

## 한국어 프롬프트

```text
이 Apple Silicon Mac에 여울(Yeoul)을 설치하고 실행해 줘:
1. 필수 도구(`uv`, Node.js 22+, Rust/Cargo, Xcode Command Line Tools) 설치 여부를 확인하고 부족한 항목이 있으면 안내해 줘.
2. `uv run yeoul setup`으로 Python 의존성, 로컬 ASR/LLM 모델, VAD·화자 모델을 설치해 줘. (실행 전에 6개 언어 전체 설치 `--all-languages` 여부와 기존 OpenAI 호환 LLM 서버 `.env` 연동 여부를 먼저 물어봐 줘.)
3. `uv run yeoul start`로 서버를 실행하고 `uv run yeoul status`에서 `Status: ok`, `Prewarm: ready`가 확인될 때까지 점검해 줘.
4. GitHub Releases의 최신 `.dmg`를 내려받거나 `cd client && npm install && npm run build:dmg`로 빌드해 `/Applications/Yeoul Captions.app`에 설치해 줘.
5. 원격 접속(`tailscale serve --bg http://127.0.0.1:8765`)이 필요한지 물어본 뒤, 앱에 입력할 서버 주소와 연결 방법을 알려줘.
```
