<p align="center">
  <img src="docs/assets/logo.png" alt="여울 로고" width="72" />
</p>

<h1 align="center">여울 (Yeoul)</h1>

<p align="center">
  <strong>내 Mac에서 바로 돌아가는 실시간 회의 자막과 회의록</strong>
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>한국어</strong>
</p>

<p align="center">
  <a href="../../releases/latest/download/Yeoul-Captions-macOS-arm64.dmg">
    <img src="https://img.shields.io/badge/Download_for_macOS-Apple_Silicon_.dmg-0F172A?style=for-the-badge&logo=apple&logoColor=white" alt="macOS용 여울 다운로드 (.dmg)" />
  </a>
  &nbsp;
  <a href="../../releases">
    <img src="https://img.shields.io/badge/Releases-GitHub-2563EB?style=for-the-badge&logo=github&logoColor=white" alt="GitHub Releases 보기" />
  </a>
</p>

<p align="center">
  <img src="docs/assets/hero-ko.png" alt="macOS에서 실제 동작 중인 여울 실시간 자막 창과 근거 인용 회의록 화면" width="100%" />
</p>

---

## 빠른 시작

> Claude Code · Codex · Cursor · Antigravity로 한 번에 설치하려면 [AI 에이전트 자동 설치 가이드](docs/agent-setup.md)를 참고하세요.

**요구 사항:** Apple Silicon Mac (macOS 13 이상) · [uv](https://docs.astral.sh/uv/) *(Python 3.12 자동 관리)*

### 1. macOS 앱 설치

[**Yeoul-Captions-macOS-arm64.dmg**](../../releases/latest/download/Yeoul-Captions-macOS-arm64.dmg)를 내려받아 연 뒤 **Yeoul Captions.app**을 **Applications** 폴더로 끌어다 놓습니다.

```bash
# 공증되지 않은 릴리스 빌드 최초 실행 시 한 번만 실행
xattr -cr "/Applications/Yeoul Captions.app"
```

### 2. 로컬 모델 설치 및 서버 실행

```bash
# 기본 한국어·영어 모델 + VAD + 화자 모델 설치 (6개 언어 전체는 --all-languages 추가)
uv run yeoul setup

# 서버 실행 (ko/en 프리웜, 잠자기 방지, .env 자동 로드)
uv run yeoul start

# 서버 상태 확인
uv run yeoul status
```

- **기존 로컬 LLM 서버 공유:** [`.env.example`](.env.example)을 `.env`로 복사해 `YEOUL_LLM_BASE_URL` · `YEOUL_LLM_API_KEY` · `YEOUL_LLM_MODEL`을 설정하면 중복 VRAM 없이 바로 연동됩니다.
- **Tailscale 원격 연결:** `tailscale serve --bg http://127.0.0.1:8765` 실행 후 앱 설정에 `wss://<머신>.<테일넷>.ts.net/ws` 입력.
- **소스에서 직접 빌드:** `cd client && npm install && npm run build:dmg` *(Node.js 22+ · Rust 필요)*.

## 주요 기능

- **실시간 자막 및 번역:** 마이크와 시스템 오디오를 동시에 캡처해 화자별 저지연 이중 자막을 표시합니다.
- **회의 시작 자동 감지 알림:** **Zoom · Microsoft Teams · Slack huddle · Webex** 통화 시작을 macOS CoreAudio 메타데이터로 감지해 원클릭 **녹음 시작/종료** 팝업을 띄웁니다.
- **근거 인용 회의록 · 실시간 Q&A:** 전사 구간과 화면 Vision OCR을 근거로 연결한 회의록을 자동 정리하며, 회의 중 질문과 발언 초안을 지원합니다.
- **빠른 로컬 보관함:** 모든 기록이 로컬 SQLite에 저장되며 즉시 전문 검색, 자막 연동 음성 재생, 암호화 백업·복구를 제공합니다.
- **프라이버시 우선:** 외부 클라우드 API를 호출하지 않으며 인증 토큰은 **macOS Keychain**에만 보관됩니다.

## 언어별 모델 라우팅

여울은 **특정 음성 모델이나 LLM에 종속되지 않습니다.** [`config/asr-routing.json`](config/asr-routing.json)(또는 `YEOUL_ASR_ROUTING_FILE`)에서 언어별 엔진을 내장 워커(`builtin`), OpenAI 호환 `/v1/audio/transcriptions` 서버(`openai_http`), 외부 JSONL 명령(`command`), 커스텀 Python 클래스(`python`) 중 자유롭게 지정할 수 있습니다.

**추천 모델 조합 (Apple Silicon 기준):**
- **한국어(`ko`), 영어(`en`), 베트남어(`vi`)** — Cohere Transcribe 2.0 (8-bit MLX)
- **러시아어(`ru`)** — Qwen3-ASR 1.7B + ForcedAligner 0.6B (MLX)
- **벵골어(`bn`), 크메르어(`km`)** — Meta Omnilingual ASR 2단 하이브리드 (`CTC 1B v2` 초안 → `LLM 1B v2` 확정, MPS)
- **번역 · 회의록 · Q&A** — Qwen 3.8 27B (4-bit) 또는 모든 OpenAI 호환 LLM

예시 — 영어만 로컬 Whisper / Parakeet HTTP 서버로 연결:

```json
{
  "default_engine": "my_asr",
  "routes": { "ko": "cohere_asr", "en": "my_asr" },
  "engines": {
    "my_asr": { "kind": "openai_http", "base_url": "http://127.0.0.1:8080", "model": "whisper-large-v3-turbo" }
  }
}
```

## 시스템 아키텍처

```mermaid
flowchart TB
    subgraph CLIENT["macOS 데스크톱 앱 (Tauri 2 · React · Rust · Swift)"]
        APP["네이티브 오디오 · 화면 캡처<br/>AVFoundation · ScreenCaptureKit · Vision OCR · macOS Keychain"]
    end

    subgraph SERVER["로컬 / 홈 Mac 서버 (Python · Apple Silicon)"]
        PIPE["비동기 전송 · 실시간 파이프라인<br/>멀티세션 WebSocket (/ws · /library) · Bearer 인증"]
        SPK["VAD · 화자 추적<br/>Silero VAD · Nemotron-3 · CAM++"]
        ASR["플러그인 ASR 라우터<br/>로컬 MLX/MPS · OpenAI HTTP · 커스텀 워커"]
        LLM["플러그인 LLM 백엔드<br/>로컬 MLX · 공유 OpenAI 호환 서버"]
        DB[("SQLite 보관함 (WAL + FTS5)<br/>전사 · 회의록 · 화면 스냅샷 · 음성 트랙")]

        PIPE --> SPK
        PIPE --> ASR
        PIPE --> LLM
        PIPE <--> DB
    end

    APP <-->|"로컬 ws:// 또는 Tailscale wss://"| PIPE
```

## 저장소 구조

```text
yeoul/
├── client/                  # Tauri 2 macOS 앱 (React 19 UI, Rust 코어, Swift 오디오/OCR/캘린더)
├── server/
│   ├── transport/           # WebSocket 서버, 멀티세션 매니저, 타입 RPC 라우터
│   ├── pipeline/            # 오디오 수신, 음성·ASR·번역 실시간 파이프라인
│   ├── asr/ & workers/      # 플러그인 ASR 라우터, OpenAI HTTP ASR, 격리 MLX/MPS 워커
│   ├── translation/         # LLM 백엔드 (OpenAI HTTP / MLX 프리픽스 캐시) 및 가드
│   ├── speakers/            # Silero VAD, Nemotron-3 화자분리, CAM++ 화자 추적
│   ├── storage/             # SQLite (WAL + FTS5), 마이그레이션, 백업, 내보내기
│   └── intelligence/        # 근거 인용 회의록, 실시간/보관함 Q&A, 발언 초안, 회의 준비
├── config/                  # API 계약 및 모델 무관 ASR 라우팅 설정
├── tools/ & scripts/        # 모델 다운로더, 화자 모델 설치, CLI 래퍼
├── docs/                    # 에이전트 설치 가이드, API 명세, 상세 동작 흐름
└── .github/workflows/       # CI 및 macOS Apple Silicon DMG 자동 릴리스
```

## 참고 문서

- [AI 에이전트 자동 설치 가이드](docs/agent-setup.md)
- [API 명세](docs/api/protocol.ko.md)
- [전체 제품 · 시스템 동작 흐름](docs/architecture/product-flow.ko.md)
