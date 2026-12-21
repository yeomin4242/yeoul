<p align="center">
  <img src="docs/assets/logo.png" alt="Yeoul logo" width="72" />
</p>

<h1 align="center">Yeoul</h1>

<p align="center">
  <strong>Local real-time meeting captions, translation, and notes for Mac.</strong>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.ko.md">한국어</a>
</p>

<p align="center">
  <a href="../../releases/latest/download/Yeoul-Captions-macOS-arm64.dmg">
    <img src="https://img.shields.io/badge/Download_for_macOS-Apple_Silicon_.dmg-0F172A?style=for-the-badge&logo=apple&logoColor=white" alt="Download Yeoul Captions for macOS (.dmg)" />
  </a>
  &nbsp;
  <a href="../../releases">
    <img src="https://img.shields.io/badge/Releases-GitHub-2563EB?style=for-the-badge&logo=github&logoColor=white" alt="View all GitHub Releases" />
  </a>
</p>

<p align="center">
  <img src="docs/assets/hero.png" alt="Yeoul running on macOS with live bilingual captions and cited meeting notes" width="100%" />
</p>

---

## Quick Start

> Prefer automated setup with Claude Code, Codex, Cursor, or Antigravity? See the [AI Agent Setup Guide](docs/agent-setup.md).

**Requirements:** Apple Silicon Mac (macOS 13+) · [uv](https://docs.astral.sh/uv/) *(Python 3.12 is managed automatically)*

### 1. Install the macOS App

Download [**Yeoul-Captions-macOS-arm64.dmg**](../../releases/latest/download/Yeoul-Captions-macOS-arm64.dmg), open it, and drag **Yeoul Captions.app** into **Applications**.

```bash
# First launch only (if running an unsigned release build)
xattr -cr "/Applications/Yeoul Captions.app"
```

### 2. Install Local Models & Start the Server

```bash
# Install default Korean/English models, VAD, and speaker weights (add --all-languages for all 6)
uv run yeoul setup

# Start the server (prewarms ko/en, idle-sleep guard, loads .env automatically)
uv run yeoul start

# Check server health
uv run yeoul status
```

- **Reuse an existing local LLM server:** Copy [`.env.example`](.env.example) to `.env` and set `YEOUL_LLM_BASE_URL` / `YEOUL_LLM_API_KEY` / `YEOUL_LLM_MODEL` to avoid duplicate VRAM usage.
- **Connect remotely over Tailscale:** Run `tailscale serve --bg http://127.0.0.1:8765`, then enter `wss://<machine>.<tailnet>.ts.net/ws` in app settings.
- **Build from source:** `cd client && npm install && npm run build:dmg` *(requires Node.js 22+ & Rust)*.

## Key Features

- **Real-Time Captions & Translation:** Captures microphone and system audio simultaneously for low-latency bilingual captions with automatic speaker attribution.
- **Granola-Style Meeting Prompts:** Detects active calls in **Zoom, Microsoft Teams, Slack huddle, and Webex** via macOS CoreAudio metadata and pops up a 1-click **Start / Stop Recording** prompt.
- **Cited Notes, Live Q&A & Screen Context:** Generates structured notes linked directly to transcript lines and Vision OCR screen captures, with live Q&A and speaking drafts during meetings.
- **Fast Private Archive:** Everything stays in local SQLite with instant full-text search, audio playback synced to captions, and encrypted backup/restore.
- **Privacy First:** Zero cloud calls; auth tokens stay strictly inside **macOS Keychain** and never touch the WebView or logs.

## Language & Model Routing

Yeoul is **not tied to any specific ASR or LLM model**. Configure per-language engines in [`config/asr-routing.json`](config/asr-routing.json) (or `YEOUL_ASR_ROUTING_FILE`) using built-in local workers (`builtin`), any OpenAI-compatible `/v1/audio/transcriptions` server (`openai_http`), external JSONL commands (`command`), or custom Python classes (`python`).

**Recommended Apple Silicon setup:**
- **Korean (`ko`), English (`en`), Vietnamese (`vi`)** — Cohere Transcribe 2.0 (8-bit MLX)
- **Russian (`ru`)** — Qwen3-ASR 1.7B + ForcedAligner 0.6B (MLX)
- **Bengali (`bn`), Khmer (`km`)** — Meta Omnilingual ASR 2-Stage Hybrid (`CTC 1B v2` drafts → `LLM 1B v2` finals, MPS)
- **Translation, Notes & Q&A** — Qwen 3.8 27B (4-bit) or any OpenAI-compatible LLM

Example — route English to a local Whisper / Parakeet HTTP server:

```json
{
  "default_engine": "my_asr",
  "routes": { "ko": "cohere_asr", "en": "my_asr" },
  "engines": {
    "my_asr": { "kind": "openai_http", "base_url": "http://127.0.0.1:8080", "model": "whisper-large-v3-turbo" }
  }
}
```

## System Architecture

```mermaid
flowchart TB
    subgraph CLIENT["macOS Desktop App (Tauri 2 · React · Rust · Swift)"]
        APP["Native Audio & Screen Capture<br/>AVFoundation · ScreenCaptureKit · Vision OCR · macOS Keychain"]
    end

    subgraph SERVER["Local or Home Mac Server (Python · Apple Silicon)"]
        PIPE["Async Transport & Live Pipeline<br/>Multi-Session WebSocket (/ws · /library) · Bearer Auth"]
        SPK["VAD & Speaker Tracking<br/>Silero VAD · Nemotron-3 · CAM++"]
        ASR["Pluggable ASR Router<br/>Local MLX/MPS · OpenAI HTTP · Custom Worker"]
        LLM["Pluggable LLM Backend<br/>Local MLX · Shared OpenAI-Compatible Server"]
        DB[("SQLite Archive (WAL + FTS5)<br/>Transcripts · Notes · Snapshots · Audio")]

        PIPE --> SPK
        PIPE --> ASR
        PIPE --> LLM
        PIPE <--> DB
    end

    APP <-->|"Local ws:// or Tailscale wss://"| PIPE
```

## Repository Structure

```text
yeoul/
├── client/                  # Tauri 2 macOS app (React 19 UI, Rust core, Swift audio/OCR/calendar)
├── server/
│   ├── transport/           # WebSocket server, multi-session manager, typed RPC router
│   ├── pipeline/            # Audio ingest, voice, ASR, and translation pipelines
│   ├── asr/ & workers/      # Pluggable ASR router, OpenAI HTTP ASR, isolated MLX/MPS workers
│   ├── translation/         # LLM backend (OpenAI HTTP / MLX prefix cache) & guards
│   ├── speakers/            # Silero VAD, Nemotron-3 diarization, CAM++ speaker tracking
│   ├── storage/             # SQLite (WAL + FTS5), migrations, backups, exports
│   └── intelligence/        # Cited notes, live/archive Q&A, speaking drafts, preparations
├── config/                  # API contract & model-agnostic ASR routing
├── tools/ & scripts/        # Model downloader, speaker setup, CLI wrappers
├── docs/                    # Agent setup, API protocol & detailed product flow
└── .github/workflows/       # CI & automated macOS Apple Silicon DMG release
```

## Documentation

- [AI Agent Setup Guide](docs/agent-setup.md)
- [API Specification](docs/api/protocol.md)
- [End-to-End Product & System Flow](docs/architecture/product-flow.md)
