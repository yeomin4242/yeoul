# End-to-End Product & System Flow

**English** · [한국어](product-flow.ko.md)

This diagram documents Yeoul's live transcription, translation, speaker tracking, Tailscale remote connectivity, offline recovery, and meeting archive pipeline.

```mermaid
flowchart TD
    subgraph START["App Launch & Meeting Setup"]
        A["Launch Yeoul"] --> B["Restore settings, Keychain token & window placement"]
        B --> C["Preparation screen"]
        CAL["Optional: Calendar events & Zoom/Teams/Slack detection prompts"] -.-> C
        C --> D["Title (optional) · Multi-language selection<br/>Target translation · Mic/System audio · Recording options"]
        D --> E["Start captions"]
        E --> F["Connect · Bearer auth · API v2 handshake<br/>Local WS / Tailscale Serve WSS / WireGuard WS"]
        F --> G{"Connected & session ready?"}
        G -->|"Auth / version / permission error"| ERR["Show error · Check settings or macOS permissions & retry"]
        ERR --> C
    end

    subgraph CAPTURE["Client Mac · Tauri 2 / Rust + Swift"]
        G -->|"Ready"| RUN["Start audio capture"]
        RUN --> MIC["Microphone capture (AVFoundation)"]
        RUN --> SYS["System audio capture (ScreenCaptureKit)"]
        MIC --> PCM["Per-source 16kHz · mono · PCM16<br/>100ms packets · sequence & audio clock tracking"]
        SYS --> PCM
        PCM --> NET{"Server connection active?"}
        RUN -.-> SS{"Auto screen capture enabled?"}
        SS -->|"Enabled"| SCREEN["Shared region or selected window<br/>Change detection · dedup · Vision OCR"]
    end

    subgraph SERVER["Local or Home Mac · Python Server (Apple Silicon)"]
        NET -->|"Connected"| IN["Packet validation · gap/duplicate/clock checks<br/>Separate mic & system streams"]
        IN --> VAD["Silero VAD (ONNX) + energy hybrid<br/>Speech endpoint detection"]
        IN --> SPEAKER["Speaker tracking pipeline<br/>Nemotron-3 streaming diarization (MPS)<br/>+ CAM++ ONNX embeddings · short-turn provisional match"]
        VAD --> LID["Automatic language ID within selected languages<br/>Script & acoustic probe"]
        LID --> ROUTE{"Pluggable per-language ASR router<br/>config/asr-routing.json"}
        ROUTE -->|"Built-in local worker"| LOCALASR["Local MLX / MPS workers<br/>e.g. Cohere Transcribe 2.0 · Qwen3-ASR · Omnilingual ASR"]
        ROUTE -->|"OpenAI-compatible HTTP"| HTTPASR["Any /v1/audio/transcriptions endpoint<br/>Whisper · vLLM · mlx-audio server"]
        ROUTE -->|"Command / Python plugin"| EXTASR["Custom JSONL subprocess or Python adapter"]
        LOCALASR --> DRAFT["Update live source draft"]
        HTTPASR --> DRAFT
        EXTASR --> DRAFT
        DRAFT --> BOUNDARY{"Utterance / sentence boundary?"}
        BOUNDARY -->|"Speaking"| VAD
        BOUNDARY -->|"Finalized"| FINAL["Final transcription & immutable source lock"]
        DRAFT --> MT["Pluggable LLM translation backend<br/>Local MLX (prefix KV cache) or OpenAI-compatible server"]
        FINAL --> MT
        MT --> CANCEL["Cooperatively cancel superseded draft translations<br/>Prioritize final translation"]
        CANCEL --> EVENTS["Emit source, translation, speaker & status events<br/>Linked by session/utterance ID & revision"]
        DRAFT --> EVENTS
        FINAL --> EVENTS
        SPEAKER -.-> EVENTS
    end

    subgraph VIEW["Client · Live Captions UI (React 19 · KO/EN)"]
        EVENTS --> CHECK["ID & revision guard<br/>Reject stale frames and finalized regressions"]
        CHECK --> UI["Source above · translation below stream<br/>Speaker badges · input/connection/translation indicators"]
        UI --> FOLLOW{"Auto-follow latest captions?"}
        FOLLOW -->|"Yes"| BOTTOM["Scroll to bottom automatically"]
        FOLLOW -->|"Scroll locked"| ANCHOR["Preserve reading anchor without re-measuring"]
        ANCHOR -->|"Jump to latest"| BOTTOM
        UI --> TOOLS["Notes · bookmarks · speaker aliases<br/>Live Q&A · speaking translation drafts"]
    end

    subgraph RECOVERY["Pause, Network Outages & Offline Recovery"]
        G -->|"Network error"| RETRY
        NET -->|"Disconnected"| RETRY["Reconnect with backoff · show outage state"]
        RETRY --> BUFFER{"Encrypted offline spool enabled?"}
        BUFFER -->|"Enabled"| ENCRYPT["Write AES-256-GCM encrypted local PCM spool<br/>(bounded by size & retention window)"]
        BUFFER -->|"Disabled"| GAP["Mark gap after ring buffer limit"]
        RETRY -->|"Reconnected"| RESUME["Re-authenticate · attach new session to same meeting<br/>Restore audio clock & speaker continuity"]
        RESUME --> RUN
        ENCRYPT --> AFTER["Post-meeting recovery request"]
        AFTER --> RECOVER["Re-transcribe & translate spooled segments<br/>Conflict-check & merge into archive"]
        PAUSE["Pause"] --> HALT["Stop capture & streaming · flush active utterance"]
        HALT -->|"Resume"| RUN
    end

    subgraph ARCHIVE["Persistence, Meeting End & Archive"]
        FINAL -.-> SAVE{"Save transcript enabled?"}
        CANCEL -.-> SAVE
        SCREEN -.-> SAVE
        TOOLS -.-> SAVE
        SAVE -->|"Enabled"| DB[("Local SQLite Archive (WAL + FTS5)<br/>Meetings · Captions · Translations · Notes · Speakers · Snapshots")]
        IN -.-> AUDIO{"Save transcript + audio?"}
        AUDIO -->|"Enabled"| TRACK["Record per-source 16kHz PCM tracks"]
        TRACK --> DB
        RECOVER --> DB
        STOP["End meeting"] --> STOPIO["Stop capture & streaming · release resources<br/>Flush pending final ASR, translations & writes"]
        STOPIO --> ENDKIND{"App quit requested?"}
        ENDKIND -->|"End meeting only"| C
        ENDKIND -->|"Quit app"| EXIT["Close windows, menu bar icon & process"]
        STOPIO -.-> NOTES["Optional: Auto or manual cited meeting notes<br/>Topics · Decisions · Action items · Transcript & OCR citations"]
        DB --> NOTES
        NOTES --> DB
        DB --> LIB["Meeting Library · cursor-paginated reader"]
        LIB --> ACTIONS["Search · edit notes · cross-meeting Q&A<br/>Audio playback · export · encrypted backup/restore/merge<br/>Retention policy · trash & permanent delete"]
        LIB --> PREP["Prepare next meeting from prior context"]
        PREP --> C
        QUIT["Quit app"] --> STOPIO
    end
```

- **End meeting** returns to the preparation screen; **Quit app** runs the same drain/flush sequence and cleanly terminates the menu bar icon and process.
- Screen capture, transcript saving, audio recording, offline recovery, auto-notes, and calendar/meeting detection each follow their individual settings and macOS permissions.
- Auth tokens stay strictly in the macOS Keychain and the Rust transport layer and are never exposed to the WebView, URLs, or logs.
