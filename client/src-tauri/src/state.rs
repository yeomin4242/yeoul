//! Runtime state, live snapshots, control messages, and audio packet clocks.
use super::*;

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct Snapshot {
    pub(super) phase: String,
    pub(super) message: String,
    pub(super) session_id: Option<String>,
    pub(super) ended_meeting_id: Option<String>,
    pub(super) mic_status: String,
    pub(super) system_status: String,
    pub(super) mic_level: f32,
    pub(super) system_level: f32,
    pub(super) paused: bool,
    pub(super) mic_enabled: bool,
    pub(super) system_enabled: bool,
    pub(super) mic_chunks: u64,
    pub(super) system_chunks: u64,
}

impl Default for Snapshot {
    fn default() -> Self {
        Self {
            phase: "idle".into(),
            message: "서버를 연결하면 회의 자막이 여기에 표시됩니다.".into(),
            session_id: None,
            ended_meeting_id: None,
            mic_status: "대기".into(),
            system_status: "대기".into(),
            mic_level: 0.,
            system_level: 0.,
            paused: false,
            mic_enabled: true,
            system_enabled: true,
            mic_chunks: 0,
            system_chunks: 0,
        }
    }
}

pub(super) struct Inner {
    pub(super) settings: Mutex<Settings>,
    pub(super) snapshot: Mutex<Snapshot>,
    pub(super) busy: AtomicBool,
    pub(super) notes_busy: AtomicBool,
    pub(super) notes_cancel: Mutex<Option<(String, tokio::sync::oneshot::Sender<()>)>>,
    pub(super) compose_cancel: Mutex<Option<(String, tokio::sync::oneshot::Sender<()>)>>,
    pub(super) live_question_cancel: Mutex<Option<(String, tokio::sync::oneshot::Sender<()>)>>,
    pub(super) controls: Mutex<Option<mpsc::Sender<Control>>>,
}

#[derive(Clone)]
pub(super) struct AppState(pub(super) Arc<Inner>);

#[derive(Debug)]
pub(super) enum Control {
    Pause(bool),
    Sources(Option<bool>, Option<bool>),
    Stop,
}

#[derive(Debug)]
pub(super) enum NativeEvent {
    Pcm {
        source: usize,
        bytes: Vec<u8>,
        level: f32,
        captured: std::time::Instant,
        generation: u64,
    },
    Status {
        source: usize,
        text: String,
    },
}

#[derive(Default)]
pub(super) struct Clock {
    pub(super) seq: u64,
    pub(super) sample: u64,
}

impl Clock {
    pub(super) fn align_restart(
        &mut self,
        captured: std::time::Instant,
        origin: std::time::Instant,
        samples: usize,
    ) {
        let end = (captured.saturating_duration_since(origin).as_secs_f64() * 16000.) as u64;
        self.sample = self.sample.max(end.saturating_sub(samples as u64));
    }

    pub(super) fn packet(&mut self, source: usize, bytes: &[u8]) -> Value {
        let value = json!({
            "type": "audio",
            "source": if source == 0 { "mic" } else { "system" },
            "seq": self.seq,
            "sample_start": self.sample,
            "pcm16": base64::engine::general_purpose::STANDARD.encode(bytes),
        });
        self.seq += 1;
        self.sample += (bytes.len() / 2) as u64;
        value
    }
}

pub(super) fn merge_sources(settings: &mut Settings, mic: Option<bool>, system: Option<bool>) {
    if let Some(mic) = mic {
        settings.mic_enabled = mic;
    }
    if let Some(system) = system {
        settings.system_enabled = system;
    }
}

pub(super) fn status_restarts_source(text: &str) -> bool {
    text.starts_with("device.changed:")
}

pub(super) fn terminal_source_error(text: &str) -> bool {
    text.contains("no_microphone_device")
        || text.starts_with("error:system_audio_stopped")
        || text.starts_with("error:microphone_start")
        || text.starts_with("error:system_audio_start")
        || text.starts_with("permission.denied:")
}

pub(super) fn saving_acknowledged(settings: &Settings, meeting_id: &str, event: &Value) -> bool {
    !settings.save_transcript || event["meeting_id"].as_str() == Some(meeting_id)
}

pub(super) fn next_speaker_floor(current: u64, event: &Value) -> u64 {
    let observed = event["speaker_id"]
        .as_u64()
        .filter(|n| (1..=1_000_000).contains(n))
        .map(|n| n + 1)
        .unwrap_or(1);
    let announced = event["next_speaker_number"]
        .as_u64()
        .filter(|n| (1..=1_000_001).contains(n))
        .unwrap_or(1);
    current.max(observed).max(announced)
}
