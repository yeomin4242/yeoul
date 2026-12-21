# 여울 전체 동작 흐름 (Product & System Flow)

[English](product-flow.md) · **한국어**

현재 구현 구조 기준 실시간 전사·번역, 화자 추적, 원격 Tailscale 연결, 오프라인 복구 및 회의록 보관함 흐름입니다.

```mermaid
flowchart TD
    subgraph START["앱 시작 · 회의 준비"]
        A["여울 실행"] --> B["설정 · 키체인 토큰 · 창 위치 복원"]
        B --> C["회의 준비 화면"]
        CAL["선택: 캘린더 일정 · Zoom/Teams/Slack 회의 감지 알림"] -.-> C
        C --> D["제목(선택) · 인식 언어 다중 선택<br/>번역 언어 · 마이크/시스템 입력 · 기록 설정"]
        D --> E["자막 시작"]
        E --> F["서버 접속 · Bearer 인증 · API v2 확인<br/>로컬 WS / Tailscale Serve WSS / Tailscale WireGuard WS"]
        F --> G{"연결 · 세션 준비 성공?"}
        G -->|"인증 · 버전 · 권한 오류"| ERR["오류 표시 · 설정/권한 확인 후 재시도"]
        ERR --> C
    end

    subgraph CAPTURE["클라이언트 Mac · Tauri 2 / Rust + Swift"]
        G -->|"성공"| RUN["입력 캡처 시작"]
        RUN --> MIC["마이크 캡처 (AVFoundation)"]
        RUN --> SYS["시스템 오디오 캡처 (ScreenCaptureKit)"]
        MIC --> PCM["입력별 16kHz · 모노 · PCM16 변환<br/>100ms 패킷 · 시퀀스/오디오 시각 관리"]
        SYS --> PCM
        PCM --> NET{"서버 연결 유지?"}
        RUN -.-> SS{"화면 자동 캡처 사용?"}
        SS -->|"사용"| SCREEN["공유 영역 또는 선택 창<br/>변화 감지 · 중복 억제 · Vision OCR"]
    end

    subgraph SERVER["홈/로컬 Mac · Python 모델 서버 (Apple Silicon)"]
        NET -->|"정상"| IN["입력 검증 · 누락/중복/시각 확인<br/>마이크 / 시스템 스트림 분리"]
        IN --> VAD["Silero VAD (ONNX) + 에너지 하이브리드<br/>발화 구간 감지"]
        IN --> SPEAKER["화자 추적 파이프라인<br/>Nemotron-3 스트리밍 화자분리 (MPS)<br/>+ CAM++ ONNX 임베딩 · 단발화 임시 매칭"]
        VAD --> LID["선택 언어 범위 내 자동 언어 감지<br/>스크립트/음향 프로브"]
        LID --> ROUTE{"언어별 플러그인 ASR 라우터<br/>config/asr-routing.json"}
        ROUTE -->|"내장 로컬 워커"| LOCALASR["로컬 MLX / MPS 워커<br/>예: Cohere Transcribe 2.0 · Qwen3-ASR · Omnilingual ASR"]
        ROUTE -->|"OpenAI 호환 HTTP"| HTTPASR["임의의 /v1/audio/transcriptions 서버<br/>Whisper · vLLM · mlx-audio 서버"]
        ROUTE -->|"커맨드 / Python 플러그인"| EXTASR["외부 JSONL 명령 또는 커스텀 Python 어댑터"]
        LOCALASR --> DRAFT["현재 발화 원문 초안 갱신"]
        HTTPASR --> DRAFT
        EXTASR --> DRAFT
        DRAFT --> BOUNDARY{"발화 · 문장 경계 확정?"}
        BOUNDARY -->|"발화 중"| VAD
        BOUNDARY -->|"확정"| FINAL["최종 인식 및 원문 확정 · 고정"]
        DRAFT --> MT["플러그인 LLM 번역 백엔드<br/>로컬 MLX (프리픽스 KV 캐시) 또는 OpenAI 호환 서버"]
        FINAL --> MT
        MT --> CANCEL["교체된 초안 번역 협력 취소<br/>최종 번역 우선 처리"]
        CANCEL --> EVENTS["원문 · 번역 · 화자 · 상태 이벤트 발행<br/>session/utterance ID · revision 연결"]
        DRAFT --> EVENTS
        FINAL --> EVENTS
        SPEAKER -.-> EVENTS
    end

    subgraph VIEW["클라이언트 · 실시간 자막 UI (React 19 · 한/영)"]
        EVENTS --> CHECK["ID · 리비전 검사<br/>오래된 프레임 및 확정 원문 역행 차단"]
        CHECK --> UI["원문 위 · 번역 아래 자막 스트림<br/>화자 배지 · 입력/연결/번역 상태 표시"]
        UI --> FOLLOW{"최신 자막 자동 추적?"}
        FOLLOW -->|"예"| BOTTOM["자동 하단 이동"]
        FOLLOW -->|"스크롤 고정"| ANCHOR["읽던 문단 위치 유지"]
        ANCHOR -->|"최신으로 이동"| BOTTOM
        UI --> TOOLS["메모 · 중요 표시 · 화자 별칭<br/>실시간 회의 질문 · 발언 번역 초안"]
    end

    subgraph RECOVERY["일시 정지 · 연결 장애 · 오프라인 복구"]
        G -->|"네트워크 장애"| RETRY
        NET -->|"끊김"| RETRY["재연결 시도 · 지연 상태 표시"]
        RETRY --> BUFFER{"로컬 오프라인 복구 사용?"}
        BUFFER -->|"사용"| ENCRYPT["AES-256-GCM 암호화 로컬 PCM 버퍼 저장<br/>(용량 · 기간 제한)"]
        BUFFER -->|"미사용"| GAP["제한 버퍼 이후 누락 표시"]
        RETRY -->|"복구 성공"| RESUME["재인증 · 동일 회의 새 세션 연결<br/>오디오 시각 · 화자 연속성 복구"]
        RESUME --> RUN
        ENCRYPT --> AFTER["회의 후 복구 요청"]
        AFTER --> RECOVER["저장 구간 재전사 · 번역 후<br/>기존 기록과 충돌 검사 · 병합"]
        PAUSE["일시 정지"] --> HALT["캡처 · 전송 중단 및 진행 구간 정리"]
        HALT -->|"재개"| RUN
    end

    subgraph ARCHIVE["기록 · 회의 종료 · 보관함"]
        FINAL -.-> SAVE{"전사 저장 사용?"}
        CANCEL -.-> SAVE
        SCREEN -.-> SAVE
        TOOLS -.-> SAVE
        SAVE -->|"사용"| DB[("로컬 SQLite 보관함 (WAL + FTS5)<br/>회의 · 자막 · 번역 · 메모 · 화자 · 화면 스냅샷")]
        IN -.-> AUDIO{"전사 + 음성 저장 사용?"}
        AUDIO -->|"사용"| TRACK["입력별 16kHz PCM 트랙 저장"]
        TRACK --> DB
        RECOVER --> DB
        STOP["회의 종료"] --> STOPIO["캡처 · 전송 중단 · 자원 해제<br/>남은 최종 인식 · 번역 및 저장 마무리"]
        STOPIO --> ENDKIND{"앱 종료 요청?"}
        ENDKIND -->|"회의만 종료"| C
        ENDKIND -->|"앱 종료"| EXIT["창 · 메뉴바 아이콘 · 프로세스 종료"]
        STOPIO -.-> NOTES["선택: 자동 또는 수동 회의록 정리<br/>주제 · 결정 · 할 일 · 전사/화면 근거 인용"]
        DB --> NOTES
        NOTES --> DB
        DB --> LIB["회의록 보관함 · 커서 기반 페이지 조회"]
        LIB --> ACTIONS["검색 · 회의록 수정 · 회의 간 질문<br/>음성 재생 · 내보내기 · 백업/복원/병합<br/>보관 기간 · 삭제/휴지통 관리"]
        LIB --> PREP["이전 기록 기반 다음 회의 준비"]
        PREP --> C
        QUIT["앱 종료"] --> STOPIO
    end
```

- `회의 종료`는 준비 화면으로 돌아가며, `앱 종료`는 동일한 정리 절차를 거쳐 메뉴바 아이콘을 포함한 프로세스를 종료합니다.
- 화면 캡처, 전사 저장, 음성 저장, 오프라인 복구, 자동 회의록 정리, 캘린더·회의 감지는 각각 설정과 macOS 권한에 따라 동작합니다.
- 인증 토큰은 macOS Keychain과 Rust 전송 계층에만 머물며 WebView, URL, 로그에 노출되지 않습니다.
